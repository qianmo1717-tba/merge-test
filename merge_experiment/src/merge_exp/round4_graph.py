"""Bounded rolling kinodynamic search for the online round-four strategies."""

from dataclasses import dataclass, replace
from math import ceil
from time import perf_counter

import numpy as np

from .driver import LENGTH, RAMP_D, WIDTH
from .game import Gap
from .corridor import adverse_corridor
from .planner import ACC, DURATIONS, JERK, lane_position, predict_vehicle
from .safety import sampled_stop
from .spacetime import Candidate


@dataclass(frozen=True)
class Window:
    info: Candidate
    jerk: tuple
    s: tuple
    v: tuple
    a: tuple
    shift_step: int
    comfort_stop_margin: float | None = None
    comfort_stop_status: str | None = None


def roll_states(states, targets, ticks, dt, control):
    """Vectorized ZOH jerk with the same zero-velocity handling as the executor."""
    s, v, a = np.asarray(states).T.copy()
    output, jerks = [], []
    for _ in range(ticks):
        j = np.clip((np.clip(targets, *ACC) - a) / control, -JERK, JERK)
        jerks.append(j)
        for _ in range(round(control / dt)):
            next_v = v + a * dt + 0.5 * j * dt ** 2
            next_a = a + j * dt
            crossed = next_v < 0
            root = np.sqrt(np.maximum(0, a * a - 2 * j * v)) - a
            elapsed = np.where(crossed, np.divide(2 * v, root, out=np.zeros_like(v), where=root > 0), dt)
            # j == 0, v > 0 and a < 0 yields the same root expression.
            s = s + np.maximum(0, v * elapsed + 0.5 * a * elapsed ** 2 + j * elapsed ** 3 / 6)
            v, a = np.maximum(0, next_v), np.where(crossed, 0, next_a)
            output.append(np.column_stack((s, v, a)))
    return np.stack(output, axis=1), np.stack(jerks, axis=1)


def stopping_position(state, emergency=False):
    brake, rate = (6.0, 10.0) if emergency else (3.0, JERK)
    s, v, a = state.T
    elapsed = np.maximum(0, (a + brake) / rate)
    discriminant = np.sqrt(np.maximum(0, a * a + 2 * rate * v)) - a
    root = np.divide(2 * v, discriminant, out=np.zeros_like(v), where=discriminant > 0)
    elapsed = np.where(v + a * elapsed - 0.5 * rate * elapsed ** 2 < 0, root, elapsed)
    end = s + np.maximum(0, v * elapsed + 0.5 * a * elapsed ** 2 - rate * elapsed ** 3 / 6)
    speed = np.maximum(0, v + a * elapsed - 0.5 * rate * elapsed ** 2)
    return end + speed ** 2 / (2 * brake)


def grow(states, history, controls, dt, control, stride, tail, width, sampled=False, counts=None):
    targets = np.array([-3.0, -1.5, 0.0, 1.5, 2.5])
    count = len(targets)
    trials, jerk = roll_states(np.repeat(states, count, axis=0),
                              np.tile(targets, len(states)), stride, dt, control)
    child = trials[:, -1]
    valid = trials[..., 1].max(axis=1) <= 31.0
    if sampled:
        for i in np.flatnonzero(valid):
            cert = sampled_stop(*child[i], dt, control, tail, mode="comfort")
            if cert.status != "safe":
                valid[i] = False
                counts["sampled_stop_unknown" if cert.status == "unknown" else "sampled_stop_pruned"] += 1
    else:
        valid &= stopping_position(child) <= tail + 1e-7
    ids = np.flatnonzero(valid)
    unique = {}
    costs = (jerk ** 2).sum(axis=1) + (controls ** 2).sum(axis=1).repeat(count)
    for i in sorted(ids, key=lambda t: costs[t]):
        key = tuple(np.rint(child[i] / [3.0, 1.0, 1.0]).astype(int))
        unique.setdefault(key, i)
    chosen = sorted(unique.values(), key=lambda i: (child[i, 0], child[i, 1], child[i, 2]))
    keep = np.array(chosen, dtype=int)[np.linspace(0, max(0, len(chosen) - 1), min(width, len(chosen)), dtype=int)]
    parent = keep // count
    return child[keep], np.concatenate((history[parent], trials[keep]), axis=1), np.column_stack((controls[parent], jerk[keep]))


def windows(view, dt, control, config, deadline=None):
    sampled = config.get("parking_model") == "sampled_graph"
    horizon = config["graph_horizon"]
    stride = max(1, round(config["graph_stride"] / control))
    width = config["graph_width"]
    max_candidates = config["graph_candidates"]
    end = view.road.ramp_end - LENGTH / 2
    ego = view.ego
    cars = sorted((c for c in view.main if -160 < c.s - ego.s < 290), key=lambda c: (-c.s, c.id))
    counts = {"nodes": 0, "screened": 0, "tail": 0, "front": 0, "rear": 0, "natural": 0,
              "conditional": 0, "boundary_unknown": 2 if cars else 1, "budget_exhausted": False}
    if sampled:
        counts.update(sampled_stop_unknown=0, sampled_stop_pruned=0, comfort_safe_exits=0)
    improved = config.get("graph_open_bounds", config.get("improved_candidates", False))
    refine = config.get("graph_refine_speed", config.get("improved_candidates", False))
    accelerations = config.get("graph_action_targets", (-3.0, -2.0, -1.0, 0.0, 1.5, 2.5) if refine
                               else (-2.0, 0.0, 1.5, 2.5))
    screen = config.get("round6_screen_corridor", False)
    if screen:
        counts.update(corridor_checked=0, corridor_conflict=0, corridor_pending_mpc=0)
    if improved:
        from .round5_recovery import observed_and_bounds

        cars = observed_and_bounds(view)
        counts["open_screened"] = counts["open_natural"] = 0
    times = np.arange(1, round(horizon / dt) + 1) * dt
    dt_ticks = round(control / dt)
    # One-step observed acceleration plus causal free/following continuation.
    # The live safety layer recomputes the predicted chain before committing lateral motion.
    obs = np.asarray([predict_vehicle(car, times) for car in cars])
    states = np.array([[ego.s, ego.v, ego.a]])
    histories = np.empty((1, 0, 3))
    jerks = np.empty((1, 0))
    reserve = float(end - ego.s)
    nodes_limit = round((horizon - min(DURATIONS)) / control)
    found = []
    for shift in range(0, nodes_limit + 1, stride):
        if not len(states) or (deadline is not None and perf_counter() > deadline):
            counts["budget_exhausted"] = bool(len(states))
            break
        counts["nodes"] += len(states)
        if len(cars) >= 2:
            t0 = shift * dt_ticks
            ts = times[:len(times) - t0]
            indices = np.repeat(np.arange(len(states)), len(accelerations))
            max_duration = min(max(DURATIONS), horizon-shift*control)
            steps = ceil((max_duration + control) / control - 1e-8)
            full, commands_all = roll_states(states[indices],
                       np.tile(accelerations, len(states)), steps, dt, control)
            for duration in DURATIONS:
                if duration + shift * control > horizon + 1e-9:
                    continue
                steps = ceil((duration + control) / control - 1e-8)
                overlap = np.flatnonzero((np.abs(lane_position(ts, duration)) <= WIDTH)
                                         & (ts <= duration + control + 1e-8))
                if not len(overlap):
                    continue
                m = round(duration / dt) - 1
                trials = full[:, :steps*dt_ticks]
                controls = commands_all[:, :steps]
                within = ((trials[:, m, 0] <= end + 1e-7)
                          & (trials[..., 1].max(axis=1) <= 31.0 + 1e-7))
                counts["tail"] += int((~within).sum())
                if not within.any():
                    continue
                es = trials[:, overlap, 0][:, None]
                ev = trials[:, overlap, 1][:, None]
                fs = obs[:-1, 0, :][:, t0 + overlap][None]
                fv = obs[:-1, 1, :][:, t0 + overlap][None]
                rs = obs[1:, 0, :][:, t0 + overlap][None]
                rv = obs[1:, 1, :][:, t0 + overlap][None]
                rf, rb = view.road.reaction_time, 2 * view.road.brake
                front = (fs - es - LENGTH - 2 - rf * ev - np.maximum(0, (ev**2 - fv**2) / rb)).min(axis=-1)
                rear = (es - rs - LENGTH - 2 - rf * rv - np.maximum(0, (rv**2 - ev**2) / rb)).min(axis=-1)
                adjacent = (fs - rs >= LENGTH).all(axis=-1)
                base_valid = within[:, None] & adjacent
                natural = base_valid & (front >= -1e-7) & (rear >= -1e-7)
                conditional = (base_valid & (front >= -1e-7) & (rear >= -3.0)
                               & (rear < -1e-7) & (shift * control >= 1 - 1e-7))
                if improved:
                    outer = sorted({0, len(cars)-2})
                    counts["open_screened"] += int(base_valid[:, outer].sum())
                    counts["open_natural"] += int(natural[:, outer].sum())
                    conditional[:, outer] = False
                counts["screened"] += int(base_valid.sum())
                counts["front"] += int((base_valid & (front < 0)).sum())
                counts["rear"] += int((base_valid & (front >= 0) & (rear < 0)).sum())
                counts["natural"] += int(natural.sum())
                counts["conditional"] += int(conditional.sum())
                for line, gap in zip(*np.nonzero(natural | conditional)):
                    parent = indices[line]
                    required = "K" if natural[line, gap] else "Y"
                    traj = np.concatenate((histories[parent], trials[line]))
                    commands = tuple(np.r_[jerks[parent], controls[line]])
                    front_id, rear_id = cars[gap].id, cars[gap+1].id
                    fid = f"{view.tick}:{front_id}:{rear_id}:{shift}:{duration:g}:{line}"
                    s, v, a = states[parent]
                    tail_margin = end - trials[line, m, 0]

                    info = Candidate(fid, front_id, rear_id, (0.0, 0.0),
                         (shift * control, shift * control), float(s), float(v), duration,
                         tuple(jerks[parent]), (), accelerations[line % len(accelerations)],
                         required, (float(front[line, gap]), float(rear[line, gap]), float(tail_margin)),
                         view.tick * dt + shift * control + control)
                    rank = (required == "Y", shift * control + duration,
                            -min(front[line, gap], rear[line, gap]), sum(j*j for j in commands))
                    w = Window(info, commands, *map(tuple, traj.T), shift)
                    if screen and required == "K":
                        if deadline is not None and perf_counter() >= deadline:
                            counts["budget_exhausted"] = True
                            break
                        counts["corridor_checked"] += 1
                        pair = Gap(cars[gap], cars[gap + 1], None)
                        band = adverse_corridor(view, w, pair, dt, control, forecast_launch=shift * control)[0]
                        if np.any(band.width < -1e-8):
                            counts["corridor_conflict"] += 1
                            continue
                        counts["corridor_pending_mpc"] += 1
                    found.append((rank, w))
                if counts["budget_exhausted"]:
                    break
        if counts["budget_exhausted"]:
            break
        if shift + stride <= nodes_limit and reserve >= 1e-5:
            states, histories, jerks = grow(states, histories, jerks, dt, control, stride,
                                            end, width, sampled, counts)
        else:
            break
    output, seen = [], set()
    # Keep distinct targets and separated launch times before adding other durations.
    for _, candidate in sorted(found, key=lambda pair: (pair[0], pair[1].info.candidate_id)):
        info = candidate.info
        key = (info.front_id, info.rear_id, candidate.shift_step, info.required_response)
        if key in seen:
            continue
        seen.add(key)
        v = info.v_align
        initial_accel = ego.a if not candidate.shift_step else candidate.a[candidate.shift_step*dt_ticks-1]
        if sampled:
            cert = sampled_stop(info.s_align, v, initial_accel, dt, control, end,
                                mode="comfort", keep_commands=True)
            candidate = replace(candidate, comfort_stop_margin=cert.margin, comfort_stop_status=cert.status)
            if cert.status == "safe":
                counts["comfort_safe_exits"] += 1
                candidate = replace(candidate, info=replace(info, fallback=cert.jerks))
        else:
            origin = np.array([[info.s_align, v, initial_accel]])
            stop, braking = roll_states(origin, np.array([-3.0]),
                            ceil((v / 3 + max(0, initial_accel + 3) / JERK + 0.5) / control), dt, control)
            if stop[0, -1, 1] <= 1e-7 and stop[0, -1, 0] <= end + 1e-7:
                candidate = replace(candidate, info=replace(info, fallback=tuple(braking[0])))
        output.append(candidate)
        if len(output) == max_candidates:
            break
    return output, counts
