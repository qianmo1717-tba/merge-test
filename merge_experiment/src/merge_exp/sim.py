"""Microscopic traffic simulation with separate observable and truth state."""

from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from hashlib import blake2b
from math import inf
from time import perf_counter

import numpy as np

from .belief import Beliefs, statistics, yield_probability
from .driver import (
    LENGTH, RAMP_D, WIDTH, Driver, ObservableState, Road, Vehicle, advance, clip, idm, pulse,
    safety_distance,
)
from .game import BRANCHES, Evidence, Gap, Option, braking_safe, decide, gaps, matching_accel, nominal_direct
from .planner import bounded_jerk, integrate, lane_position, plan_jerk
from .response import basis, nominal, sample_context
from .round3 import follower_entry_speed, policy as round3_policy, step_ramp_follower
from .safety import EMERGENCY_A, EMERGENCY_J, check_first_step, emergency_jerk, stop_end
from .upstream import approach_jerk, retained_reserve_accel, search


def random_stream(*keys):
    raw = "\x1f".join(str(k) for k in keys).encode("utf-8")
    digest = blake2b(raw, digest_size=16).digest()
    return np.random.default_rng(int.from_bytes(digest, "little"))


@dataclass(frozen=True)
class Arrival:
    id: str
    source: str
    time: float
    speed: float
    driver: Driver
    angle: float


@dataclass
class EnvironmentTruth:
    arrivals: tuple[Arrival, ...]
    drivers: dict
    responses: dict
    forced_brake: dict


def arrivals(scenario, seed, finish):
    result = []
    for source, rate_key in (("M", "main_rate"), ("R", "ramp_rate")):
        rate = scenario[rate_key]
        if rate <= 0:
            continue
        rng = random_stream("arrivals", scenario["name"], seed, source)
        t = 0.0
        index = 0
        offset = 0.95 if source == "M" else 1.2
        while True:
            t += offset + rng.exponential(max(0.05, 3600 / rate - offset))
            if t >= finish:
                break
            ident = f"{source}{index:04}"
            r = random_stream("driver", scenario["name"], seed, ident)
            a, b = (2, 5) if scenario.get("svo") == "low" else (4, 2)
            driver = Driver(r.uniform(25, 29), r.uniform(1.25, 1.75), r.uniform(1.75, 2.3),
                            r.uniform(1.15, 1.5), r.uniform(1.8, 2.3))
            result.append(Arrival(ident, source, t, 22.5 if source == "M" else 19.0,
                                  driver, float(r.beta(a, b) * 45)))
            index += 1
    return tuple(sorted(result, key=lambda a: (a.time, a.id)))


@dataclass
class Observation:
    evidence: Evidence
    option: Option
    start: int
    start_speed: float
    end: int


class Controller:
    def __init__(self, settings, models, strategy, seed, episode, scripted_probe=False):
        self.settings = settings
        self.dt = settings["dt_sim"]
        self.control = settings["dt_control"]
        self.control_ticks = round(self.control / self.dt)
        self.models, self.strategy = models, strategy
        self.beliefs = Beliefs(settings["angle_step"])
        self.seed, self.episode = seed, episode
        self.scripted_probe = scripted_probe
        self.observation = None
        self.vehicle_id = None
        self.merge_started = None
        self.merge = None
        self.jerk = 0.0
        self.next_decision = 0
        self.last_gap = None
        self.last_signal = ""
        self.events = []
        self.controls = []
        self.mpc_timings = []
        self.counts = defaultdict(int)
        self.option = None
        self.wait_target = 0.0
        self.initial_class = {}
        self.first_plan = None
        self.round4_times = defaultdict(list)
        self.round4_runtime = None
        if settings.get("round4_arm"):
            from .round4_control import Runtime

            self.round4_runtime = Runtime(settings["round4_arm"], settings.get("round5_recovery", False))

    def record(self, view, option, reason, elapsed=0.0, executed=True, **fields):
        gap = option.gap if option else Gap(None, None, None)
        rear = gap.rear.id if gap.rear else ""
        front = gap.front.id if gap.front else ""
        stats = statistics(self.beliefs.angles, self.beliefs.get(rear)) if rear else {}
        window = self.observation.start if self.observation else None
        row = dict(
            episode_id=self.episode, tick=view.tick, ego_id=view.ego.id,
            ego_s=view.ego.s, ego_d=view.ego.d, ego_speed=view.ego.v, ego_accel=view.ego.a,
            rear_id=rear, front_id=front, rear_s=gap.rear.s if gap.rear else None,
            rear_speed=gap.rear.v if gap.rear else None,
            front_s=gap.front.s if gap.front else None,
            candidate_id="|".join((front, rear, option.mode)) if option else "",
            executed=executed, obs_window_id=window,
            p_y=float(self.beliefs.get(rear) @ option.evidence.p_y) if option and option.evidence else None,
            min_front_margin=option.front_margin if option else None,
            min_rear_margin=option.rear_margin if option else None,
            delta_main_count=option.delta_count if option else None,
            expected_main_delay=option.delta_delay if option else None,
            credible_mass=option.coverage if option else None,
            reason=reason, solve_ms=elapsed, **stats,
        )
        row.update(fields)
        self.events.append(row)

    def reset_for(self, ego):
        if self.vehicle_id == ego.id:
            return
        self.vehicle_id = ego.id
        self.observation = None
        self.merge_started = None
        self.merge = None
        self.jerk = 0.0
        self.next_decision = 0
        self.last_gap = None
        self.last_signal = ""
        self.option = None
        self.wait_target = 0.0

    def observed(self, view, option):
        if not option.evidence:
            return
        rear = option.gap.rear
        self.observation = Observation(
            option.evidence, option, view.tick, rear.v, view.tick + round(1 / self.dt),
        )
        self.record(view, option, "observation_start")

    def probe(self, view):
        if not self.scripted_probe:
            return None
        self.scripted_probe = False
        gap = next((g for g in gaps(view) if g.rear and g.rear.id == "B"), None)
        if gap is None:
            return None
        from .response import Context

        context = Context(view.ego, gap.rear, gap.front, gap.follower, 1.1, view.road)
        response = nominal(context, self.dt)
        conditionals = tuple(model.condition(context.features()) for model in self.models.gmm)
        py = yield_probability(response.delta, response.gain, self.beliefs.angles,
                               self.models.beta, response.feasible)
        evidence = Evidence(context, response, conditionals, py, basis(self.dt)[:round(1 / self.dt)],
                            self.dt, self.models.sigma)
        return Option(gap, "observe", context.signal, evidence=evidence)

    def finish_observation(self, view):
        obs = self.observation
        if obs is None or view.tick < obs.end:
            return None
        actual = next((c for c in view.main if c.id == obs.evidence.ctx.rear.id), None)
        self.observation = None
        if actual is None or view.tick != obs.end:
            self.record(view, obs.option, "observation_aborted", obs_window_id=obs.start)
            return None
        error = random_stream(self.episode, self.seed, actual.id, obs.start, "sensor").normal(0, 0.04)
        z = actual.v - obs.start_speed + error
        logs = obs.evidence.log_likelihood(z)
        updated = self.beliefs.update(actual.id, obs.start, obs.end, obs.evidence.p_y, logs)
        branch = BRANCHES[int(obs.evidence.bins(z))]
        self.counts["posterior_updates"] += int(updated)
        self.record(view, obs.option, "posterior_update", obs_window_id=obs.start, observed_z=z,
                    evidence_bin=branch, log_likelihood_k=float(logs[0]), log_likelihood_y=float(logs[1]))
        policy = obs.option.policy or {}
        return policy.get("mixed" if self.strategy == "single_stage" else branch)

    def track_gap(self, option):
        if option.mode == "wait":
            return
        if self.last_gap is not None and self.last_gap != option.gap.key:
            self.counts["switches"] += 1
        self.last_gap = option.gap.key

    def calculate(self, view):
        if self.round4_runtime:
            return self.round4_runtime.tick(self, view)
        return self.legacy_calculate(view)

    def legacy_calculate(self, view):
        e, tick = view.ego, view.tick
        self.reset_for(e)
        if tick % self.control_ticks:
            return self.jerk
        start = perf_counter()
        continuation = self.finish_observation(view)
        if self.merge is not None:
            elapsed = (tick - self.merge_started) * self.dt
            key = self.merge.gap.key
            nearby = {v.id: v for v in view.main}
            lead, rear = (nearby.get(key[0]), nearby.get(key[1]))
            if abs(e.d) <= WIDTH:
                lead = min((v for v in view.main if v.s > e.s), key=lambda v: v.s, default=None)
                rear = max((v for v in view.main if v.s <= e.s), key=lambda v: v.s, default=None)
            start_mpc = perf_counter()
            j = plan_jerk(e, self.merge.accel, lead, rear, view.road, self.control,
                          self.dt, self.merge.duration, elapsed)
            self.mpc_timings.append((perf_counter() - start_mpc) * 1000)
            if j is None:
                self.counts["mpc_infeasible"] += 1
                self.counts["unchecked_first_steps"] += int(not self.settings.get("safety_guard"))
                j = bounded_jerk(e.a, -3 if lead and lead.s - e.s < 35 else 0, self.control)
                self.record(view, self.merge, "mpc_infeasible_in_merge",
                            (perf_counter() - start) * 1000)
            self.jerk = j
        elif self.observation:
            opt = self.observation.option
            remaining = view.road.ramp_end - LENGTH / 2 - e.s
            if remaining < e.v * 0.5 + 0.25:
                obs = self.observation
                self.observation = None
                self.counts["observation_aborted"] += 1
                self.record(view, opt, "observation_aborted_tail", obs_window_id=obs.start)
                self.jerk = bounded_jerk(e.a, -3, self.control)
            else:
                self.jerk = bounded_jerk(e.a, opt.accel, self.control)
        elif tick >= self.next_decision or continuation is not None:
            samples = self.settings["samples_per_response"]
            rng = random_stream(self.episode, self.seed, e.id, tick, "candidate")
            option = self.probe(view)
            if self.first_plan is not None:
                initial = self.first_plan
                self.first_plan = None
                by_id = {car.id: car for car in view.main}
                gap = Gap(*(by_id.get(ident) for ident in initial["gap"]))
                option = Option(gap, initial["mode"], initial["accel"], initial["duration"])
                if option.mode == "observe" and gap.rear:
                    from .response import Context

                    context = Context(e, gap.rear, gap.front, gap.follower, option.accel, view.road)
                    response = nominal(context, self.dt)
                    if any(response.feasible):
                        cond = tuple(model.condition(context.features()) for model in self.models.gmm)
                        py = yield_probability(response.delta, response.gain, self.beliefs.angles,
                                               self.models.beta, response.feasible)
                        option.evidence = Evidence(context, response, cond, py,
                                                   basis(self.dt)[:round(1 / self.dt)],
                                                   self.dt, self.models.sigma)
                    else:
                        option.mode = "wait"
            if option is not None:
                audit = []
            else:
                preferred = tuple(continuation["gap"]) if continuation and continuation["key"] != "wait" else None
                completed_window = bool(self.events and self.events[-1]["reason"] == "posterior_update")
                use_upstream = self.settings.get("upstream_gap_search", False)
                if continuation and continuation["key"] == "wait" and braking_safe(view, self.dt):
                    option, audit = Option(gaps(view)[0], "wait", -3), []
                else:
                    preview, prospective, immediate, counts = None, None, [], {}
                    extra = defaultdict(list)
                    if use_upstream:
                        preview, prospective, immediate, counts = search(
                            view, self.dt, self.settings["upstream_preview_s"],
                            self.settings["upstream_spacing_s"], self.settings["upstream_reserve_m"],
                            self.settings["upstream_hold_s"],
                        )
                        for candidate in immediate:
                            if candidate.acceleration not in extra[candidate.gap.key]:
                                extra[candidate.gap.key].append(candidate.acceleration)
                        self.counts["preview_searches"] += 1
                        self.counts["preview_feasible"] += int(preview is not None)
                        for k, n in counts.items():
                            self.counts["preview_" + k + "_candidates"] += n
                        if preview and preferred is None:
                            preferred = preview.gap.key
                    option, audit = decide(
                        view, self.beliefs, self.models, self.dt, samples, rng, self.strategy,
                        not completed_window, preferred, self.settings.get("branch_reforecast", False),
                        self.settings.get("branch_posterior_mode", "branch"), prospective, extra,
                    )
                    if use_upstream:
                        if option.mode == "wait" and braking_safe(view, self.dt):
                            if preview is None:
                                target = retained_reserve_accel(view, self.settings["upstream_reserve_m"])
                                option = Option(option.gap, "approach", target)
                            else:
                                option = Option(preview.gap, "approach", preview.acceleration)
                        self.record(
                            view, option, "upstream_preview", executed=False, selected_mode=option.mode,
                            preview_candidates=[g.key for g in prospective], preview_rejections=counts,
                            preview_gap=preview.gap.key if preview else None,
                            preview_start_s=preview.start if preview else None,
                            preview_duration_s=preview.duration if preview else None,
                            preview_speed_ref=preview.speed_ref if preview else None,
                            preview_completion_position=preview.target_s if preview else None,
                            preview_margin=preview.margin if preview else None,
                            preview_speed_difference=preview.speed_delta if preview else None,
                            remaining_acceleration_m=view.road.ramp_end - LENGTH / 2 - e.s,
                        )
            self.counts["evaluated_candidates"] += len(audit)
            if self.strategy != "deterministic":
                self.counts["crossing_proxy_evaluations"] += len(audit)
            decision_ms = (perf_counter() - start) * 1000
            self.controls.append(decision_ms)
            if decision_ms > self.control * 1000 and not self.settings.get("round4_profile"):
                self.counts["timeouts"] += 1
                if self.settings.get("enforce_deadline", False):
                    option = Option(option.gap, "wait", -3, risk_fallback=True)
            if option.mode == "approach":
                self.track_gap(option)
                self.wait_target = option.accel
                start_mpc = perf_counter()
                chosen = approach_jerk(view, option.accel, self.control, self.dt,
                                       self.settings["upstream_hold_s"])
                self.mpc_timings.append((perf_counter() - start_mpc) * 1000)
                self.counts["upstream_mpc_infeasible"] += int(chosen is None)
                self.jerk = bounded_jerk(e.a, option.accel, self.control) if chosen is None else chosen
                self.next_decision = tick + max(self.control_ticks, round(self.settings["wait_recheck_s"] / self.dt))
            elif option.mode == "observe":
                self.track_gap(option)
                self.observed(view, option)
                self.jerk = bounded_jerk(e.a, option.accel, self.control)
            elif option.mode == "merge":
                self.counts["merge_attempts"] += 1
                start_mpc = perf_counter()
                js = plan_jerk(e, option.accel, option.gap.front, option.gap.rear,
                               view.road, self.control, self.dt, option.duration)
                self.mpc_timings.append((perf_counter() - start_mpc) * 1000)
                if js is not None:
                    self.track_gap(option)
                    self.merge = option
                    self.merge_started = tick
                    self.jerk = js
                else:
                    self.counts["rejected_merges"] += 1
                    self.record(view, option, "merge_rejected", decision_ms, executed=False)
                    option = Option(option.gap, "wait", -2.7, risk_fallback=True)
            if option.mode == "wait":
                distance = view.road.ramp_end - LENGTH / 2 - e.s
                target = min(matching_accel(e, option.gap), 0.8, (max(0, (distance - 4) * 0.35) - e.v) * 0.7)
                if distance < e.v ** 2 / 5.5 + max(2, e.v * (0.65 + max(e.a, 0) / 3)):
                    target = -3
                    self.counts["safety_disposals"] += 1
                self.jerk = bounded_jerk(e.a, target, self.control)
                self.wait_target = target
                if option.risk_fallback and not braking_safe(view, self.dt):
                    self.jerk = clip((-6.0 - e.a) / self.control, -10, 2.5)
                    self.next_decision = tick + self.control_ticks
                    self.counts["emergency_steps"] += 1
                else:
                    self.next_decision = tick + max(self.control_ticks, round(
                        self.settings["wait_recheck_s"] / self.dt))
                if option.risk_fallback:
                    self.counts["no_safe_action"] += 1
                    self.record(view, option, "no_safe_action", decision_ms)
            self.record(view, option, option.mode, decision_ms,
                        continuation=continuation["key"] if continuation else None,
                        continuation_gap=continuation["gap"] if continuation else None,
                        continuation_match=((option.mode == "wait" and continuation["key"] == "wait")
                                            or (option.mode == "merge" and
                                                tuple(continuation["gap"]) == option.gap.key))
                                           if continuation else None,
                        policy=option.policy)
            if self.settings.get("audit_candidates"):
                for candidate in audit:
                    if candidate is not option:
                        self.record(view, candidate, "candidate", executed=False)
            self.option = option
            self.last_signal = option.mode
        elif self.option and self.option.mode in ("wait", "approach"):
            self.jerk = bounded_jerk(e.a, self.wait_target, self.control)
        return self.jerk

    def check_step(self, view, jerk, merge=None, elapsed=0, emergency=False,
                   hold_accel=None, wait=0, *, continuation=(), stop_mode="emergency"):
        if self.settings.get("parking_model", "legacy") == "legacy":
            return check_first_step(view, jerk, self.dt, self.control, merge, elapsed,
                                    emergency, hold_accel, wait)
        return check_first_step(view, jerk, self.dt, self.control, merge, elapsed,
                                emergency, hold_accel, wait, sampled=True,
                                continuation=continuation, stop_mode=stop_mode)

    def trace_stop_check(self, view, jerk, result, role, wait_cycles=0):
        if self.settings.get("trace_stop_checks"):
            self.latest_round5_check = result
            self.record(view, None, "round5_stop_check", executed=False,
                        check_role=role, certified=result.safe, check_reason=result.reason,
                        stop_kind=result.stop_mode, stop_status=result.stop_status,
                        stop_position_m=result.stop_position, stop_physical_steps=result.stop_steps,
                        stopping_margin_m=result.tail, follower_margin_m=result.rear,
                        proposed_jerk=jerk, held_cycles=wait_cycles)
        return result

    def trace_applied_step(self, view, actual, *, delayed=False):
        if self.settings.get("trace_stop_checks"):
            checked = self.latest_round5_check
            self.record(view, None, "round5_applied_step", actual_jerk=actual,
                        certified=checked.safe, check_reason=checked.reason, stop_kind=checked.stop_mode,
                        stop_status=checked.stop_status, stop_position_m=checked.stop_position,
                        stopping_margin_m=checked.tail, deadline_fallback=delayed)

    def guard(self, view, proposed):
        """Validate the command actually sent to the physical integrator."""
        if view.tick % self.control_ticks:
            return self.jerk
        e = view.ego
        road = view.road
        tail = road.ramp_end - LENGTH / 2
        stop = stop_end(e.s, e.v, e.a, EMERGENCY_A, EMERGENCY_J)
        if e.id not in self.initial_class:
            initial_merge = [] if stop <= tail else nominal_direct(view, self.dt, gaps(view))
            if stop <= tail or initial_merge:
                category = "initially_feasible"
            else:
                category = "initially_infeasible" if e.v ** 2 / 12 > tail - e.s else "unresolved"
            self.initial_class[e.id] = category
            self.counts[category] += 1
            self.record(view, self.option, "initial_feasibility", executed=False,
                        feasibility=category, emergency_stop_position=stop, remaining_front_edge=tail - e.s)
        duration = self.merge.duration if self.merge else None
        elapsed = ((view.tick - self.merge_started) * self.dt if self.merge else 0)
        observation = self.observation
        hold = observation.option.accel if observation else self.wait_target
        waiting = max(0, (observation.end - view.tick) * self.dt - self.control) if observation else 0

        def validate(j, emergency=False, wait=0, role="proposed"):
            continuation = ()
            active = self.round4_runtime.active if self.round4_runtime else None
            if (wait and self.settings.get("parking_model", "legacy") != "legacy"
                    and active is not None and active.waiting_observation):
                step = (view.tick - active.started) // self.control_ticks
                cycles = round(wait / self.control)
                continuation = active.window.jerk[step + 1:step + 1 + cycles]
                if continuation:
                    wait = 0
            result = self.check_step(view, j, duration, elapsed, emergency, hold, wait,
                                     continuation=continuation)
            return self.trace_stop_check(view, j, result, role,
                                         len(continuation) or round(wait / self.control))

        self.counts["guard_checks"] += 1
        result = validate(proposed, abs(proposed) > 2.5 + 1e-7, waiting)
        if result.safe:
            self.counts["guard_validated"] += 1
            return proposed
        self.counts["guard_rejected"] += 1
        if observation:
            self.observation = None
            self.counts["observation_aborted"] += 1
            self.record(view, observation.option, "observation_aborted_guard", obs_window_id=observation.start,
                        guard_reason=result.reason)
        if self.merge is not None and self.merge_started == view.tick:
            self.merge = None
            self.merge_started = None
            duration, elapsed = None, 0
        elif self.merge is not None:
            # Preserve the active Frenet polynomial and attempt a verified longitudinal continuation.
            for target in (self.merge.accel, 0.0, -1.5, -3.0):
                j = bounded_jerk(e.a, target, self.control)
                if validate(j, role="merge_continuation").safe:
                    self.jerk = j
                    self.counts["guard_safe_fallback"] += 1
                    self.record(view, self.merge, "verified_merge_continuation", guard_reason=result.reason)
                    return j
        if self.merge is None:
            for target in (-3.0, 0.0):
                j = bounded_jerk(e.a, target, self.control)
                if validate(j, role="braking_fallback").safe:
                    self.wait_target = target
                    self.next_decision = view.tick + self.control_ticks
                    self.jerk = j
                    self.counts["guard_safe_fallback"] += 1
                    self.record(view, self.option, "verified_brake_fallback", guard_reason=result.reason)
                    return j
            for alternative in nominal_direct(view, self.dt, gaps(view)):
                j = plan_jerk(e, alternative.accel, alternative.gap.front, alternative.gap.rear,
                              road, self.control, self.dt, alternative.duration)
                if j is not None and self.trace_stop_check(
                        view, j, self.check_step(view, j, alternative.duration), "merge_fallback").safe:
                    self.merge, self.merge_started = alternative, view.tick
                    self.jerk = j
                    self.counts["guard_safe_fallback"] += 1
                    self.record(view, alternative, "verified_merge_fallback", guard_reason=result.reason)
                    return j
        j = emergency_jerk(e, self.control)
        emergency = validate(j, True, role="emergency")
        self.jerk = j
        self.next_decision = view.tick + self.control_ticks
        self.counts["guard_safe_fallback" if emergency.safe else "guard_minimum_risk"] += 1
        if not emergency.safe:
            reason = self.initial_class[e.id]
            reason = "lost_feasibility" if reason == "initially_feasible" else reason
            self.counts["guard_no_safe_action"] += 1
        else:
            reason = "verified_emergency_braking"
        self.record(view, self.merge or self.option,
                    "guard_emergency" if emergency.safe else "guard_no_safe_action",
                    guard_reason=result.reason, emergency_reason=emergency.reason, feasibility=reason,
                    minimum_front_margin=result.front, minimum_rear_margin=result.rear, tail_margin=result.tail)
        return j


    def timed_step(self, view):
        if view.tick % self.control_ticks:
            if ((self.settings.get("round5_recovery") or self.settings.get("round5_causal_handoff"))
                    and self.vehicle_id != view.ego.id):
                # A1 can admit a new head between controller ticks. Clear the completed
                # vehicle's lateral phase before the simulator integrates this vehicle.
                self.reset_for(view.ego)
                checked = check_first_step(view, 0.0, self.dt, self.dt, sampled=True,
                                           stop_control=self.control)
                if not checked.safe:
                    self.jerk = emergency_jerk(view.ego, self.dt)
                    checked = check_first_step(view, self.jerk, self.dt, self.dt,
                                               emergency=True, sampled=True, stop_control=self.control)
                    self.counts["guard_minimum_risk"] += int(not checked.safe)
                self.record(view, None, "round5_admission_handoff", executed=True,
                            certified=checked.safe, applied_jerk=self.jerk)
            return self.jerk
        start = perf_counter()
        existing = self.vehicle_id == view.ego.id
        previous = (self.merge, self.merge_started, self.jerk) if existing else (None, None, 0.0)
        event_boundary = len(self.events)
        command = self.calculate(view)
        budget = self.settings.get("deadline_ms", self.control * 1000)
        if self.settings["enforce_deadline"] and (perf_counter() - start) * 1000 > budget:
            return self.deadline_fallback(view, previous, start, event_boundary)
        verify = perf_counter()
        actual = self.guard(view, command)
        self.round4_times["validation"].append((perf_counter() - verify) * 1000)
        if self.round4_runtime and abs(actual - command) > 1e-7:
            self.round4_runtime.interrupt()
        elapsed = (perf_counter() - start) * 1000
        if elapsed > budget:
            if self.settings["enforce_deadline"]:
                return self.deadline_fallback(view, previous, start, event_boundary)
            self.counts["timeouts"] += 1
        self.round4_times["end_to_end"].append(elapsed)
        self.trace_applied_step(view, actual)
        return actual

    def deadline_fallback(self, view, previous, start, event_boundary):
        self.merge, self.merge_started, old_jerk = previous
        for event in self.events[event_boundary:]:
            if event["reason"] in ("observation_start", "round4_plan", "round4_shift", "merge", "approach", "observe"):
                event["executed"] = False
                event["deadline_rejected"] = True
        if self.observation is not None:
            if self.observation.start < view.tick:
                self.counts["observation_aborted"] += 1
                self.record(view, self.observation.option, "observation_aborted_deadline",
                            obs_window_id=self.observation.start, executed=False)
            self.observation = None
        if self.round4_runtime:
            self.round4_runtime.interrupt()
        self.last_signal = "merge" if self.merge else "wait"
        self.next_decision = view.tick + self.control_ticks
        self.wait_target = -3.0
        duration = self.merge.duration if self.merge else None
        phase = (view.tick - self.merge_started) * self.dt if self.merge else 0.0
        valid = self.check_step(view, old_jerk, duration, phase).safe
        candidate = old_jerk if valid else bounded_jerk(view.ego.a, -3.0, self.control)
        self.counts["timeouts"] += 1
        verify = perf_counter()
        actual = self.guard(view, candidate)
        self.round4_times["validation"].append((perf_counter() - verify) * 1000)
        elapsed = (perf_counter() - start) * 1000
        self.round4_times["end_to_end"].append(elapsed)
        self.record(view, self.merge, "round4_deadline", elapsed,
                    fallback="prior_step" if valid else "braking_or_guard", applied_jerk=actual)
        self.jerk = actual
        self.trace_applied_step(view, actual, delayed=True)
        return actual


def initial_event(kind, seed, road):
    if kind in ("natural_gap", "rear_y_blocked", "switch_gap", "gap_loss", "restart",
                "deadline", "outlet_blocked"):
        rng = random_stream("round4_event", kind, seed)
        offset = rng.uniform(-3.0, 3.0)
        speed = rng.uniform(21.5, 23.5)
        ego = Vehicle("E", "R", 353 + offset, speed - 2.0, 0.0, RAMP_D)
        main = [Vehicle("A", "M", 425 + offset, speed),
                Vehicle("B", "M", 301 + offset, speed),
                Vehicle("C", "M", 223 + offset, speed),
                Vehicle("D", "M", 147 + offset, speed)]
        if kind == "rear_y_blocked":
            main[2] = Vehicle("C", "M", 291 + offset, speed + 1.0)
        if kind == "switch_gap":
            main[0] = Vehicle("A", "M", 389 + offset, speed - 1.5)
            main[1] = Vehicle("B", "M", 335 + offset, speed)
            ego = Vehicle("E", "R", 336 + offset, speed - 4.5, -0.5, RAMP_D)
        if kind == "gap_loss":
            main[0] = Vehicle("A", "M", 400 + offset, speed - 2.5, -2.6)
            main[1] = Vehicle("B", "M", 319 + offset, speed + 1.5)
        if kind == "restart":
            ego = Vehicle("E", "R", 353 + offset, rng.uniform(0.0, 1.5), 0.0, RAMP_D)
            main[1] = Vehicle("B", "M", 180 + offset, speed)
            main[2] = Vehicle("C", "M", 105 + offset, speed)
            main[3] = Vehicle("D", "M", 30 + offset, speed)
        return main, ego
    if kind == "showcase":
        main = [Vehicle("A", "M", 454, 24), Vehicle("B", "M", 344, 24),
                Vehicle("C", "M", 280, 24), Vehicle("D", "M", 226, 25)]
        return main, Vehicle("E", "R", 388, 20, 0, RAMP_D)
    if kind == "capacity":
        return [], None
    if kind == "branch_sensitive":
        rng = random_stream("branch_holdout_geometry", seed)
        s, v = rng.uniform(399, 429), rng.uniform(19, 22)
        rear = Vehicle("B", "M", s - rng.uniform(25, 37), v + rng.uniform(0.3, 1.3))
        main = [Vehicle("A", "M", s + rng.uniform(35, 58), v + rng.uniform(0, 1)),
                rear, Vehicle("C", "M", rear.s - rng.uniform(40, 68), v)]
        return main, Vehicle("E", "R", s, v, 0, RAMP_D)
    ctx = sample_context(random_stream("e2", kind, seed), kind, road)
    return [c for c in (ctx.leader, ctx.rear, ctx.follower) if c], ctx.ego


def capture_snapshot(view, scenario, seed, now, controller, waiting, future, truth,
                     records, attributes, last_release, admitted_main):
    option = controller.option
    direct = nominal_direct(view, controller.dt, gaps(view))
    # Keep competing gap/cost choices with their ordering keys, plus a holding alternative.
    candidates = []
    seen = set()
    for choice in direct:
        if choice.gap.key in seen:
            continue
        seen.add(choice.gap.key)
        candidates.append(choice)
        if len(candidates) == 2:
            break
    if option is not None and option.mode == "observe" and option.gap.rear:
        candidates.append(option)
    elif direct and view.ego.s < 425 and direct[0].gap.rear:
        g = direct[0].gap
        candidates.append(Option(g, "observe", matching_accel(view.ego, g)))
    closest = gaps(view)
    hold = Option(closest[len(closest) // 2], "wait", -3.0)
    candidates.append(hold)
    mode = ("approach" if candidates[-2:-1] and candidates[-2].mode == "observe"
            else "critical_insert" if direct else "wait")

    def plan(o):
        return dict(mode=o.mode, accel=o.accel, duration=o.duration,
                    gap=[*o.gap.key, o.gap.follower.id if o.gap.follower else ""])

    existing = [*view.main, view.ego]
    return dict(scenario=scenario, seed=seed, tick=view.tick, time=now,
                main=[asdict(c) for c in view.main], ego=asdict(view.ego),
                driver={v.id: asdict(truth.drivers[v.id]) for v in existing},
                angles={v.id: attributes[v.id].angle for v in existing},
                responses={v.id: truth.responses[v.id] for v in existing if v.id in truth.responses},
                scheduled={v.id: records[v.id]["scheduled"] for v in existing},
                admitted={v.id: records[v.id]["admitted"] for v in existing},
                queue=[asdict(a) for fifo in waiting.values() for a in fifo],
                future=[asdict(a) for a in future if a.time < now + 60],
                last_release=last_release if last_release > -inf else None,
                admitted_main=admitted_main, estimated_main_rate=view.main_rate_estimate,
                outlet_wait=view.outlet_wait, category=mode,
                base=plan(direct[0] if direct else hold), candidates=[plan(o) for o in candidates])


def simulate(settings, scenario, seed, strategy, models, event=None, snapshot=None, first_plan=None,
             snapshot_selector=None, *, arrival_table=None, checkpoint_at=None, resume_state=None,
             observe_step=None, checkpoint_selector=None, stop_at_tick=None):
    arm = strategy
    settings, strategy = round3_policy(settings, arm)
    if settings.get("round5_stop"):
        from .round5_stop import settings_for_arm

        settings = settings_for_arm(settings, arm)
    if settings.get("round8_recovery"):
        from .round8 import settings_for_arm as recovery_arm

        settings = recovery_arm(settings, arm)
    elif settings.get("round7_recovery"):
        from .round7 import settings_for_arm as recovery_arm

        settings = recovery_arm(settings, arm)
    elif settings.get("round6_recovery"):
        from .round6 import settings_for_arm as recovery_arm

        settings = recovery_arm(settings, arm)
    elif settings.get("round5_recovery"):
        from .round5_recovery import settings_for_arm as recovery_arm

        settings = recovery_arm(settings, arm)
    if settings.get("round4_profile"):
        from .round4_control import ARMS

        if arm in ARMS:
            settings = dict(settings, round4_arm=arm, round3_monitor=True)
        if event == "deadline":
            settings = dict(settings, deadline_ms=0.05)
    dt = settings["dt_sim"]
    road = Road(**settings.get("road", {}))
    warmup = 0.0 if event else settings["warmup"]
    count_time = settings["event_duration"] if event else settings["count_time"]
    finish = warmup + count_time
    end = finish + (0 if event else settings["followup"])
    episode = f"{scenario['name']}-{seed}"
    controller_settings = {k:v for k,v in settings.items() if k != "round7_continued_arrivals"} if settings.get("round7_recovery") else settings
    controller = Controller(controller_settings, models, strategy, seed, episode, event == "showcase")
    capacity = scenario.get("supply")
    origin = snapshot["time"] if snapshot else 0.0
    if snapshot:
        schedule = tuple(sorted((
            Arrival(a["id"], a["source"], a["time"] - origin, a["speed"],
                    Driver(**a["driver"]), a["angle"]) for a in snapshot["queue"] + snapshot["future"]
        ), key=lambda a: (a.time, a.id)))
        controller.first_plan = first_plan
    elif arrival_table is not None:
        schedule = tuple(arrival_table)
    else:
        schedule = arrivals(scenario, seed, finish)
    truth = EnvironmentTruth(schedule, {a.id: a.driver for a in schedule}, {}, {})
    initial, ego = initial_event(event, seed, road) if event else ([], None)
    if snapshot:
        initial = [Vehicle(**car) for car in snapshot["main"]]
        ego = Vehicle(**snapshot["ego"])
    cars = {v.id: v for v in initial}
    for v in initial:
        rng = random_stream("event-driver", event, seed, v.id)
        truth.drivers[v.id] = Driver(rng.uniform(25, 29), headway=rng.uniform(1.2, 1.5))
        if v.a < -1 and event in ("front_brake", "gap_loss"):
            truth.forced_brake[v.id] = (1.0, v.a)
    attributes = {a.id: a for a in schedule}
    for v in [*initial, *([ego] if ego else [])]:
        rng = random_stream("event-angle", event, seed, v.id)
        attributes[v.id] = Arrival(v.id, v.source, 0, v.v, truth.drivers.get(v.id, Driver()),
                                   43 if event == "showcase" else float(rng.uniform(0, 45)))
        truth.drivers[v.id] = attributes[v.id].driver
    if snapshot:
        for v in [*initial, ego]:
            driver = Driver(**snapshot["driver"][v.id])
            truth.drivers[v.id] = driver
            attributes[v.id] = Arrival(v.id, v.source, snapshot["scheduled"][v.id] - origin,
                                       v.v, driver, snapshot["angles"][v.id])
        truth.responses.update({key: (value[0] - origin, *value[1:])
                                for key, value in snapshot["responses"].items()})
    records = {a.id: dict(vehicle_id=a.id, source=a.source, scheduled=a.time, admitted=None,
                          merge_start=None, merged=None, crossing=None, exited=None) for a in attributes.values()}
    for v in initial:
        records[v.id]["admitted"] = 0.0
    if ego:
        records[ego.id]["admitted"] = 0.0
    if snapshot:
        for v in [*initial, ego]:
            records[v.id]["admitted"] = snapshot["admitted"][v.id] - origin
            if v.s >= road.section:
                # These vehicles were already beyond the shared prediction window at t=0.
                records[v.id]["crossing"] = -1.0
    waiting = {source: deque() for source in ("M", "R")}
    crossing, samples, hazards = [], [], []
    index = 0
    last_release = -inf
    if snapshot and snapshot["last_release"] is not None:
        last_release = snapshot["last_release"] - origin
    max_q = dict(M=0, R=0)
    admitted_main = snapshot["admitted_main"] if snapshot else 0
    current_incidents = set()
    minimum_ttc = inf
    accel, jerk = [], []
    initial_ego_id = ego.id if ego else None
    snapshots = []
    last_snapshot = -float("inf")
    audit_ids = set(settings.get("trace_ids", ()))
    ramp_second = None
    admission_limit = settings.get("ramp_admission_limit", 1)
    round3 = settings.get("round3_monitor", False)
    head_window = stopped_window = upstream_stop_window = second_window = 0.0
    max_ramp_occupancy = 0
    stopped_run = defaultdict(float)
    checkpoint = None
    checkpoints = []
    start_tick = 0
    low_since = None
    if resume_state is not None:
        from copy import deepcopy

        state = deepcopy(resume_state, {id(models): models})
        start_tick, prefix = state["tick"], state["prefix"]
        index = len(prefix)
        # A checkpoint is before admissions on its tick. Reservations between the
        # last simulated physical tick and this tick are still pending.
        last_processed_time = (start_tick - 1) * dt + 1e-9
        if schedule[:index] != prefix or (index < len(schedule) and schedule[index].time <= last_processed_time):
            raise ValueError("arrival table changes the simulated checkpoint prefix")
        controller, ego, ramp_second, cars = (state[k] for k in ("controller", "ego", "ramp_second", "cars"))
        controller.models = models
        waiting, crossing, hazards, samples = (state[k] for k in ("waiting", "crossing", "hazards", "samples"))
        records.update(state["records"])
        truth.responses.update(state["responses"])
        truth.forced_brake.update(state["forced_brake"])
        current_incidents, last_release, max_q = (state[k] for k in ("incidents", "last_release", "max_q"))
        admitted_main, minimum_ttc, initial_ego_id = (state[k] for k in ("admitted_main", "minimum_ttc", "initial_ego_id"))
        accel, jerk, snapshots, last_snapshot = (state[k] for k in ("accel", "jerk", "snapshots", "last_snapshot"))
        head_window, stopped_window, upstream_stop_window, second_window, max_ramp_occupancy = state["occupancy"]
        stopped_run, low_since = state["stopped_run"], state["low_since"]

    def travel(old, new, now):
        row = records[old.id]
        if old.s < road.section <= new.s and row["crossing"] is None:
            when = now + dt * (road.section - old.s) / (new.s - old.s)
            row["crossing"] = when
            crossing.append(dict(vehicle_id=old.id, source=old.source, time=when,
                                 counted=warmup <= when < finish))

    stop_tick = round(end / dt) if stop_at_tick is None else min(stop_at_tick, round(end / dt))
    for tick in range(start_tick, stop_tick):
        now = tick * dt
        selection = checkpoint_selector(tick, ego, waiting, controller) if checkpoint_selector else None
        capture_at_tick = checkpoint_at is not None and tick == checkpoint_at
        if capture_at_tick or selection:
            from copy import deepcopy

            prefix = schedule[:index]
            captured_state = deepcopy(dict(tick=tick, prefix=prefix, controller=controller, ego=ego,
                ramp_second=ramp_second, cars=cars, waiting=waiting, crossing=crossing, hazards=hazards, samples=samples,
                records={a.id: records[a.id] for a in prefix}, responses=truth.responses, forced_brake=truth.forced_brake,
                incidents=current_incidents, last_release=last_release, max_q=max_q, admitted_main=admitted_main,
                minimum_ttc=minimum_ttc, initial_ego_id=initial_ego_id, accel=accel, jerk=jerk,
                snapshots=snapshots, last_snapshot=last_snapshot, stopped_run=stopped_run, low_since=low_since,
                occupancy=(head_window, stopped_window, upstream_stop_window, second_window, max_ramp_occupancy)),
                {id(models): models})
            if capture_at_tick:
                checkpoint = captured_state
            if selection:
                checkpoints.append((selection, captured_state))
        if (now >= finish and index == len(schedule) and not cars and ego is None and
                ramp_second is None and not any(waiting.values())):
            break
        while index < len(schedule) and schedule[index].time <= now + 1e-9:
            a = schedule[index]
            waiting[a.source].append(a)
            index += 1
        next_release = last_release + 3600 / capacity if capacity else -inf
        if waiting["M"]:
            entry_car = min(cars.values(), key=lambda c: c.s, default=None)
            first = waiting["M"][0]
            available = not entry_car or entry_car.s - LENGTH >= max(14, entry_car.v * 0.9)
            if available:
                waiting["M"].popleft()
                speed = min(first.speed, max(3, entry_car.v + 3)) if entry_car else first.speed
                cars[first.id] = Vehicle(first.id, "M", 0, speed)
                records[first.id]["admitted"] = now
                admitted_main += 1
        if ego is None and ramp_second is not None:
            ego, ramp_second = ramp_second, None
            records[ego.id]["head_since"] = now
        if waiting["R"] and ego is None:
            a = waiting["R"].popleft()
            ego = Vehicle(a.id, "R", road.ramp_start, a.speed, 0, RAMP_D)
            records[a.id]["admitted"] = now
            if round3:
                records[a.id]["head_since"] = now
        if admission_limit == 2 and ego and ramp_second is None and waiting["R"]:
            a = waiting["R"][0]
            available_speed = follower_entry_speed(ego, a.speed, road)
            if available_speed is not None:
                waiting["R"].popleft()
                ramp_second = Vehicle(a.id, "R", road.ramp_start, available_speed, 0, RAMP_D)
                records[a.id]["admitted"] = now
        if round3:
            max_ramp_occupancy = max(max_ramp_occupancy, int(ego is not None) + int(ramp_second is not None))
            if ego:
                row = records[ego.id]
                row.setdefault("head_since", now)
                stopped = ego.s >= 540 and ego.v <= 0.25
                stopped_run[ego.id] = stopped_run[ego.id] + dt if stopped else 0.0
                if stopped:
                    row.setdefault("first_terminal_stop", now)
                    row["terminal_stop_longest_s"] = max(row.get("terminal_stop_longest_s", 0),
                                                         stopped_run[ego.id])
                if warmup <= now < finish:
                    head_window += dt
                    second_window += dt if ramp_second else 0
                    row["head_window_s"] = row.get("head_window_s", 0) + dt
                    if stopped:
                        stopped_window += dt
                        row["terminal_stop_window_s"] = row.get("terminal_stop_window_s", 0) + dt
                    elif ego.v <= 0.25:
                        upstream_stop_window += dt
                        row["upstream_stop_window_s"] = row.get("upstream_stop_window_s", 0) + dt
        for source in waiting:
            max_q[source] = max(max_q[source], len(waiting[source]))
        if ego:
            main = tuple(cars.values())
            rate_estimate = scenario["main_rate"] if now + origin < 20 else min(
                2200, max(0, admitted_main * 3600 / (now + origin)),
            )
            view = ObservableState(tick, road, ego, main, capacity, rate_estimate,
                                   max(0, next_release - now), controller.last_signal, ramp_second,
                                   settings.get("delay_proxy_mode", "legacy"),
                                   settings.get("delay_guard_s", 0.0))
            evidence_before = controller.observation
            if settings.get("round4_profile"):
                control = controller.timed_step(view)
            else:
                control = controller.calculate(view)
                if settings.get("safety_guard"):
                    control = controller.guard(view, control)
            if (settings.get("collect_snapshots", 0) > len(snapshots) and now >= warmup
                    and now < finish and now - last_snapshot >= 7
                    and tick % controller.control_ticks == 0 and abs(ego.d - RAMP_D) < 1e-8
                    and evidence_before is None and 0.1 < ego.v < 30):
                snapshots.append(capture_snapshot(view, scenario, seed, now, controller, waiting,
                                                  schedule[index:], truth, records, attributes,
                                                  last_release, admitted_main))
                last_snapshot = now
            if snapshot_selector and tick % controller.control_ticks == 0 and abs(ego.d - RAMP_D) < 1e-8:
                label = snapshot_selector(view, now, records[ego.id], controller)
                if label:
                    data = capture_snapshot(view, scenario, seed, now, controller, waiting, schedule[index:],
                                            truth, records, attributes, last_release, admitted_main)
                    data["selection"] = label
                    snapshots.append(data)
            if controller.merge is not None and controller.merge_started == tick:
                records[ego.id]["merge_start"] = now
            obs = controller.observation
            if obs and obs is not evidence_before:
                b = obs.evidence.ctx.rear
                sb = attributes[b.id].angle
                rng = random_stream(scenario["name"], seed, b.id, "actual", tick + round(origin / dt))
                p_y = yield_probability(obs.evidence.reference.delta, obs.evidence.reference.gain,
                                        sb, 7, obs.evidence.reference.feasible).item()
                y = rng.random() < p_y or event == "showcase"
                y &= obs.evidence.reference.feasible[1]
                truth.responses[b.id] = (now, 0.13 if event == "showcase" else rng.uniform(0, 0.55),
                                         1.1 if event == "showcase" else rng.uniform(0.55, 1.05), y)
                controller.record(view, obs.option, "environment_response", executed=False,
                                  response_label="Y" if y else "K")
            if observe_step is not None or checkpoint_at is not None or checkpoint_selector is not None:
                if ego.v > 0.25 or (low_since is not None and low_since[0] != ego.id):
                    low_since = None
                if ego.v <= 0.25 and low_since is None:
                    low_since = ego.id, now
                if observe_step is not None:
                    observe_step(view, controller, low_since)
        else:
            control = 0.0
        participants = sorted(cars.values(), key=lambda c: (-c.s, c.id))
        if ego and abs(ego.d) <= WIDTH:
            participants.append(ego)
            participants.sort(key=lambda c: (-c.s, c.id))
        updated = {}
        events_now = set()
        lead = None
        for car in participants:
            if lead:
                gap = lead.s - car.s - LENGTH
                close = car.v - lead.v
                if close > 1e-6 and gap >= 0:
                    minimum_ttc = min(minimum_ttc, gap / close)
                if gap < -1e-6:
                    events_now.add(("collision", tuple(sorted((car.id, lead.id)))))
                if gap < safety_distance(car.v, lead.v, road) and ego and ego.id in (car.id, lead.id):
                    events_now.add(("gap_violation", tuple(sorted((car.id, lead.id)))))
            if ego and car.id == ego.id:
                lead = car
                continue
            gate = bool(not lead and capacity and now < next_release)
            lead_s = lead.s if lead else None
            lead_v = lead.v if lead else None
            gap = lead_s - car.s - LENGTH if lead_s is not None else None
            target = idm(car.v, lead_v, gap, truth.drivers[car.id])
            if gate:
                time_to_release = max(dt, next_release - now)
                required = 2 * (road.outlet - car.s - car.v * time_to_release) / time_to_release ** 2
                target = min(target, required)
            action = truth.responses.get(car.id)
            if action:
                started, delay, peak, y = action
                target -= pulse(now - started, delay, peak) if y else 0
            forced = truth.forced_brake.get(car.id)
            if forced and now < forced[0]:
                target = min(target, forced[1])
            ac = clip(target, -3.0, 2.5)
            ac = clip(ac, car.a - 2.5 * dt, car.a + 2.5 * dt)
            if gap is not None and car.v > lead_v:
                risk = (car.v ** 2 - lead_v ** 2) / (2 * max(0.2, gap - 0.45))
                if risk > 2.6 and gap < 18:
                    ac = min(ac, -min(7, risk))
            if ac < -3.01:
                events_now.add(("hard_brake", (car.id,)))
            ns, nv = advance(car.s, car.v, ac, dt)
            if gate and ns >= road.outlet:
                arrival = now + dt * (road.outlet - car.s) / max(1e-9, ns - car.s)
                if arrival < next_release - 1e-7:
                    ns, nv = road.outlet - 1e-5, 0.0
            new = Vehicle(car.id, car.source, ns, nv, ac if nv else 0.0)
            travel(car, new, now)
            if ns >= road.outlet and (not capacity or now + dt >= next_release):
                release_time = now + dt * (road.outlet - car.s) / max(1e-9, ns - car.s)
                records[car.id]["exited"] = release_time
                if capacity:
                    last_release = release_time
                    next_release = release_time + 3600 / capacity
            else:
                updated[car.id] = new
            lead = car
        cars = updated
        if ego:
            s, v, a = integrate(ego.s, ego.v, ego.a, control, dt)
            d = RAMP_D
            if controller.merge:
                elapsed = (tick + 1 - controller.merge_started) * dt
                d = float(lane_position(elapsed, controller.merge.duration))
            if d < -1e-6 and s + LENGTH / 2 > road.ramp_end + 1e-6:
                events_now.add(("out_of_bounds", (ego.id,)))
            if abs(d) <= WIDTH:
                for other in cars.values():
                    if abs(s - other.s) < LENGTH - 1e-6:
                        events_now.add(("collision", tuple(sorted((ego.id, other.id)))))
            new = Vehicle(ego.id, "R", s, v, a, d)
            if ramp_second is not None:
                old_second = ramp_second
                ramp_second, margin = step_ramp_follower(old_second, ego, new, truth.drivers[old_second.id], road, dt)
                if margin < -1e-7 and abs(d - RAMP_D) <= WIDTH:
                    events_now.add(("gap_violation", tuple(sorted((ego.id, ramp_second.id)))))
                if new.s - ramp_second.s < LENGTH - 1e-6 and abs(d - RAMP_D) <= WIDTH:
                    events_now.add(("collision", tuple(sorted((ego.id, ramp_second.id)))))
                if ramp_second.s + LENGTH / 2 > road.ramp_end + 1e-6:
                    events_now.add(("out_of_bounds", (ramp_second.id,)))
            if d >= -1e-8:
                travel(ego, new, now)
            accel.append(abs(a))
            jerk.append(abs(control))
            if d >= -1e-8:
                cars[ego.id] = new
                records[ego.id]["merged"] = now + dt
                controller.record(view, controller.merge, "merged")
                ego = None
            else:
                ego = new
        for kind, ids in sorted(events_now - current_incidents):
            involved = any(records.get(ident, {}).get("source") == "R" for ident in ids)
            hazards.append(dict(time=now, type=kind, vehicle_ids="|".join(ids), ramp_related=involved))
        current_incidents = events_now
        if event or audit_ids or (settings.get("trace_continuous") and tick % 10 == 0):
            if tick % max(1, round(0.2 / dt)) == 0:
                for v in (*cars.values(), *([ego] if ego else []), *([ramp_second] if ramp_second else [])):
                    if audit_ids and v.id not in audit_ids:
                        continue
                    samples.append(dict(tick=tick + 1, time=now + dt, vehicle_id=v.id, s=v.s, d=v.d,
                                        speed=v.v, acceleration=v.a, source=v.source))

    # Include scheduled arrivals in the final fractional simulation interval.
    for a in schedule[index:]:
        waiting[a.source].append(a)
    ramp = [row for row in records.values() if row["source"] == "R"]
    cohort = [row for row in records.values() if row["source"] == "M" and warmup <= row["scheduled"] < finish]
    admitted = sum(row["admitted"] is not None for row in ramp)
    merged = sum(row["merged"] is not None for row in ramp)
    main_count = sum(c["counted"] and c["source"] == "M" for c in crossing)
    ramp_count = sum(c["counted"] and c["source"] == "R" for c in crossing)
    admitted_total = sum(row["admitted"] is not None for row in records.values())
    in_network = len(cars) + int(ego is not None) + int(ramp_second is not None)
    exits = sum(row["exited"] is not None for row in records.values())
    assert len(records) == admitted_total + sum(map(len, waiting.values()))
    assert admitted_total == in_network + exits
    entry_wait = [row["admitted"] - row["scheduled"] for row in cohort if row["admitted"] is not None]
    safety_metrics = {}
    for kind in ("collision", "out_of_bounds", "gap_violation", "hard_brake"):
        safety_metrics[kind] = sum(h["type"] == kind for h in hazards)
        safety_metrics[f"ramp_{kind}"] = sum(h["type"] == kind and h["ramp_related"] for h in hazards)
    metric = dict(
        event=event, scenario=scenario["name"], seed=seed, strategy=arm,
        main_count=main_count, ramp_count=ramp_count, total_flow=3600 * (main_count + ramp_count) / count_time,
        main_cohort=len(cohort), main_censored=sum(row["crossing"] is None for row in cohort),
        main_entry_wait=float(np.mean(entry_wait)) if entry_wait else None,
        main_not_entered=len(waiting["M"]), ramp_not_entered=len(waiting["R"]),
        main_pending_at_end=sum(row["source"] == "M" and row["scheduled"] < finish and
                                (row["crossing"] is None or row["crossing"] >= finish)
                                for row in records.values()),
        ramp_pending_at_end=sum(row["source"] == "R" and row["scheduled"] < finish and
                                (row["crossing"] is None or row["crossing"] >= finish)
                                for row in records.values()),
        main_max_queue=max_q["M"], ramp_max_queue=max_q["R"],
        ramp_scheduled=len(ramp), ramp_admitted=admitted, ramp_merged=merged,
        merge_rate=merged / len(ramp) if ramp else None,
        admitted_merge_rate=merged / admitted if admitted else None,
        merge_wait=float(np.mean([row["merged"] - row["admitted"] for row in ramp
                                  if row["merged"] is not None])) if merged else None,
        ramp_wait_timeout=sum(row["merged"] is None for row in ramp),
        min_ttc=minimum_ttc if minimum_ttc < inf else None,
        accel_p95=float(np.quantile(accel, 0.95)) if accel else None,
        jerk_p95=float(np.quantile(jerk, 0.95)) if jerk else None,
        planning_p95_ms=float(np.quantile(controller.controls, 0.95)) if controller.controls else None,
        mpc_p95_ms=float(np.quantile(controller.mpc_timings, 0.95)) if controller.mpc_timings else None,
        decisions=len(controller.controls),
        timeout_fraction=controller.counts["timeouts"] / max(1, len(controller.controls)),
        false_accept_fraction=controller.counts["rejected_merges"] / max(1, controller.counts["merge_attempts"]),
        switch_rate=controller.counts["switches"] / max(1, admitted),
        count_conserved=True, initial_ego_id=initial_ego_id, **safety_metrics,
    )
    for key in ("timeouts", "mpc_infeasible", "unchecked_first_steps", "rejected_merges", "switches",
                "no_safe_action", "safety_disposals", "posterior_updates", "evaluated_candidates",
                "crossing_proxy_evaluations", "observation_aborted", "emergency_steps", "merge_attempts",
                "guard_checks", "guard_validated", "guard_rejected", "guard_safe_fallback",
                "guard_minimum_risk", "guard_no_safe_action", "initially_feasible",
                "initially_infeasible", "unresolved"):
        metric[key] = controller.counts[key]
    if round3:
        cohort_ramp = [row for row in ramp if warmup <= row["scheduled"] < finish]
        metric.update(ramp_admission_limit=admission_limit, head_window_s=head_window,
                      second_ramp_window_s=second_window, max_ramp_occupancy=max_ramp_occupancy,
                      terminal_stop_window_s=stopped_window,
                      upstream_stop_window_s=upstream_stop_window,
                      head_longest_window_s=max((r.get("head_window_s", 0) for r in ramp), default=0),
                      prolonged_terminal_episodes=sum(row.get("terminal_stop_longest_s", 0) >= 15 - 1e-7
                                                      for row in ramp),
                      ramp_window_appointments=len(cohort_ramp),
                      ramp_window_admitted=sum(r["admitted"] is not None and r["admitted"] < finish
                                               for r in cohort_ramp),
                      ramp_window_crossed=sum(r["crossing"] is not None and r["crossing"] < finish
                                              for r in cohort_ramp),
                      deadline_enforced=settings.get("enforce_deadline", False),
                      **{k: controller.counts[k] for k in ("preview_searches", "preview_feasible",
                          "preview_tail_candidates", "preview_front_candidates", "preview_rear_candidates",
                          "preview_feasible_candidates", "upstream_mpc_infeasible")})
    if settings.get("round4_profile"):
        stages = ("graph", "prediction", "control", "validation", "end_to_end")
        if settings.get("round6_recovery"):
            stages += ("fallback",)
        if settings.get("round7_recovery"):
            stages += ("mainline_screen",)
        for stage in stages:
            values = controller.round4_times[stage]
            metric[f"{stage}_samples"] = len(values)
            for q in (50, 95, 99):
                metric[f"{stage}_p{q}_ms"] = float(np.quantile(values, q/100)) if values else None
            if settings.get("round6_recovery"):
                metric[f"{stage}_max_ms"] = max(values, default=None)
        metric["control_deadline_ms"] = settings.get("deadline_ms", settings["dt_control"] * 1000)
        metric["timeout_fraction"] = controller.counts["timeouts"] / max(1, metric["end_to_end_samples"])
    output = dict(metrics=metric, vehicles=list(records.values()), crossings=crossing,
                  decisions=controller.events, hazards=hazards, trace=samples,
                  arrivals=[asdict(a) for a in schedule], snapshots=snapshots)
    if checkpoint_at is not None:
        if checkpoint is None:
            raise ValueError(f"simulation ended before checkpoint tick {checkpoint_at}")
        output["checkpoint"] = checkpoint
    if checkpoint_selector is not None:
        output["checkpoints"] = checkpoints
    return output
