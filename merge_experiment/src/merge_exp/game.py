"""Candidate evaluation and observation-contingent continuation policies."""

from dataclasses import dataclass
from itertools import product
from time import perf_counter

import numpy as np

from .belief import statistics, yield_probability
from .driver import LENGTH, Vehicle, clip, pulse
from .planner import (
    DURATIONS, integrate, merge_safety, predict_vehicle, projected_ego, time_axis,
)
from .response import Context, basis, nominal

BRANCHES = ("low", "mixed", "high")
STRATEGIES = ("two_stage", "deterministic", "unprotected", "single_stage")


@dataclass(frozen=True)
class Gap:
    front: Vehicle | None
    rear: Vehicle | None
    follower: Vehicle | None

    @property
    def key(self):
        return (self.front.id if self.front else "", self.rear.id if self.rear else "")


@dataclass
class Evidence:
    ctx: Context
    reference: object
    conditional: tuple
    p_y: np.ndarray
    phi: np.ndarray
    dt: float
    sigma: float

    def log_likelihood(self, observed):
        return np.stack([
            c.likelihood(observed, a[:len(self.phi)], self.phi, self.dt, self.sigma)
            for c, a in zip(self.conditional, self.reference.a)
        ], axis=-1)

    def bins(self, observed):
        logs = self.log_likelihood(observed)
        log_ratio = logs[..., 1] - logs[..., 0]
        return np.where(log_ratio < -np.log(2), 0, np.where(log_ratio > np.log(2), 2, 1))


@dataclass
class Option:
    gap: Gap
    mode: str
    accel: float
    duration: float = 0.0
    evidence: Evidence | None = None
    policy: dict | None = None
    front_margin: float = np.inf
    rear_margin: float = np.inf
    delta_count: float = 0.0
    delta_delay: float = 0.0
    total_count: float = 0.0
    coverage: float = 0.0
    risk_fallback: bool = False
    delay: float = 0.0


def gaps(view):
    e = view.ego
    cars = sorted(view.main, key=lambda c: (-c.s, c.id))
    t = 2.5
    ordering = sorted(cars, key=lambda c: (-(c.s + c.v * t), c.id))
    bracket = sum(c.s + c.v * t > e.s + e.v * t for c in ordering)
    nearest = ordering[max(0, bracket - 1):bracket + 1]
    actual = {c.id: i for i, c in enumerate(cars)}
    midpoint = actual[nearest[0].id] + int(nearest[0].s >= e.s) if nearest else 0
    indices = sorted({min(len(cars), max(0, i)) for i in (midpoint - 1, midpoint, midpoint + 1)})
    return [Gap(cars[i - 1] if i else None, cars[i] if i < len(cars) else None,
                cars[i + 1] if i + 1 < len(cars) else None) for i in indices]


def matching_accel(ego, gap):
    if gap.front and gap.rear:
        center = (gap.front.s + gap.rear.s) / 2
        speed = (gap.front.v + gap.rear.v) / 2
        return clip(0.65 * (speed - ego.v) + 0.15 * (center - ego.s), -2.5, 1.7)
    if gap.front:
        return clip(0.55 * (gap.front.v - ego.v) + 0.1 * (gap.front.s - ego.s - 32), -2.5, 1.7)
    if gap.rear:
        return clip(0.6 * (gap.rear.v - ego.v) + 0.12 * (gap.rear.s + 36 - ego.s), -1.5, 1.7)
    return clip((25 - ego.v) * 0.65, -1.5, 1.7)


def constant_forecast(gap, times):
    return tuple(predict_vehicle(car, times) if car else None for car in (gap.front, gap.rear))


def nominal_direct(view, dt, candidates, extra_accels=None):
    e, road = view.ego, view.road
    times = time_axis(dt, 4.8)
    choice = []
    for gap in candidates:
        front, rear = constant_forecast(gap, times)
        match = matching_accel(e, gap)
        extra = extra_accels.get(gap.key, ()) if extra_accels else ()
        for acceleration in dict.fromkeys((match, 0.0, -1.5, -2.8, *extra)):
            s, v, _, _ = projected_ego(e, acceleration, dt, len(times))
            for duration in DURATIONS:
                ok, m_f, m_b = merge_safety(s, v, front, rear, times, 0, duration, road)
                if ok:
                    choice.append(Option(gap, "merge", acceleration, duration,
                                         front_margin=float(m_f), rear_margin=float(m_b)))
                    break
    return sorted(choice, key=lambda o: (o.duration, abs(o.accel), o.gap.key))


def braking_safe(view, dt):
    e = view.ego
    ramp_down = max(0.0, e.a + 3) / 2.5
    s, v, _ = integrate(e.s, e.v, e.a, -2.5, ramp_down)
    tail = view.road.ramp_end - LENGTH / 2
    return s + v ** 2 / 6 <= tail + 1e-7


def phased_rollout(ctx, ref, conditional, dt, count, rng, sigma):
    steps = ref.a.shape[1]
    phi = basis(dt)
    ext = np.pad(phi, ((0, steps - len(phi)), (0, 0)))
    t = time_axis(dt, steps * dt)
    window = round(1 / dt)
    sample_a, mass, observed, actions = [], [], [], []
    for action in np.flatnonzero(ref.feasible):
        r, w = conditional[action].samples(count, rng)
        a = ref.a[action] + r @ ext.T
        sample_a.extend(a)
        observed.extend(a[:, :window].sum(axis=1) * dt + rng.normal(0, sigma, len(a)))
        mass.extend(w)
        actions.extend(np.full(len(w), action, dtype=int))
    # Mandatory trajectories have zero Monte Carlo mass and are checked separately.
    mandatory = []
    if ref.feasible[0]:
        mandatory.append((0, ref.a[0]))
    if ref.feasible[1]:
        for delay in (0.15, 0.8):
            signal = np.array([pulse(h - dt, delay, 0.85) for h in t])
            mandatory.append((1, np.minimum(ref.a[0], ref.a[0] - signal)))
    for action, a in mandatory:
        sample_a.append(a)
        observed.append(a[:window].sum() * dt)
        mass.append(0.0)
        actions.append(action)
    sample_a = np.asarray(sample_a)
    velocities = np.maximum(0, ctx.rear.v + np.cumsum(sample_a, axis=1) * dt)
    prev = np.column_stack((np.full(len(velocities), ctx.rear.v), velocities[:, :-1]))
    positions = ctx.rear.s + np.cumsum((prev + velocities) * dt / 2, axis=1)
    return positions, velocities, np.array(mass), np.array(actions), np.array(observed)


def crossing_proxy(view, ego_at=None, rear_id=None, rear_delay=0, horizon=60.0):
    """Distance/headway forecast with a common deterministic arrival continuation."""
    from .delay_proxy import chain_delay

    road = view.road
    order = sorted(view.main, key=lambda car: (-car.s, car.id))
    correction = (chain_delay(view, ego_at, rear_id, rear_delay)
                  if view.delay_proxy_mode in ("chain", "calibrated") else {rear_id: rear_delay})
    rows = []
    for car in order:
        if car.s >= road.section:
            continue
        nominal_arrival = (road.section - car.s) / max(10, min(28, (car.v + 27) / 2))
        rows.append((nominal_arrival + correction.get(car.id, 0),
                     car.source, nominal_arrival))
    if view.main_rate_estimate > 0:
        headway = 3600 / view.main_rate_estimate
        for arrival in np.arange(headway, horizon, headway):
            estimate = arrival + road.section / 27
            rows.append((estimate, "M", estimate))
    if ego_at is not None:
        rows.append((ego_at, "E", ego_at))
    gap = 3600 / view.supply if view.supply else 1.35
    next_service = max(0, view.outlet_wait - (road.outlet - road.section) / 8)
    # Couple vehicles in upstream order, with the prospective ramp arrival inserted by time.
    if ego_at is not None:
        index = next((i for i, row in enumerate(rows[:-1]) if row[2] >= ego_at), len(rows) - 1)
        rows.insert(index, rows.pop())
    main_times, all_times = [], []
    for arrival, source, _ in rows:
        crossing = max(arrival, next_service)
        next_service = crossing + gap
        all_times.append(crossing)
        if source == "M":
            main_times.append(crossing)
    return (sum(t < horizon for t in main_times), sum(t < horizon for t in all_times),
            np.array(main_times))


def ramp_crossing(view, duration, delay, acceleration):
    e = view.ego
    time = duration + delay
    speed = max(9, min(28, e.v + acceleration * time / 2))
    return time + max(0, view.road.section - e.s - (e.v + speed) * time / 2) / speed


def continuation_set(view, option, target_gap, front, rear, times, name):
    dt = times[0]
    change = round(1 / dt)
    desired = -3.0 if name == "wait" else matching_accel(view.ego, target_gap)
    s, v, a, j = projected_ego(view.ego, option.accel, dt, len(times), desired, change)
    if name == "wait":
        if s[-1] + v[-1] ** 2 / 6 <= view.road.ramp_end - LENGTH / 2:
            yield (0, None, 3 + option.accel ** 2 / 32, True, np.inf, np.inf)
        return
    comfort = float(np.mean((a / 2) ** 2 + (j / 2.5) ** 2)) / 2
    for duration in DURATIONS:
        safety, m_f, m_b = merge_safety(s, v, front, rear, times, 1, duration, view.road)
        if np.any(safety):
            ego_at = ramp_crossing(view, duration, 1, option.accel)
            yield (duration, ego_at, (1 + duration) / 4 + comfort, safety, m_f, m_b)


def allowed_delays(options, mask, view, baseline, weights, delay, rear_id, name, gap_key):
    for duration, ego_at, cost, safety, m_f, m_b in options:
        if np.all(np.broadcast_to(safety, mask.shape)[mask]):
            margin_f = float(np.min(np.broadcast_to(m_f, mask.shape)[mask]))
            margin_b = float(np.min(np.broadcast_to(m_b, mask.shape)[mask]))
            break
    else:
        return None
    mass = weights[mask]
    mean_delay = float(np.average(delay[mask], weights=mass)) if mass.sum() else float(delay[mask].max())
    n_main, n_total, cohort = crossing_proxy(view, ego_at, rear_id, mean_delay)
    base_count, _, base_cohort = baseline
    delay_diff = float(np.mean(cohort - base_cohort)) if len(cohort) else 0.0
    return dict(key=name, gap=gap_key, duration=duration, count=n_main - base_count,
                total=n_total, delay=delay_diff, cost=cost, margin_f=margin_f, margin_b=margin_b)


def branch_posterior(prior, p_y, k_mass, y_mass):
    joint = prior * ((1 - p_y) * k_mass + p_y * y_mass)
    probability = float(joint.sum())
    return (joint / probability if probability > 0 else prior), probability


def branch_response(view, option, target, rear, prefix_mask, weights, posterior_mass, beliefs, models, times):
    """Reforecast from the observation time, preserving the committed prefix."""
    if target.rear is None or rear is None:
        return rear, None, None
    dt = times[0]
    n_obs = round(1 / dt)
    k = n_obs - 1
    ps, vs, acc, _ = projected_ego(view.ego, option.accel, dt, len(times))
    e = Vehicle(view.ego.id, "R", ps[k], vs[k], acc[k], view.ego.d)
    same = target.rear.id == option.gap.rear.id
    current_mass = posterior_mass if same else beliefs.get(target.rear.id)
    selected = weights[prefix_mask]

    def at_observation(car, trajectories=None):
        if car is None:
            return None
        s, v = trajectories if trajectories is not None else predict_vehicle(car, times)
        if s.ndim == 2:
            samples = (s[prefix_mask, k], v[prefix_mask, k])
            s_1, v_1 = (float(np.average(a, weights=selected)) if selected.sum() else float(a.mean())
                        for a in samples)
            initial_a = (v_1 - car.v) / (k * dt + dt)
        else:
            s_1, v_1, initial_a = s[k], v[k], car.a
        return Vehicle(car.id, car.source, s_1, v_1, float(initial_a), car.d)

    context = Context(e, at_observation(target.rear, rear),
                      at_observation(target.front), at_observation(target.follower),
                      matching_accel(e, target), view.road)
    response = nominal(context, dt)
    if not any(response.feasible):
        return None, None, None
    py = float(current_mass @ yield_probability(response.delta, response.gain, beliefs.angles,
                                                models.beta, response.feasible))
    # Keep the previous K/Y pulse until its permissible handoff. Later samples share that prefix.
    handoff = round((2.1 if same else 1.0) / dt)
    n = len(times) - handoff
    if n <= 0:
        return rear, py, 0.0
    start = handoff - n_obs
    tau = np.arange(start, start + n) * dt / 4
    phi = np.column_stack((np.ones(n), tau, tau ** 2))
    phi[tau >= 1] = 0
    action_paths = {}
    for action in np.flatnonzero(response.feasible):
        given = models.gmm[action].condition(context.features())
        increment = (response.a[action, start:start + n] +
                     phi @ (given.weights @ given.means))
        action_paths[action] = increment
    base = action_paths[0] if 0 in action_paths else action_paths[1]
    # Restart every continuation at its own prefix endpoint. Include both actions
    # and keep the original mandatory trajectories in the safety envelope.
    rs, rv = (np.array(x, copy=True) for x in rear)
    anchor_s, anchor_v = rs[..., handoff - 1, None], rv[..., handoff - 1, None]
    for value in action_paths.values():
        speed = np.maximum(0, anchor_v + np.cumsum(value * dt))
        previous = np.concatenate((anchor_v, speed[..., :-1]), axis=-1)
        position = anchor_s + np.cumsum((speed + previous) * dt / 2, axis=-1)
        rs[..., handoff:] = np.maximum(rs[..., handoff:], position)
        rv[..., handoff:] = np.maximum(rv[..., handoff:], speed)
    weighted = (1 - py) * action_paths.get(0, base) + py * action_paths.get(1, base)
    lost_distance = float(np.maximum(0, np.cumsum((base - weighted) * dt)).sum() * dt)
    return (rs, rv), py, lost_distance / max(5, context.rear.v)


def assess(view, option, candidate_gaps, beliefs, models, dt, samples, rng, baseline, strategy, nominal_cache,
           response_after_observation=False, posterior_mode="branch"):
    gap = option.gap
    ctx = Context(view.ego, gap.rear, gap.front, gap.follower, option.accel, view.road)
    ref = nominal(ctx, dt, cache=nominal_cache)
    if not any(ref.feasible):
        return None
    phi = basis(dt)[:round(1 / dt)]
    w = beliefs.get(gap.rear.id)
    p_y = yield_probability(ref.delta, ref.gain, beliefs.angles, models.beta, ref.feasible)
    conditionals = tuple(m.condition(ctx.features()) for m in models.gmm)
    evidence = Evidence(ctx, ref, conditionals, p_y, phi, dt, models.sigma)
    s, v, cond_mass, actions, observed = phased_rollout(
        ctx, ref, conditionals, dt, samples, rng, models.sigma,
    )
    weights = cond_mass * np.where(actions == 1, w @ p_y, 1 - w @ p_y)
    categories = evidence.bins(observed) if all(ref.feasible) else np.ones(len(observed), dtype=int)
    times = time_axis(dt)
    front, rear = constant_forecast(gap, times)
    options = [("original", gap, front, (s, v))]
    for other in candidate_gaps:
        if other.key == gap.key:
            continue
        front_other, rear_other = constant_forecast(other, times)
        if other.front and other.front.id == gap.rear.id:
            front_other = s, v
        if other.rear and other.rear.id == gap.rear.id:
            rear_other = s, v
        elif other.rear:
            context = Context(view.ego, other.rear, other.front, other.follower, 0.0, view.road)
            response = nominal(context, dt, cache=nominal_cache)
            if not any(response.feasible):
                continue
            py = float(beliefs.get(other.rear.id) @ yield_probability(
                response.delta, response.gain, beliefs.angles, models.beta, response.feasible,
            ))
            # Both nominal responses remain in the alternate gap envelope.
            ahead = 0 if response.feasible[0] else 1
            rear_other = response.s[ahead], response.v[ahead]
            if py > 0 and response.feasible[1] and front_other is not None:
                rear_other = np.maximum(rear_other[0], response.s[1]), np.maximum(rear_other[1], response.v[1])
        options.append(("switch", other, front_other, rear_other))
    options.append(("wait", gap, front, rear))
    prepared = [(name, target_gap, list(continuation_set(view, option, target_gap, f, b, times, name)))
                for name, target_gap, f, b in options]
    if not any(plans for name, _, plans in prepared if name != "wait"):
        return None
    index = round(4 / dt) - 1
    delay = np.maximum(0, (ref.s[0, index] - s[:, index]) / np.maximum(5, v[:, index]))
    if strategy == "single_stage":
        categories = np.ones_like(categories)
    groups = []
    for ix, label in enumerate(BRANCHES):
        mask = categories == ix
        if not mask.any():
            continue
        probability_by_action = [cond_mass[mask & (actions == b)].sum() for b in (0, 1)]
        updated_mass, prob = branch_posterior(w, p_y, *probability_by_action)
        updated = statistics(beliefs.angles, updated_mass) if prob else {}
        if response_after_observation and prob:
            prepared_for_group = []
            for name, target_gap, f, b in options:
                rear, py_after, extra_delay = (
                    branch_response(view, option, target_gap, b, mask, weights,
                                    w if posterior_mode == "frozen" else updated_mass,
                                    beliefs, models, times)
                    if name != "wait" and target_gap.rear is not None else (b, None, 0)
                )
                if py_after is None and name != "wait" and target_gap.rear is not None:
                    continue
                plans = list(continuation_set(view, option, target_gap, f, rear, times, name))
                prepared_for_group.append((name, target_gap, plans, py_after, extra_delay))
        else:
            prepared_for_group = [(*p, None, 0) for p in prepared]
        options_for_group = []
        for name, target_gap, plans, py_after, extra_delay in prepared_for_group:
            row = allowed_delays(plans, mask, view, baseline, weights, delay + extra_delay,
                                 gap.rear.id, name, target_gap.key)
            if row:
                row["continuation_p_y"] = py_after
                row["continuation_rear_id"] = target_gap.rear.id if target_gap.rear else None
                options_for_group.append(row)
        if not options_for_group:
            return None
        groups.append((label, prob, options_for_group, updated))
    cumulative, credible = 0.0, set()
    for label, prob, _, _ in sorted(groups, key=lambda g: (-g[1], g[0])):
        if cumulative < 0.95:
            credible.add(label)
            cumulative += prob
    best = None
    for combination in product(*(group[2] for group in groups)):
        expected_delay = sum(row["delay"] * group[1] for row, group in zip(combination, groups))
        delta = min((row["count"] for row, group in zip(combination, groups)
                     if group[0] in credible), default=0)
        guard = view.delay_guard_s if view.delay_proxy_mode == "calibrated" else 0.0
        if strategy != "unprotected" and (delta < 0 or expected_delay + guard > 1e-8):
            continue
        reward = (
            sum(row["total"] * group[1] for row, group in zip(combination, groups)),
            -sum(row["cost"] * group[1] for row, group in zip(combination, groups)),
        )
        if best is None or reward > best[0]:
            best = reward, combination, expected_delay, delta
    if not best:
        return None
    reward, choices, option.delta_delay, option.delta_count = best
    option.total_count = reward[0]
    option.coverage = cumulative
    option.policy = {group[0]: dict(probability=group[1], **row, **group[3])
                     for group, row in zip(groups, choices)}
    option.front_margin = min(row["margin_f"] for row in choices)
    option.rear_margin = min(row["margin_b"] for row in choices)
    option.evidence = evidence
    return reward, option


def decide(view, beliefs, models, dt, samples, rng, strategy, allow_observe=True, preferred=None,
           response_after_observation=False, posterior_mode="branch",
           upstream_candidates=None, upstream_accels=None, deadline=None):
    e, road = view.ego, view.road
    original_candidates = gaps(view)
    candidates = original_candidates if upstream_candidates is None else upstream_candidates
    direct = nominal_direct(view, dt, candidates, upstream_accels)
    fallback = Option(candidates[len(candidates) // 2], "wait", -3,
                      risk_fallback=not braking_safe(view, dt))
    if strategy == "deterministic":
        return direct[0] if direct else fallback, []
    comparator = direct if upstream_candidates is None else nominal_direct(view, dt, original_candidates)
    if comparator:
        base = comparator[0]
        base_ego = ramp_crossing(view, base.duration, 0, base.accel)
    else:
        base_ego = None
    baseline = crossing_proxy(view, base_ego)
    results, audit = [], []
    nominal_cache = {}
    times = time_axis(dt, 4.8)
    for index, option in enumerate(direct):
        if index > 5:
            break
        if deadline is not None and perf_counter() >= deadline:
            return fallback, audit
        gap = option.gap
        if gap.rear is not None and abs(e.s - gap.rear.s) < 100:
            ctx = Context(e, gap.rear, gap.front, gap.follower, option.accel, road)
            response = nominal(ctx, dt, cache=nominal_cache)
            if not any(response.feasible):
                continue
            c = tuple(m.condition(ctx.features()) for m in models.gmm)
            rear_s, rear_v, _, _, _ = phased_rollout(ctx, response, c, dt, samples, rng, models.sigma)
            ps, pv, _, _ = projected_ego(e, option.accel, dt, len(times))
            lead, _ = constant_forecast(gap, times)
            okay, f, b = merge_safety(ps, pv, lead, (rear_s[:, :len(times)], rear_v[:, :len(times)]),
                                      times, 0, option.duration, road)
            if not np.all(okay):
                continue
            option.front_margin, option.rear_margin = float(np.min(f)), float(np.min(b))
        count, option.total_count, cohort = crossing_proxy(
            view, ramp_crossing(view, option.duration, 0, option.accel),
        )
        option.delta_count = count - baseline[0]
        option.delta_delay = float(np.mean(cohort - baseline[2])) if len(cohort) else 0.0
        option.coverage = 1.0
        audit.append(option)
        guard = view.delay_guard_s if view.delay_proxy_mode == "calibrated" else 0.0
        if strategy == "unprotected" or (option.delta_count >= 0 and option.delta_delay + guard <= 1e-8):
            results.append(((option.total_count, -option.duration / 4 - option.accel ** 2 / 16), option))
    if allow_observe and e.s + LENGTH / 2 + e.v * 4.05 < road.ramp_end:
        for gap in candidates:
            if gap.rear is None or not -18 < e.s - gap.rear.s < 70:
                continue
            for acceleration in dict.fromkeys((matching_accel(e, gap), 0.0)):
                option = Option(gap, "observe", acceleration)
                evaluated = assess(view, option, candidates, beliefs, models, dt, samples, rng,
                                   baseline, strategy, nominal_cache, response_after_observation,
                                   posterior_mode)
                if evaluated:
                    results.append(evaluated)
                    audit.append(option)
    if results:
        results.sort(key=lambda row: (-row[0][0], -row[0][1], row[1].gap.key, row[1].mode))
        if preferred is not None:
            valid = [row for row in results if row[1].mode == "merge" and row[1].gap.key == preferred]
            if valid:
                return valid[0][1], audit
        return results[0][1], audit
    return fallback, audit
