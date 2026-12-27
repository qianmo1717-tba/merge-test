"""Observable-state preview of feasible future gaps on the acceleration lane."""

from dataclasses import dataclass
from functools import lru_cache
from math import sqrt

import numpy as np

from .driver import LENGTH, clip
from .planner import DURATIONS, margins, merge_window, mpc, projected_ego, time_axis


@dataclass(frozen=True)
class Preview:
    gap: object
    acceleration: float
    start: float
    duration: float
    speed_ref: float
    target_s: float
    remaining: float
    margin: float
    speed_delta: float


def reachable_gaps(view, preview_s):
    from .game import Gap

    cars = sorted(view.main, key=lambda c: (-c.s, c.id))
    anchor = min(4.0, preview_s / 2)
    desired = view.ego.s + min(27.0, view.ego.v + 2.0) * anchor
    anchor_index = sum(c.s + c.v * anchor > desired for c in cars)
    indices = sorted({max(0, min(len(cars), j)) for j in (anchor_index - 1, anchor_index, anchor_index + 1)})
    return [Gap(cars[j - 1] if j else None, cars[j] if j < len(cars) else None,
                cars[j + 1] if j + 1 < len(cars) else None) for j in indices]


@lru_cache(maxsize=8)
def windows(dt, horizon, spacing):
    values = []
    for begin in np.arange(0, horizon, spacing):
        for duration in DURATIONS:
            if begin + duration > horizon + 1e-8:
                continue
            overlap, _, _, valid = merge_window(dt, horizon, float(begin), duration)
            if valid:
                values.append((float(begin), duration, overlap.start, overlap.stop,
                               round((begin + duration) / dt) - 1))
    phases = np.arange(round(horizon / dt))
    array = np.asarray(values)
    overlap = (phases >= array[:, 2, None]) & (phases < array[:, 3, None])
    return array[:, 0], array[:, 1], array[:, 4].astype(int), overlap


def acceleration_choices(ego, gap, speed):
    from .game import matching_accel

    match = clip((speed - ego.v) * 0.85, -2.1, 2.0)
    return tuple(dict.fromkeys(round(x, 3) for x in (
        match, matching_accel(ego, gap), clip(match + 0.6, -2.1, 2.15),
        clip(match - 0.6, -2.1, 2.15), 0.0, -1.8, 1.7,
    )))


def search(view, dt, horizon, spacing, reserve, hold):
    """Search at most three gaps using the same geometry for the whole lane overlap."""
    from .game import constant_forecast

    possible = reachable_gaps(view, horizon)
    e, road = view.ego, view.road
    end = road.ramp_end - LENGTH / 2
    remaining = end - e.s
    times = time_axis(dt, horizon)
    begins, durations, finals, overlap = windows(dt, horizon, spacing)
    counts = dict(tail=0, front=0, rear=0, feasible=0)
    best = None
    previews = []
    # Cache velocity/position rollouts across gaps with the same acceleration.
    motion = {}
    for target in possible:
        f, b = constant_forecast(target, times)
        speed = float(np.mean([c.v for c in (target.front, target.rear) if c is not None]
                              or [max(22.0, e.v)]))
        for acc in acceleration_choices(e, target, speed):
            if acc not in motion:
                motion[acc] = projected_ego(e, acc, dt, len(times), 0.0, round(hold / dt))[:2]
            s, v = motion[acc]
            front, rear = margins(s, v, f, b, road)
            slack = end - s[finals]
            tail = (slack >= 0) & (v[finals] <= 31.0)
            if not tail.any():
                counts["tail"] += len(tail)
                continue
            fmin = np.where(overlap, front, np.inf).min(axis=1)
            rmin = np.where(overlap, rear, np.inf).min(axis=1)
            good_front = fmin >= -1e-7
            good_rear = rmin >= -1e-7
            safe = tail & good_front & good_rear
            counts["tail"] += int((~tail).sum())
            counts["front"] += int((tail & ~good_front).sum())
            counts["rear"] += int((tail & good_front & ~good_rear).sum())
            counts["feasible"] += int(safe.sum())
            if not safe.any():
                continue
            dv = np.abs(v[np.maximum(0, np.rint(begins / dt).astype(int) - 1)] - speed)
            scores = begins + durations + 0.2 * dv + 0.12 * abs(acc) + 0.05 * np.maximum(0, reserve - slack)
            ix = int(np.argmin(np.where(safe, scores, np.inf)))
            for j in dict.fromkeys([ix, *np.flatnonzero(safe & (begins == 0)).tolist()]):
                # These are preferences. Road-edge and bumper-clearance checks above are hard.
                candidate = Preview(target, acc, float(begins[j]), float(durations[j]), speed,
                                    float(s[finals[j]]), float(slack[j]), float(min(fmin[j], rmin[j])),
                                    float(dv[j]))
                key = (float(scores[j]), target.key, acc)
                if best is None or key < best[0]:
                    best = key, candidate
                if candidate.start == 0:
                    previews.append(candidate)
    reference = best[1] if best else None
    return reference, possible, previews, counts


def retained_reserve_accel(view, reserve):
    """Brake early enough to keep road space available for another approach."""
    e = view.ego
    room = view.road.ramp_end - LENGTH / 2 - e.s
    # The reserve is a soft tracking target. The common first-step guard checks safety.
    speed = min(26.0, sqrt(max(0, 2.6 * (room - reserve))))
    return clip(0.8 * (speed - e.v), -2.8, 1.5)


def approach_jerk(view, acceleration, control, dt, hold):
    optimizer = mpc(control)
    e = view.ego
    s, v = projected_ego(e, acceleration, control, optimizer.n, 0.0, round(hold / control))[:2]
    hi = np.full(optimizer.n, view.road.ramp_end - LENGTH / 2)
    result = optimizer.solve(e, s, v, np.full(optimizer.n, -np.inf), hi)
    return None if result is None else float(result[0])
