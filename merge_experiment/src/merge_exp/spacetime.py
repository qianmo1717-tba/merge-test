"""Bounded, causal reachability search for round-four opportunity diagnostics."""

from dataclasses import dataclass
from math import ceil

import numpy as np

from .driver import LENGTH, advance, clip, idm
from .game import Gap
from .planner import ACC, DURATIONS, JERK, bounded_jerk, integrate, margins, merge_window, time_axis
from .safety import stop_end


@dataclass(frozen=True)
class Node:
    s: float
    v: float
    a: float
    prefix: tuple[float, ...] = ()
    comfort: float = 0.0


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    front_id: str
    rear_id: str
    t_launch_window: tuple[float, float]
    t_lateral_window: tuple[float, float]
    s_align: float
    v_align: float
    lateral_duration: float
    prefix: tuple[float, ...]
    fallback: tuple[float, ...]
    target_accel: float
    required_response: str
    margins: tuple[float, float, float]
    expires_at: float


def forecast_main(cars, dt, steps, yielding=None):
    """Roll the observed chain with a common reference driver and bounded response."""
    states = [(c.s, c.v, c.a) for c in cars]
    positions = np.empty((len(states), steps))
    speeds = np.empty_like(positions)
    from .driver import pulse

    for tick in range(steps):
        updated = []
        for i, (s, v, a) in enumerate(states):
            if i:
                ls, lv, _ = states[i - 1]
                accel = idm(v, lv, ls - s - LENGTH)
            else:
                accel = idm(v)
            if yielding == cars[i].id:
                accel -= pulse(tick * dt, 0.2)
            a += bounded_jerk(a, accel, dt) * dt
            sn, vn = advance(s, v, a, dt)
            updated.append((sn, vn, a if vn > 0 else 0.0))
            positions[i, tick], speeds[i, tick] = sn, vn
        states = updated
    return positions, speeds


def move(node, accel, steps, control, dt, tail):
    s, v, a = node.s, node.v, node.a
    controls = []
    positions, speeds = [], []
    for _ in range(steps):
        jerk = bounded_jerk(a, accel, control)
        controls.append(jerk)
        for _ in range(round(control / dt)):
            s, v, a = integrate(s, v, a, jerk, dt)
            if not (s <= tail + 1e-7 and 0 <= v <= 31.0 + 1e-7 and ACC[0] - 1e-7 <= a <= ACC[1] + 1e-7):
                return None
            positions.append(s)
            speeds.append(v)
    result = Node(s, v, a, (*node.prefix, *controls), node.comfort + sum(x*x for x in controls))
    return result, np.asarray(positions), np.asarray(speeds)


def safe_exit(node, control, dt, tail):
    if stop_end(node.s, node.v, node.a, ACC[0], JERK) > tail + 1e-7:
        return ()
    steps = ceil((node.v / abs(ACC[0]) + max(0, node.a - ACC[0]) / JERK + 2) / control)
    exit_path = move(node, ACC[0], steps, control, dt, tail)
    if exit_path is None or exit_path[0].v > 1e-7:
        return ()
    return exit_path[0].prefix[len(node.prefix):]


def search(view, dt, control, *, horizon=10.0, stride=0.6, beam=24):
    """Search piecewise jerk trajectories against K windows of visible adjacent pairs."""
    if view.ramp_follower is not None:
        raise ValueError("round-four opportunity screen assumes A1")
    cars = sorted(view.main, key=lambda car: (-car.s, car.id))
    pairs = [Gap(a, b, cars[i+2] if i+2 < len(cars) else None)
             for i, (a, b) in enumerate(zip(cars, cars[1:]))]
    steps = round(horizon / dt)
    times = time_axis(dt, horizon)
    forecasts = forecast_main(cars, dt, steps)
    control_ticks = round(control / dt)
    level = max(1, round(stride / control))
    tail = view.road.ramp_end - LENGTH / 2
    ego = view.ego
    nodes = [Node(ego.s, ego.v, ego.a)]
    candidates = {}
    counts = dict(nodes=0, front=0, rear=0, tail=0, speed=0, feasible=0, forecast_order=0,
                  boundary_unknown=2 if cars else 1, visible_pairs=len(pairs))
    max_lateral = horizon - min(DURATIONS)
    for launch in range(0, round(max_lateral / control) + 1, level):
        start = launch * control
        index = launch * control_ticks
        counts["nodes"] += len(nodes)
        if not nodes:
            break
        for i, gap in enumerate(pairs):
            front = tuple(a[i] for a in forecasts)
            rear = tuple(a[i+1] for a in forecasts)
            if not any(node.s - 100 <= rear[0][index] <= node.s + 100 for node in nodes):
                continue
            for duration in DURATIONS:
                _, _, _, complete = merge_window(dt, horizon, start, duration)
                if not complete:
                    continue
                stop = min(steps, round((start + duration + control) / dt))
                overlap, _, _, _ = merge_window(dt, horizon, start, duration)
                shared = slice(overlap.start - index, min(stop, overlap.stop) - index)
                indices = slice(index + shared.start, index + shared.stop)
                if (front[0][indices] <= rear[0][indices] + LENGTH).any():
                    counts["forecast_order"] += len(nodes)
                    continue
                fs, bs = tuple(a[indices] for a in front), tuple(a[indices] for a in rear)
                for node in nodes:
                    target_speed = 0.5 * (fs[1][-1] + bs[1][-1])
                    for accel in dict.fromkeys((0.0, -2.0, 2.0, round(clip(target_speed - node.v, *ACC), 1))):
                        steps_to_end = ceil(duration / control - 1e-9)
                        # The downstream safety slice extends at most one controller step beyond the shift.
                        lateral = move(node, accel, steps_to_end + 1, control, dt, np.inf)
                        if lateral is None:
                            counts["speed"] += 1
                            continue
                        _, s, v = lateral
                        completion = round(duration / dt) - 1
                        tail_margin = tail - s[completion]
                        if tail_margin < -1e-7:
                            counts["tail"] += 1
                            continue
                        f, r = margins(s[shared], v[shared], fs, bs, view.road)
                        m_f, m_r = float(f.min()), float(r.min())
                        if m_f < -1e-7 or m_r < -1e-7:
                            counts["front" if m_f < -1e-7 else "rear"] += 1
                            continue
                        counts["feasible"] += 1
                        key = (*gap.key, launch, duration)
                        score = (abs(v[completion] - target_speed), node.comfort, -min(m_f, m_r))
                        old = candidates.get(key)
                        if old is not None and old[0] <= score:
                            continue
                        candidate_id = f"{view.tick}:{gap.front.id}:{gap.rear.id}:{launch}:{duration:g}"
                        candidates[key] = score, Candidate(
                            candidate_id, *gap.key, (0.0, 0.0), (start, start), node.s, node.v,
                            duration, node.prefix, safe_exit(node, control, dt, tail), accel, "K",
                            (m_f, m_r, tail_margin), view.tick * dt + start + control,
                        )
        if start + level * control > max_lateral + 1e-7:
            break
        keep = {}
        for node in nodes:
            for accel in (-3, -1.5, 0, 1.5, 2.5):
                edge = move(node, accel, level, control, dt, tail)
                if edge is None:
                    continue
                child = edge[0]
                if stop_end(child.s, child.v, child.a, ACC[0], JERK) > tail + 1e-7:
                    continue
                key = (round(child.s / 4), round(child.v / 1.5), round(child.a))
                if key not in keep or keep[key].comfort > child.comfort:
                    keep[key] = child
        diverse = sorted(keep.values(), key=lambda n: (n.s, n.v, n.a))
        indexes = np.linspace(0, max(0, len(diverse) - 1), min(beam, len(diverse)), dtype=int)
        nodes = [diverse[i] for i in indexes]
    return [candidate for _, candidate in sorted(candidates.values(),
            key=lambda c: (c[1].t_lateral_window, c[0], c[1].candidate_id))], counts
