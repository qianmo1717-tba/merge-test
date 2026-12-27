"""Causal section proxies with explicit associations of response to vehicle ID."""

import numpy as np

from .driver import LENGTH, REFERENCE, WIDTH
from .game import crossing_proxy
from .planner import lane_position


def forecast(view, path=None, effects=None, *, step=0.5, horizon=60.0, span=8.0, witness=None):
    """Fast IDM rollout near the actual planned swept path, then coasting to section."""
    effects = effects or {}
    order = sorted(view.main, key=lambda car: (-car.s, car.id))
    started = np.asarray([(c.s, c.v, c.a) for c in order], dtype=float).reshape(-1, 3)
    s, speed, accel = started.T.copy()
    ids = [c.id for c in order]
    crossing = np.full(len(ids), np.inf)
    r = view.road
    already_crossed = s >= r.section
    if path:
        times, es, ev, lateral_start, duration = path
        ego_at = times[-1] + max(0, r.section - es[-1]) / max(2, ev[-1])
    else:
        times, es, ev, lateral_start, duration = (), (), (), float("inf"), 1.0
        ego_at = None
    for t in np.arange(step, span + step / 2, step):
        lead_s = np.r_[np.inf, s[:-1]][:len(s)]
        lead_v = np.r_[0.0, speed[:-1]][:len(s)]
        if ego_at is not None and abs(lane_position(t - lateral_start, duration)) <= WIDTH:
            position = np.interp(min(t - step, times[-1]), times, es)
            velocity = np.interp(min(t - step, times[-1]), times, ev)
            position += max(0, t - step - times[-1]) * velocity
            relevant = (s < position) & (lead_s > position)
            lead_s[relevant], lead_v[relevant] = position, velocity
        gap = np.maximum(0.1, lead_s - s - LENGTH)
        ds = REFERENCE.standstill + np.maximum(0, speed * REFERENCE.headway
              + speed * (speed - lead_v) / (2 * np.sqrt(REFERENCE.accel * REFERENCE.comfort_brake)))
        target = REFERENCE.accel * (1 - (speed / REFERENCE.desired_speed)**4 - (ds / gap)**2)
        for i, ident in enumerate(ids):
            for start, end, intensity in effects.get(ident, ()):
                if start <= t - step < end:
                    target[i] -= intensity
        accel = np.clip(np.clip(target, -3, 2.5), accel - 2.5 * step, accel + 2.5 * step)
        dt = np.where(accel < 0, np.minimum(step, -speed / np.minimum(accel, -1e-8)), step)
        after = s + speed * dt + 0.5 * accel * dt**2
        crossed = (s < r.section) & (after >= r.section)
        crossing[crossed] = (t - step) + step * (r.section - s[crossed]) / (after[crossed] - s[crossed])
        speed = np.maximum(0, speed + accel * step)
        s = after
        if witness is not None:
            witness.append((speed.copy(), accel.copy()))
    crossing = np.where(np.isfinite(crossing), crossing, span + np.maximum(0, r.section - s)
                        / np.clip((speed + REFERENCE.desired_speed) / 2, 8, 28))
    rows = [(float(t), c.source, c.id) for t, c, skip in zip(crossing, order, already_crossed) if not skip]
    if view.main_rate_estimate > 0:
        headway = 3600 / view.main_rate_estimate
        rows.extend((i + r.section / 27, "M", f"future:{j}") for j, i in
                    enumerate(np.arange(headway, horizon, headway)))
    if ego_at is not None:
        rows.insert(next((i for i, c in enumerate(rows) if c[0] >= ego_at), len(rows)),
                    (ego_at, "E", view.ego.id))
    service = max(0, view.outlet_wait - (r.outlet - r.section) / 8)
    gap = 3600 / view.supply if view.supply else 1.35
    main, total = {}, 0
    for t, source, ident in rows:
        served = max(t, service)
        total += served < horizon
        if source == "M":
            main[ident] = served
        service = served + gap
    return sum(t < horizon for t in main.values()), total, main


def disturbance(view, path, reference=None):
    """Compare the observed IDM chain under the same short causal rollout."""
    candidate, base = [], []
    step = .5
    span = max(8., np.ceil((path[0][-1]+2) / step) * step)
    count, _, arrivals = forecast(view, path, step=step, span=span, witness=candidate)
    base_count, _, ref_arrivals = forecast(view, reference, step=step, span=span, witness=base)
    ids = [c.id for c in sorted(view.main, key=lambda c: (-c.s, c.id))]
    moving = [v for v in ids if v in arrivals and v in ref_arrivals]
    delay = float(np.mean([arrivals[v] - ref_arrivals[v] for v in moving])) if moving else 0.
    delta = np.asarray(base) - np.asarray(candidate)
    debt = np.maximum(0, delta[:,0,:]).sum(axis=0) * step
    brake = np.maximum(0, delta[:,1,:]).max(axis=0)
    return dict(delta_count=count-base_count, delay_s=delay, observed_cohort=len(moving), locally_clear=not ids,
                speed_loss_m=float(debt.sum()), peak_extra_braking=float(brake.max(initial=0.)),
                affected_vehicles=int((debt > .1).sum()),
                chain=[dict(vehicle_id=k, speed_loss_m=float(loss), peak_extra_braking=float(accel),
                            section_delay_s=arrivals[k]-ref_arrivals[k] if k in arrivals and k in ref_arrivals else None)
                       for k, loss, accel in zip(ids, debt, brake)])


def compare(view, path, effects, baseline_path, mode, baseline=None):
    if mode in ("id_chain", "id_calibrated"):
        count, total, cohort = forecast(view, path, effects)
        cached = baseline if baseline is not None else forecast(view, baseline_path)
        base_count, _, ref = cached
        if cohort.keys() != ref.keys():
            raise ValueError("proxy compared different mainline vehicle IDs")
        delay = np.mean([cohort[v] - ref[v] for v in ref]) if ref else 0.0
    else:
        def section(trajectory):
            if trajectory is None:
                return None
            t, s, v, _, _ = trajectory
            return t[-1] + max(0, view.road.section - s[-1]) / max(2, v[-1])

        count, total, cohort = crossing_proxy(view, section(path))
        cached = baseline if baseline is not None else crossing_proxy(view, section(baseline_path))
        base_count, _, ref = cached
        delay = np.mean(cohort - ref) if len(ref) else 0.0
    return int(count - base_count), int(total), float(delay)


def vehicle_effects(prefix_id, prefix_response, continuation_id=None, continuation_response=0.0):
    effects = {}
    for ident, start, end, strength in ((prefix_id, 0.0, 1.5, prefix_response),
                                        (continuation_id, 1.0, 2.5, continuation_response)):
        if ident and strength > 0:
            effects.setdefault(ident, []).append((start, end, strength))
    return effects
