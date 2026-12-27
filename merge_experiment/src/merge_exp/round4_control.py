"""Round-four response choices, common-prefix continuation and execution."""

from dataclasses import dataclass, replace
from itertools import product
from time import perf_counter

import numpy as np

from .belief import statistics, yield_probability
from .corridor import adverse_corridor, shift_corridor
from .driver import LENGTH, Vehicle, clip
from .game import BRANCHES, Evidence, Gap, Option, constant_forecast, gaps, nominal_direct, phased_rollout
from .planner import (ACC, bounded_jerk, integrate, lane_position, merge_safety, mpc,
                      predict_vehicle, projected_ego, time_axis)
from .response import Context, basis, nominal
from .round4_graph import Window, roll_states, stopping_position, windows
from .round4_proxy import compare, vehicle_effects
from .safety import check_first_step as check_first_step, sampled_stop
from .upstream import retained_reserve_accel

ARMS = {
    "w1": ("legacy", "legacy", "gmm", "online"),
    "w2": ("recovery", "legacy", "gmm", "online"),
    "m1": ("recovery", "single", "gmm", "online"),
    "m2_g_o": ("recovery", "branch", "gmm", "online"),
    "m2_g_f": ("recovery", "branch", "gmm", "fixed"),
    "m2_g_n": ("recovery", "branch", "gmm", "logit"),
    "m2_c_o": ("recovery", "branch", "cvae", "online"),
    "m2_c_f": ("recovery", "branch", "cvae", "fixed"),
    "m2_c_n": ("recovery", "branch", "cvae", "logit"),
    "m2_det": ("recovery", "branch", "gmm", "deterministic"),
}


@dataclass(frozen=True)
class Setting:
    wait: str
    mode: str
    predictor: str
    svo: str

    @classmethod
    def for_arm(cls, arm):
        return cls(*ARMS[arm])


def all_gaps(view):
    cars = sorted(view.main, key=lambda c: (-c.s, c.id))
    return {pair.key: pair for pair in (
        Gap(front, rear, cars[i + 2] if i + 2 < len(cars) else None)
        for i, (front, rear) in enumerate(zip(cars, cars[1:]))
    )}


def action_probabilities(ref, ctx, model, angles, mode):
    if not any(ref.feasible):
        raise ValueError("no feasible response")
    if not all(ref.feasible):
        return np.full(len(angles), ref.feasible[1], dtype=float)
    if mode == "logit":
        return np.full(len(angles), model.logit.predict_proba(ctx.features()[None])[0, 1])
    if mode == "deterministic":
        return np.zeros(len(angles))
    theta = model.fixed_angle if mode == "fixed" else angles
    probability = yield_probability(ref.delta, ref.gain, theta, model.beta)
    return np.broadcast_to(probability, angles.shape)


def prefix_evidence(controller, view, pair, commands, config):
    from .sim import random_stream

    model = controller.models
    dt = controller.dt
    sample_count = controller.settings["samples_per_response"]
    signal = clip(view.ego.a + controller.control * sum(commands), *ACC)
    ctx = Context(view.ego, pair.rear, pair.front, pair.follower, signal, view.road)
    ref = nominal(ctx, dt)
    if not any(ref.feasible):
        return None
    p = action_probabilities(ref, ctx, model, controller.beliefs.angles, config.svo)
    rng = random_stream(controller.episode, controller.seed, pair.rear.id, view.tick, "round4")
    if config.predictor == "cvae":
        cvae = controller.settings["runtime_cvae"]
        given = tuple(cvae.condition(ctx.features(), b, rng, sample_count) for b in (0, 1))
    else:
        given = tuple(m.condition(ctx.features()) for m in model.gmm)
    evidence = Evidence(ctx, ref, given, p, basis(dt)[:round(1 / dt)], dt, model.sigma)
    rng = random_stream(controller.episode, controller.seed, pair.rear.id, view.tick, "round4_scenarios")
    s, v, weight, actions, observed = phased_rollout(ctx, ref, given, dt, sample_count, rng, model.sigma)
    finite = np.isfinite(s).all(axis=1) & np.isfinite(v).all(axis=1)
    accel = np.diff(v, axis=1, prepend=pair.rear.v) / dt
    valid = finite & (accel.min(axis=1) >= -3.2) & (accel.max(axis=1) <= 2.7)
    invalid = float(np.sum(weight[~valid]))
    weight = np.where(valid, weight, 0.0)
    for b in (0, 1):
        group = actions == b
        total = weight[group].sum()
        if total:
            weight[group] /= total
    probability = float(controller.beliefs.get(pair.rear.id) @ p)
    mass = weight * np.where(actions == 1, probability, 1 - probability)
    bins = evidence.bins(observed) if all(ref.feasible) else np.ones(len(observed), dtype=int)
    if config.mode == "single":
        bins = np.ones(len(observed), dtype=int)
    return evidence, (s, v), actions, weight, mass, bins, invalid


def trajectory(window, dt):
    t = time_axis(dt, len(window.s) * dt)
    return t, np.asarray(window.s), np.asarray(window.v), window.info.t_lateral_window[0], window.info.lateral_duration


def extend(states, length, dt):
    p, v = states
    if p.shape[-1] >= length:
        return p[..., :length], v[..., :length]
    n = length - p.shape[-1]
    time = np.arange(1, n+1) * dt
    shape = (*p.shape[:-1], n)
    return (np.concatenate((p, p[..., -1, None] + v[..., -1, None] * time), axis=-1),
            np.concatenate((v, np.broadcast_to(v[..., -1, None], shape)), axis=-1))


def pose(car, path, k, dt):
    return Vehicle(car.id, car.source, float(path[0][k]), float(path[1][k]),
                   clip((path[1][k] - path[1][max(0, k-1)]) / dt, *ACC), car.d)


def checked_shift(controller, view, plan, pair, elapsed=0.0, rear_path=None, front_path=None, band=None):
    """Track the graph's actual align state in QP, then replay the full swept path at dt."""
    duration = plan.info.lateral_duration
    ego, road = view.ego, view.road
    dt, control = controller.dt, controller.control
    if band is None:
        band = shift_corridor(view, plan, pair, dt, control, elapsed,
                             front_path=front_path, rear_path=rear_path)
    horizon = len(band.times) * control
    optimizer = mpc(control, horizon)
    result = optimizer.solve(ego, band.position, band.speed, band.lower, band.upper)
    if result is None:
        return None
    s, v, a = ego.s, ego.v, ego.a
    positions, speeds = [], []
    for j in result:
        for _ in range(round(control / dt)):
            s, v, a = integrate(s, v, a, float(j), dt)
            positions.append(s)
            speeds.append(v)
    times = time_axis(dt, horizon)
    if elapsed != 0:
        return float(result[0]), positions, speeds
    f, b = constant_forecast(pair, times)
    f = front_path if front_path is not None else f
    b = rear_path if rear_path is not None else b
    safe, _, _ = merge_safety(np.asarray(positions), np.asarray(speeds), f, b, times, 0, duration, road)
    return (float(result[0]), positions, speeds) if safe else None


def recovery_shift(controller, view, plan, pair, elapsed=0.0):
    """Check a lateral path against bounded adverse front and rear motion."""
    band, front, rear = adverse_corridor(view, plan, pair, controller.dt, controller.control, elapsed)
    return checked_shift(controller, view, plan, pair, elapsed,
                         rear_path=rear, front_path=front, band=band)


def fallback(view, dt, control, config):
    reserve = view.road.ramp_end - LENGTH / 2 - view.ego.s
    if config == "legacy":
        return retained_reserve_accel(view, 45.0)
    neighbors = sorted(view.main, key=lambda car: abs(car.s - view.ego.s))[:4]
    match = float(np.median([car.v for car in neighbors])) if neighbors else 22.0
    # Allow overlap of the final part of speed matching with the lateral maneuver.
    distance = min(150.0, 0.45 * match * 3.0 + 0.5 * match**2 / (2 * ACC[1]) + 5)
    cruising = min(match, np.sqrt(max(0, 2 * 1.5 * (reserve - distance))))
    return clip(0.8 * (cruising - view.ego.v), -3.0, 1.8)


def variants(windows_found, pairs, base, needed):
    """Offer an original gap, a reachable adjacent target and safe postponement."""
    prefix = base.jerk[:needed]
    candidates = [w for w in windows_found if w.jerk[:needed] == prefix and w.shift_step >= needed]
    if not candidates:
        candidates = [base]
    pair = pairs[(base.info.front_id, base.info.rear_id)]
    seen = {(w.info.front_id, w.info.rear_id) for w in candidates}
    from dataclasses import replace

    for alternative in pairs.values():
        if alternative.front.id != pair.rear.id and alternative.rear.id != pair.front.id:
            continue
        if alternative.key not in seen:
            info = replace(base.info, candidate_id=base.info.candidate_id + "|switch|" + alternative.rear.id,
                           front_id=alternative.front.id, rear_id=alternative.rear.id)
            candidates.append(replace(base, info=info))
    return candidates[:5]


def baseline_path(view, dt):
    direct = nominal_direct(view, dt, gaps(view))
    if not direct:
        return None
    chosen = direct[0]
    t = time_axis(dt, chosen.duration + 0.4)
    s, v, _, _ = projected_ego(view.ego, chosen.accel, dt, len(t))
    return t, s, v, 0.0, chosen.duration


def branch_options(controller, view, prefix, model_state, menu, pairs, ref, expected_bins, mode, deadline=None):
    evidence, rear, action, cond_mass, mass, bins, invalid = model_state
    dt, control = controller.dt, controller.control
    n = round(1 / dt)
    e = view.ego
    # Reintegrate the exact chosen jerk prefix irrespective of the observation branch.
    prefix_s, prefix_v, prefix_a = [], [], []
    s, v, a = e.s, e.v, e.a
    for j in prefix.jerk[:round(1/control)]:
        for _ in range(round(control/dt)):
            s, v, a = integrate(s, v, a, j, dt)
            prefix_s.append(s)
            prefix_v.append(v)
            prefix_a.append(a)
    end = view.road.ramp_end - LENGTH / 2
    if controller.settings.get("parking_model") == "sampled_graph":
        stop = sampled_stop(s, v, a, dt, control, end, mode="comfort").status == "safe"
    else:
        stop = stopping_position(np.array([[s, v, a]]))[0] <= end + 1e-7
    mode_proxy = controller.settings["round4_proxy"]
    p_total = mass.sum()
    if p_total <= 0:
        return None
    groups = []
    guard = controller.settings.get("round4_delay_guard", 0) if mode_proxy == "id_calibrated" else 0
    prior = controller.beliefs.get(evidence.ctx.rear.id)
    for obs in expected_bins:
        chosen = bins == obs
        prob = float(mass[chosen].sum() / p_total)
        if not chosen.any():
            continue
        labeled = [float(cond_mass[chosen & (action == b)].sum()) for b in (0, 1)]
        condition = prior * ((1 - evidence.p_y) * labeled[0] + evidence.p_y * labeled[1])
        if condition.sum() > 0:
            condition /= condition.sum()
        else:
            condition = prior
        b_motion = float(mass[chosen & (action == 1)].sum() / max(1e-12, mass[chosen].sum()))
        evidence_safety = chosen & ((mass > 0) | (cond_mass == 0))
        if not evidence_safety.any():
            evidence_safety = chosen
        nearby_response = 0.65 * b_motion
        refs = []
        if stop:
            delta, total, delay = compare(view, None,
                vehicle_effects(evidence.ctx.rear.id, nearby_response), ref, mode_proxy)
            refs.append(dict(key="wait", gap=(), candidate=None, count=delta, total=total,
                             delay=delay, cost=4.0, p_y_after=float(condition @ evidence.p_y),
                             rear_id=evidence.ctx.rear.id, minimum_front=None, minimum_rear=None))
        for w in menu:
            if deadline is not None and perf_counter() >= deadline:
                return None
            path = trajectory(w, dt)
            times, ps, pv, start, duration = path
            f_id, r_id = w.info.front_id, w.info.rear_id
            pair = pairs[f_id, r_id]
            same = r_id == evidence.ctx.rear.id
            swap = f_id == evidence.ctx.rear.id
            pf, pr = constant_forecast(pair, times)
            seen_rear = tuple(x[evidence_safety] for x in extend(rear, len(times), dt))
            if same:
                rs, rv = seen_rear
                pr = (rs.max(axis=0), rv.max(axis=0))
            if swap:
                fs, fv = seen_rear
                pf = (fs.min(axis=0), fv.min(axis=0))
            target_refs = (pf, pr)
            pf_worst = (pf[0] - 0.6 * np.maximum(0, times-1), np.maximum(0, pf[1]-0.6))
            pr_worst = (pr[0] + 0.3 * np.maximum(0, times-1), pr[1]+0.3)
            safe, fm, rm = merge_safety(ps, pv, pf_worst, pr_worst, times, start, duration, view.road)
            if not safe:
                continue
            own = Vehicle(e.id, e.source, prefix_s[-1], prefix_v[-1], prefix_a[-1], e.d)
            at_obs = Context(own, pose(pair.rear, target_refs[1], n-1, dt),
                       pose(pair.front, target_refs[0], n-1, dt), None, w.info.target_accel, view.road)
            projected = nominal(at_obs, dt)
            if not any(projected.feasible):
                continue
            probabilities = action_probabilities(projected, at_obs, controller.models,
                                               controller.beliefs.angles, mode.svo)
            pi = condition if same else controller.beliefs.get(r_id)
            p_y_after = float(pi @ probabilities)
            at_shift = round(start / dt)
            initial = (e.s, e.v, e.a) if not at_shift else (
                       ps[at_shift-1], pv[at_shift-1], w.a[at_shift-1])
            ego_at_shift = Vehicle(e.id, e.source, *initial, e.d)
            launch_view = type(view)(view.tick + at_shift, view.road, ego_at_shift, view.main,
                                     view.supply, view.main_rate_estimate, view.outlet_wait)
            track_count = max(1, round((duration + control)/control)) * round(control/dt)
            if len(times) - at_shift < track_count:
                continue
            interval = slice(at_shift, at_shift + track_count)
            optimized = checked_shift(controller, launch_view, w, pair,
                              rear_path=tuple(x[interval] for x in pr_worst),
                              front_path=tuple(x[interval] for x in pf_worst))
            if optimized is None:
                continue
            _, sp, sv = optimized
            optimized_path = (times[:at_shift+len(sp)], np.r_[ps[:at_shift], sp], np.r_[pv[:at_shift], sv],
                              start, duration)
            effects = vehicle_effects(evidence.ctx.rear.id, nearby_response, r_id, 0.4 * p_y_after)
            delta, total, delay = compare(view, optimized_path, effects, ref, mode_proxy)
            cost = (start + duration) / 4 + 0.035 * sum(j*j for j in w.jerk) * control
            refs.append(dict(key="original" if same else "switch", gap=(f_id, r_id), candidate=w,
                             count=delta, total=total, delay=delay, cost=cost,
                             p_y_after=p_y_after, rear_id=r_id, minimum_front=float(fm), minimum_rear=float(rm)))
        if not refs:
            return None
        groups.append((BRANCHES[obs], prob, refs, statistics(controller.beliefs.angles, condition)))
    covered = set()
    coverage = 0.0
    for label, p, _, _ in sorted(groups, key=lambda row: (-row[1], row[0])):
        if coverage < 0.95:
            covered.add(label)
            coverage += p
    best = None
    for selection in product(*(group[2] for group in groups)):
        if not any(row["candidate"] is not None and group[1] > 0
                   for row, group in zip(selection, groups)):
            continue
        expected_delay = sum(row["delay"] * group[1] for row, group in zip(selection, groups))
        delta = min((row["count"] for row, group in zip(selection, groups) if group[0] in covered), default=0)
        if expected_delay + guard > 1e-8 or delta < 0:
            continue
        score = (sum(row["total"] * group[1] for row, group in zip(selection, groups)),
                 -sum(row["cost"] * group[1] for row, group in zip(selection, groups)))
        if best is None or score > best[0]:
            policy = {group[0]: (row, group[1], group[3]) for row, group in zip(selection, groups)}
            best = score, policy, expected_delay, delta, coverage, invalid
    return best



@dataclass
class Active:
    window: Window
    started: int
    policy: dict | None = None
    waiting_observation: bool = False


class Runtime:
    def __init__(self, arm, deterministic_recovery=False):
        self.arm = arm
        self.config = Setting.for_arm(arm)
        self.deterministic_recovery = deterministic_recovery
        if deterministic_recovery:
            self.config = replace(self.config, mode="legacy")
        self.last_restart_signature = None
        self.last_search_tick = None
        self.last_wait_sample = None
        self.active = None
        self.merge_window = None
        self.next_search = 0
        self.head = None

    def interrupt(self):
        self.active = None
        self.next_search = 0

    def wait(self, controller, view, override=None):
        target = fallback(view, controller.dt, controller.control, self.config.wait) if override is None else override
        if controller.settings.get("restart_control") and override is None:
            from .round5_recovery import recovery_wait

            target, remain, needs = recovery_wait(view)
            if controller.settings.get("round7_early") or controller.settings.get("round8_reanchor"):
                from .round7 import waiting_target

                reserve = (controller.settings.get("round8_wait_reserve_m", 45.) if controller.settings.get("round8_reanchor")
                           else controller.settings.get("round7_wait_reserve_m", 20.))
                target, remain, needs = waiting_target(view, reserve)
            interval = round(3.0/controller.dt)
            if self.last_wait_sample is None or view.tick - self.last_wait_sample >= interval:
                self.last_wait_sample = view.tick
                controller.record(view, None, "round5_hold", executed=False,
                                  remaining_m=remain, required_m=needs, acceleration_target=target)
        j = bounded_jerk(view.ego.a, target, controller.control)
        if controller.settings.get("parking_model") == "sampled_graph" and override is None:
            stop = controller.check_step(view, j, stop_mode="comfort")
            if not stop.safe:
                target = ACC[0]
                j = bounded_jerk(view.ego.a, target, controller.control)
                if controller.settings.get("trace_stop_checks"):
                    controller.record(view, None, "round5_comfort_wait_limited", executed=False,
                                      stop_kind=stop.stop_mode, stop_status=stop.stop_status,
                                      stopping_margin_m=stop.tail, check_reason=stop.reason)
        controller.wait_target = target
        controller.last_signal = "wait"
        controller.jerk = j
        return j

    def record_plan(self, controller, view, window, pair, reason, **fields):
        m = window.info
        if ":early:" in m.candidate_id:
            fields.update(early_wait_loses_window=window.wait_loses_window, early_speed_interval=window.velocity_interval,
                          early_margin_m=window.start_slack_m, early_prefix_accel=window.alignment_acceleration)
        if ":moving:" in m.candidate_id:
            fields.update(moving_alignment_interval=window.alignment_interval, moving_margin_m=window.nominal_min_margin,
                          moving_approach_target=window.approach_target, moving_pair_scope="observed_actual_pair")
        controller.record(view, Option(pair, "approach", m.target_accel), reason, candidate=m.candidate_id,
                          launch_low_s=m.t_launch_window[0], launch_high_s=m.t_launch_window[1],
                          lateral_low_s=m.t_lateral_window[0], lateral_high_s=m.t_lateral_window[1],
                          lateral_duration_s=m.lateral_duration, align_position_m=m.s_align,
                          align_speed_mps=m.v_align, graph_prefix=m.prefix,
                          graph_exit=m.fallback, required_response=m.required_response,
                          graph_margins=m.margins, expires_at=m.expires_at,
                          comfort_stop_margin_m=window.comfort_stop_margin,
                          comfort_stop_status=window.comfort_stop_status, **fields)

    def observe_done(self, controller, view, active):
        obs = controller.observation
        if obs is None:
            self.interrupt()
            return False
        current = next((v for v in view.main if v.id == obs.evidence.ctx.rear.id), None)
        controller.observation = None
        if current is None or view.tick != obs.end:
            controller.counts["observation_aborted"] += 1
            controller.record(view, obs.option, "observation_aborted", obs_window_id=obs.start)
            self.interrupt()
            return False
        z = current.v - obs.start_speed
        likelihoods = obs.evidence.log_likelihood(z)
        updated = (self.config.svo == "online" and controller.beliefs.update(
            current.id, obs.start, obs.end, obs.evidence.p_y, likelihoods,
        ))
        controller.counts["posterior_updates"] += int(updated)
        bin_name = BRANCHES[int(obs.evidence.bins(z))]
        key = "mixed" if self.config.mode == "single" else bin_name
        chosen = (active.policy or {}).get(key)
        if not chosen:
            chosen = (active.policy or {}).get("mixed")
        row = chosen[0] if chosen else {}
        window = row.get("candidate")
        distinct = len({(r["key"], r["gap"], r["candidate"].shift_step if r["candidate"] else -1)
                        for r, _, _ in (active.policy or {}).values()})
        controller.record(view, obs.option, "round4_observation", obs_window_id=obs.start,
                          observed_z=z, evidence_bin=bin_name, posterior_updated=updated,
                          log_likelihood_k=float(likelihoods[0]), log_likelihood_y=float(likelihoods[1]),
                          distinct_branches=distinct, continuation=row.get("key", "wait"),
                          continuation_gap=row.get("gap", ()), result_candidate=window.info.candidate_id if window else None,
                          continuation_p_y=row.get("p_y_after"), continuation_rear_id=row.get("rear_id"))
        if window:
            active.window = window
            active.waiting_observation = False
            return True
        self.interrupt()
        self.next_search = view.tick + controller.control_ticks
        return False

    def command(self, controller, view, pairs):
        active = self.active
        if active is None:
            return None
        if active.waiting_observation:
            obs = controller.observation
            if obs is None:
                self.interrupt()
                return None
            if view.tick >= obs.end and not self.observe_done(controller, view, active):
                return self.wait(controller, view, -3.0)
        w = active.window
        pair = pairs.get((w.info.front_id, w.info.rear_id))
        step = (view.tick - active.started) // controller.control_ticks
        if pair is None or (view.tick * controller.dt > w.info.expires_at + 1e-8):
            controller.record(view, controller.option, "round4_window_lost",
                              candidate=w.info.candidate_id, requested_gap=(w.info.front_id, w.info.rear_id))
            if controller.observation:
                controller.counts["observation_aborted"] += 1
                controller.observation = None
            self.interrupt()
            return None
        if step < w.shift_step:
            j = w.jerk[step]
            early = ":early:" in w.info.candidate_id
            reanchor = ":moving:" in w.info.candidate_id and controller.settings.get("round8_reanchor")
            if early or reanchor:
                band = adverse_corridor(view, w, pair, controller.dt, controller.control,
                                        forecast_launch=(w.shift_step-step)*controller.control)[0]
                if np.any(band.width < -1e-8):
                    self.record_plan(controller, view, w, pair, "round4_window_lost", executed=False,
                                     reject_reason="moving_corridor_changed" if reanchor else "early_corridor_changed")
                    self.interrupt()
                    return None
            checked = controller.check_step(view, j, stop_mode="comfort" if early or reanchor else "emergency")
            if checked.safe:
                controller.jerk = j
                controller.last_signal = "observe" if active.waiting_observation else "approach"
                return j
            controller.record(view, controller.option, "round4_prefix_rejected",
                              candidate=w.info.candidate_id, guard_reason=checked.reason)
        else:
            controller.counts["merge_attempts"] += 1
            old = perf_counter()
            solve = recovery_shift if self.deterministic_recovery else checked_shift
            solved = solve(controller, view, w, pair)
            elapsed = 1000 * (perf_counter() - old)
            controller.mpc_timings.append(elapsed)
            controller.round4_times["control"].append(elapsed)
            if solved:
                j, s, v = solved
                times = time_axis(controller.dt, len(s) * controller.dt)
                path = (times, s, v, 0.0, w.info.lateral_duration)
                scored = compare(view, path, {}, baseline_path(view, controller.dt),
                                 controller.settings["round4_proxy"])
                guard = controller.settings.get("round4_delay_guard", 0) if controller.settings["round4_proxy"] == "id_calibrated" else 0
                checked = controller.check_step(view, j, w.info.lateral_duration)
                approved = checked.safe and scored[0] >= 0 and scored[2] + guard <= 1e-8
                screen_passed, main_fields = True, {}
                if approved and controller.settings.get("round7_protection"):
                    screen_passed, main_fields = self.mainline_screen(controller, view, path, "execution", w)
                if approved and screen_passed:
                    option = Option(pair, "merge", w.info.target_accel, w.info.lateral_duration,
                                    delta_count=scored[0], delta_delay=scored[2])
                    controller.track_gap(option)
                    controller.merge = controller.option = option
                    controller.merge_started = view.tick
                    controller.last_signal = "merge"
                    controller.jerk = j
                    self.merge_window = w
                    self.active = None
                    self.record_plan(controller, view, w, pair, "round4_shift",
                                     observed_align_position_m=view.ego.s, observed_align_speed_mps=view.ego.v,
                                     jerk_executed=j, main_delta_count=scored[0], main_delta_delay=scored[2])
                    return j
                reason = (checked.reason if not checked.safe else
                          "mainline_proxy" if screen_passed else "round7_mainline_protection")
            else:
                reason = "trajectory_mpc"
            controller.counts["rejected_merges"] += 1
            self.record_plan(controller, view, w, pair, "round4_shift_rejected", reject_reason=reason,
                             executed=False)
        if controller.observation:
            controller.counts["observation_aborted"] += 1
            controller.observation = None
        self.interrupt()
        self.next_search = view.tick + controller.control_ticks
        return self.wait(controller, view, -3.0)

    def mainline_screen(self, controller, view, path, stage, window):
        from .round7 import protection

        start = perf_counter()
        allowed, data = protection(view, path, None, controller.settings)
        elapsed = (perf_counter()-start)*1000
        controller.round4_times["mainline_screen"].append(elapsed)
        controller.record(view, None, "round7_mainline_screen", elapsed, executed=False, candidate=window.info.candidate_id,
                          mainline_passed=allowed, screen_stage=stage,
                          **{k: v for k,v in data.items() if k != "chain"})
        return allowed, data

    def choose(self, controller, view, found, pairs, deadline):
        if not found:
            return None
        ref = baseline_path(view, controller.dt)
        phase = round(1 / controller.control)
        result = None
        for w in found[:controller.settings["graph_scored"]]:
            if deadline is not None and perf_counter() >= deadline:
                break
            info = w.info
            pair = pairs[(info.front_id, info.rear_id)]
            if w.shift_step < phase or self.config.mode == "legacy":
                if info.required_response == "K":
                    path = trajectory(w, controller.dt)
                    delta, total, hold = compare(view, path, {}, ref, controller.settings["round4_proxy"])
                    if delta >= 0 and hold <= 1e-8:
                        if controller.settings.get("round7_protection"):
                            allowed, disturbance = self.mainline_screen(controller, view, path, "ranking", w)
                            if not allowed:
                                continue
                            score = (total, -disturbance["speed_loss_m"], -(info.t_lateral_window[0]+info.lateral_duration)/4)
                        else:
                            score = (total, -(info.t_lateral_window[0] + info.lateral_duration) / 4)
                        row = score, w, pair, None, None, hold, delta, 1, 0
                        if result is None or score > result[0]:
                            result = row
                continue
            before = perf_counter()
            evidence = prefix_evidence(controller, view, pair, w.jerk[:phase], self.config)
            controller.round4_times["prediction"].append(1000 * (perf_counter()-before))
            if evidence is None:
                continue
            menu = variants(found, pairs, w, phase)
            before = perf_counter()
            policies = branch_options(controller, view, w, evidence, menu, pairs, ref, range(3),
                                      self.config, deadline=deadline)
            controller.round4_times["control"].append(1000 * (perf_counter()-before))
            if policies:
                score, best, delay, delta, coverage, invalid = policies
                row = score, w, pair, evidence[0], best, delay, delta, coverage, invalid
                if result is None or score > result[0]:
                    result = row
        return result

    def direct_backup(self, controller, view, started, trigger):
        from .game import decide
        from .round5_recovery import visible_main
        from .round6 import direct_gap
        from .sim import random_stream
        from .spacetime import Candidate

        settings = controller.settings
        limit = settings["graph_budget_ms"] + settings["round6_direct_budget_ms"]
        cutoff = started + limit / 1000 if settings["enforce_deadline"] else None
        option, audit = None, []
        before = perf_counter()
        if cutoff is None or before < cutoff:
            rng = random_stream(controller.episode, controller.seed, view.ego.id, view.tick, "candidate")
            observed = replace(view, main=tuple(visible_main(view)))
            option, audit = decide(observed, controller.beliefs, controller.models, controller.dt,
                                   settings["samples_per_response"], rng, "two_stage", False,
                                   response_after_observation=settings["branch_reforecast"], deadline=cutoff)
        controller.round4_times["fallback"].append((perf_counter() - before) * 1000)
        status = "timeout" if cutoff is not None and perf_counter() >= cutoff else "no_approved_option"
        prepared = option is not None and option.mode == "merge" and status != "timeout"
        if prepared:
            pair = direct_gap(view, option.gap.key, not settings.get("round7_local_coverage", False))
            if pair is None:
                status = "pair_outside_visibility"
                prepared = False
            else:
                option = replace(option, gap=pair)
        controller.record(view, option, "round6_fallback_attempt", executed=False, trigger=trigger,
                          fallback_status="execution_pending" if prepared else status, options_scored=len(audit),
                          elapsed_from_cycle_ms=(perf_counter() - started) * 1000,
                          fallback_cutoff_ms=limit if cutoff is not None else None)
        if not prepared:
            return None
        duration, period = option.duration, controller.control
        horizon = round((duration + period) / period) * period
        ts = time_axis(controller.dt, horizon)
        s, v, a, _ = projected_ego(view.ego, option.accel, controller.dt, len(ts))
        info = Candidate(f"{view.tick}:direct_backup", *option.gap.key, (0, 0), (0, 0),
                         view.ego.s, view.ego.v, duration, (), (), option.accel, "K",
                         (option.front_margin, option.rear_margin, view.road.ramp_end - LENGTH / 2 - s[-1]),
                         view.tick * controller.dt)
        self.active = Active(Window(info, (), tuple(s), tuple(v), tuple(a), 0), view.tick)
        return self.command(controller, view, {option.gap.key: option.gap})

    def tick(self, controller, view):
        cycle_started = perf_counter()
        controller.reset_for(view.ego)
        if self.head != view.ego.id:
            self.interrupt()
            self.merge_window = None
            self.head = view.ego.id
            self.last_search_tick = self.last_restart_signature = self.last_wait_sample = None
        if view.tick % controller.control_ticks:
            return controller.jerk
        if controller.merge and self.merge_window:
            elapsed = (view.tick - controller.merge_started) * controller.dt
            near = sorted(view.main, key=lambda c: (-c.s, c.id))
            front = next((c for c in reversed(near) if c.s > view.ego.s), None)
            rear = next((c for c in near if c.s <= view.ego.s), None)
            start = perf_counter()
            solve = recovery_shift if self.deterministic_recovery else checked_shift
            if self.deterministic_recovery and abs(view.ego.d)>1.8:
                ids = {car.id:car for car in view.main}
                front = ids.get(controller.merge.gap.key[0], front)
                rear = ids.get(controller.merge.gap.key[1], rear)
            solution = solve(controller, view, self.merge_window, Gap(front, rear, None), elapsed)
            ms = (perf_counter() - start) * 1000
            controller.round4_times["control"].append(ms)
            controller.mpc_timings.append(ms)
            if solution:
                controller.jerk = solution[0]
            else:
                controller.counts["mpc_infeasible"] += 1
                controller.jerk = bounded_jerk(view.ego.a, -1.5, controller.control)
            return controller.jerk
        if controller.merge:
            return controller.legacy_calculate(view)
        if controller.settings.get("improved_candidates"):
            from .round5_recovery import recovery_pairs

            pairs = recovery_pairs(view)
        else:
            pairs = all_gaps(view)
        if controller.settings.get("round8_moving"):
            from .round8 import moving_pairs

            actual_pairs = moving_pairs(view, local=controller.settings.get("round8_local_only",False))
            pairs.update(actual_pairs)
        had_active = self.active is not None
        direct = controller.settings.get("round6_direct_backup", False)
        jerk = self.command(controller, view, pairs)
        if direct and had_active and self.active is None and controller.merge is None and jerk is not None:
            alternative = self.direct_backup(controller, view, cycle_started, "active_plan_rejected")
            return jerk if alternative is None else alternative
        if jerk is not None:
            return jerk
        if controller.settings.get("restart_control"):
            from .round5_recovery import restart_status

            ident = restart_status(view)
            changed = self.last_restart_signature is not None and ident != self.last_restart_signature
            cooldown = self.last_search_tick is None or view.tick - self.last_search_tick >= round(0.6/controller.dt)
            if changed and cooldown:
                self.next_search = view.tick
                controller.record(view, None, "round5_restart_trigger", executed=False,
                                  previous_signature=self.last_restart_signature, signature=ident)
        if view.tick < self.next_search:
            return self.wait(controller, view)
        if controller.settings.get("restart_control"):
            self.last_restart_signature = ident
            self.last_search_tick = view.tick
        started = perf_counter()
        max_ms = controller.settings["graph_budget_ms"]
        cutoff = started + max_ms / 1000 if max_ms else None
        inner = controller.settings.get("graph_inner_budget_ms", 45) / 1000
        deadline = None if cutoff is None else min(cutoff, started + inner)
        early, early_counts = [], {}
        if controller.settings.get("round8_moving"):
            from .round8 import real_windows

            quota = controller.settings.get("round8_pair_graph_ms",28.) / 1000
            early, early_counts, _ = real_windows(view,controller.dt,controller.control,controller.settings,actual_pairs,
                                                  None if deadline is None else min(deadline,started+quota))
        if controller.settings.get("round7_early"):
            from .round7 import early_windows

            quota = controller.settings.get("round7_early_graph_ms", 18.) / 1000
            early, early_counts = early_windows(view, controller.dt, controller.control, controller.settings, pairs,
                                                None if deadline is None else min(deadline, started+quota))
        found, rejected = windows(view, controller.dt, controller.control, controller.settings, deadline)
        found = early + found
        rejected.update(early_counts)
        controller.round4_times["graph"].append(1000 * (perf_counter()-started))
        controller.counts["preview_searches"] += 1
        controller.counts["preview_feasible"] += bool(found)
        controller.counts["evaluated_candidates"] += len(found)
        pick = self.choose(controller, view, found, pairs, cutoff)
        ms = (perf_counter() - started) * 1000
        controller.controls.append(ms)
        cooldown = controller.settings["graph_retry_s"]
        if view.ego.v < 0.25 and not found:
            cooldown = controller.settings.get("graph_stopped_retry_s", cooldown)
        if controller.settings.get("restart_control"):
            cooldown = min(cooldown, 1.2)
        self.next_search = view.tick + max(controller.control_ticks,
                                round(cooldown / controller.control) * controller.control_ticks)
        controller.record(view, None, "round4_search", ms, executed=False, graph_counts=rejected,
                          graph_candidates=len(found), graph_shortlist=[w.info.candidate_id for w in found],
                          next_search_tick=self.next_search,
                          graph_inner_effective_ms=min(max_ms, inner*1000) if max_ms else None,
                          score_budget_ms=max_ms or None)
        if not pick:
            if direct:
                trigger = ("graph_search_cutoff" if rejected["budget_exhausted"] else
                           "active_plan_lost" if had_active else "no_approved_graph")
                backup = self.direct_backup(controller, view, cycle_started, trigger)
                return backup if backup is not None else self.wait(controller, view)
            if self.config.mode == "legacy" and (not self.deterministic_recovery
                                                 or controller.settings.get("round5_direct_backup")):
                # W1/W2 keep the third-round continuation scoring for immediately executable
                # legacy candidates. Check the same observable state and reserve before advancing.
                from .game import decide
                from .sim import random_stream

                if cutoff is None or perf_counter() < cutoff:
                    rng = random_stream(controller.episode, controller.seed, view.ego.id, view.tick, "candidate")
                    option, audit = decide(view, controller.beliefs, controller.models, controller.dt,
                        controller.settings["samples_per_response"], rng, "two_stage", False,
                        response_after_observation=controller.settings["branch_reforecast"])
                    if option.mode == "merge":
                        from .planner import plan_jerk

                        if self.deterministic_recovery:
                            from .spacetime import Candidate

                            horizon = round((option.duration+controller.control)/controller.control)*controller.control
                            t = time_axis(controller.dt,horizon)
                            s,v,a,_ = projected_ego(view.ego,option.accel,controller.dt,len(t))
                            info = Candidate(f"{view.tick}:direct_backup", *option.gap.key, (0,0), (0,0),
                                  view.ego.s,view.ego.v,option.duration,(),(),option.accel,"K",
                                  (option.front_margin,option.rear_margin,view.road.ramp_end-LENGTH/2-s[-1]),
                                  view.tick*controller.dt)
                            self.active = Active(Window(info,(),tuple(s),tuple(v),tuple(a),0), view.tick)
                            output = self.command(controller, view, {option.gap.key:option.gap})
                            return output if output is not None else self.wait(controller,view)
                        j = plan_jerk(view.ego, option.accel, option.gap.front, option.gap.rear,
                                      view.road, controller.control, controller.dt, option.duration)
                        if j is not None:
                            controller.merge, controller.merge_started = option, view.tick
                            controller.jerk = j
                            controller.last_signal = "merge"
                            controller.record(view, option, "merge", ms, fallback_from_graph=True)
                            return j
            return self.wait(controller, view)
        _, w, pair, evidence, policy, delay, delta, coverage, invalid = pick
        option = Option(pair, "observe" if evidence else "approach", w.info.target_accel,
                        evidence=evidence, delta_count=delta, delta_delay=delay, coverage=coverage)
        controller.option = option
        serialized = {label: dict({k:v for k,v in row.items() if k != "candidate"},
                      candidate=row["candidate"].info.candidate_id if row["candidate"] else None,
                      probability=p, **stats) for label, (row,p,stats) in (policy or {}).items()}
        self.record_plan(controller, view, w, pair, "round4_plan", policy=serialized,
                         response_model=self.config.predictor, svo_mode=self.config.svo,
                         control_mode=self.config.mode, wait_mode=self.config.wait, invalid_mass=invalid,
                         coverage=coverage, main_delta_count=delta, main_delta_delay=delay,
                         prefix_controls=w.jerk[:round(1/controller.control)])
        self.active = Active(w, view.tick, policy, evidence is not None)
        if evidence:
            controller.observed(view, option)
        jerk = self.command(controller, view, pairs)
        if direct and self.active is None and controller.merge is None:
            alternative = self.direct_backup(controller, view, cycle_started, "new_graph_plan_rejected")
            if alternative is not None:
                return alternative
        return jerk if jerk is not None else self.wait(controller, view)
