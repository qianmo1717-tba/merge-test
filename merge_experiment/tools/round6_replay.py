"""Reconstruct registered candidates and isolate the first execution failure."""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

import numpy as np
from scipy.optimize import linprog

from merge_exp import round4_control as ctl
from merge_exp.cli import freeze, load_model, read_json, write_json
from merge_exp.corridor import adverse_corridor, position_bounds, shift_corridor
from merge_exp.driver import LENGTH
from merge_exp.game import gaps, nominal_direct
from merge_exp.metrics import save_figure, write_csv
from merge_exp.planner import ACC, JERK, LongitudinalMPC, margins, merge_window
from merge_exp.round4_control import Active
from merge_exp.round4_graph import windows
from merge_exp.round5_recovery import recovery_pairs, settings_for_arm
from merge_exp.sim import Controller, simulate
from round5_candidate_audit import direct_window, guarded_trial, reconstruct
from round5_review import csvrows
from round6_audit import POSITIVE, ROOT, RUNS, SWEEP_FAILURE


class ReplayCaptured(Exception):
    pass


@lru_cache(maxsize=4)
def model_at(run):
    return load_model(RUNS / run)


def candidate(view, row, cfg):
    dt, control = cfg["dt_sim"], cfg["dt_control"]
    origin = row["origin"]
    if origin == "p1_direct":
        option = nominal_direct(view, dt, gaps(view))[0]
        result = direct_window(view, option, cfg)
        if result is not None and result.info.candidate_id == row["candidate_id"]:
            return result
        raise ValueError(f"direct candidate differs for {row}")
    sub = settings_for_arm(cfg, "d00" if origin == "online_d00" else "d11")
    if origin == "offline_expanded":
        sub.update(graph_width=18, graph_horizon=12, graph_stride=0.4)
    sub["graph_candidates"] = 100000
    found, _ = windows(view, dt, control, sub)
    return next((w for w in found if w.info.candidate_id == row["candidate_id"]), None)


def offline_feasible(opt, ego, low, high):
    n, times = opt.n, opt.times
    free = np.concatenate((ego.s + ego.v * times + ego.a * times**2 / 2,
                           ego.v + ego.a * times, np.full(n, ego.a)))
    lower = np.concatenate((low, np.zeros(n), np.full(n, ACC[0]))) - free
    upper = np.concatenate((high, np.full(n, 31.), np.full(n, ACC[1]))) - free
    design = opt.design[:3 * n]
    matrix = np.vstack((design[np.isfinite(upper)], -design[np.isfinite(lower)]))
    bound = np.concatenate((upper[np.isfinite(upper)], -lower[np.isfinite(lower)]))
    result = linprog(np.zeros(n), A_ub=matrix, b_ub=bound, bounds=(-JERK, JERK), method="highs")
    return int(result.status), result.message


def open_value(value):
    return float(value) if np.isfinite(value) else None


def band_rows(key, shot, view, plan, pair, band, mode):
    ego, road = view.ego, view.road
    front_s, front_v = band.front if band.front is not None else ([None] * len(band.times),) * 2
    rear_s, rear_v = band.rear if band.rear is not None else ([None] * len(band.times),) * 2
    for i, t in enumerate(band.times):
        hi, lo = band.upper[i], band.lower[i]
        front, end = band.front_upper[i], band.road_upper[i]
        src = "open" if not np.isfinite(hi) else "road" if end <= front else "front"
        yield dict(**key, mode=mode, start_tick=view.tick, actual_time_s=shot["time"] + band.launch_at + t,
                   from_shift_s=t, candidate_reference_s=plan.info.t_lateral_window[0] + t,
                   sampled_horizon_s=band.times[-1], overlap=bool(band.overlap[i]),
                   ego_s=ego.s, ego_v=ego.v, ego_a=ego.a, ego_reference_s=band.position[i],
                   ego_reference_v=band.speed[i], length_m=LENGTH, reaction_s=road.reaction_time,
                   braking_mps2=road.brake, start_road_remaining_m=road.ramp_end - LENGTH / 2 - ego.s,
                   ramp_end_m=road.ramp_end, road_margin_m=open_value(end - band.position[i]),
                   front_id=pair.key[0], rear_id=pair.key[1], front_s=front_s[i], front_v=front_v[i],
                   rear_s=rear_s[i], rear_v=rear_v[i], lower_m=open_value(lo), upper_m=open_value(hi),
                   width_m=open_value(hi - lo), upper_source=src, lower_source="rear" if np.isfinite(lo) else "open",
                   front_upper_m=open_value(front), road_upper_m=open_value(end),
                   front_margin_m=open_value(front - band.position[i]), rear_margin_m=open_value(band.position[i] - lo))


def replay_candidate(job):
    cfg, shot, row = job
    view = reconstruct(shot, cfg)
    key = dict(snapshot_id=row["snapshot_id"], candidate_id=row["candidate_id"])
    window = candidate(view, row, cfg)
    if window is None:
        return [], dict(**key, status="candidate_reconstruction_failed", archive_status=row["qp_status"]), []
    original_calc, original_shift = Controller.calculate, ctl.recovery_shift
    original_sweep, original_solve = ctl.merge_safety, LongitudinalMPC.solve
    records, checks, sweep_rows = [], {}, []
    capture = False
    ident = view.ego.id
    run = model_at(cfg["baseline_run"])

    def solver(opt, ego, ps, pv, lower, upper):
        value = original_solve(opt, ego, ps, pv, lower, upper)
        if capture:
            info = opt.last_info
            state = info.status if info else "inconsistent_bounds"
            checks.update(status=state, iter=info.iter if info else None, primal_residual=info.prim_res if info else None,
                          dual_residual=info.dual_res if info else None, solver_run_s=info.run_time if info else None,
                          qp_solution=value is not None)
            if info and value is None:
                checks["offline_feasibility_status"], checks["offline_feasibility_message"] = offline_feasible(
                    opt, ego, lower, upper)
        return value

    def sweep(s, v, front, rear, times, begin, duration, road):
        result = original_sweep(s, v, front, rear, times, begin, duration, road)
        if capture:
            shared, _, on_ramp, _ = merge_window(float(times[0]), float(times[-1]), begin, duration)
            f, b = margins(s, v, front, rear, road)
            overlap = np.zeros(len(times), dtype=bool)
            overlap[shared] = True
            tail = road.ramp_end - LENGTH / 2 - s
            for i, t in enumerate(times):
                bad = ((overlap[i] and min(f[i], b[i]) < -1e-7) or (on_ramp[i] and tail[i] < -1e-7))
                sweep_rows.append(dict(**key, from_shift_s=t, actual_time_s=checks["shift_time_s"] + t,
                                       ego_position_m=s[i], ego_speed_mps=v[i], overlap=bool(overlap[i]),
                                       front_margin_m=open_value(f[i]) if overlap[i] else None,
                                       rear_margin_m=open_value(b[i]) if overlap[i] else None,
                                       road_margin_m=float(tail[i]) if on_ramp[i] else None, failed=bool(bad)))
            checks.update(sweep_passed=bool(result[0]), front_sweep_margin_m=open_value(result[1]),
                          rear_sweep_margin_m=open_value(result[2]))
        return result

    def recovery(controller, state, plan, pair, elapsed=0.):
        nonlocal capture
        if state.ego.id != ident or plan.info.candidate_id != window.info.candidate_id or elapsed or checks:
            return original_shift(controller, state, plan, pair, elapsed)
        checks.update(**key, status="reached", shift_time_s=shot["time"] + state.tick * controller.dt,
                      planned_shift_s=window.shift_step * controller.control, front_id=pair.key[0], rear_id=pair.key[1],
                      archive_status=row["qp_status"], archive_width_m=row["bound_width_m"],
                      launch_position_m=state.ego.s, launch_speed_mps=state.ego.v, launch_accel=state.ego.a,
                      launch_tail_margin_m=state.road.ramp_end - LENGTH / 2 - state.ego.s)
        nominal = shift_corridor(state, plan, pair, controller.dt, controller.control)
        adverse, front, rear = adverse_corridor(state, plan, pair, controller.dt, controller.control)
        options = {
            "nominal_at_actual_launch": nominal,
            "adverse_front_only": shift_corridor(state, plan, pair, controller.dt, controller.control, front_path=front),
            "adverse_rear_only": shift_corridor(state, plan, pair, controller.dt, controller.control, rear_path=rear),
            "execution_both": adverse,
        }
        graph_pair = recovery_pairs(view).get(pair.key)
        if graph_pair is not None:
            forecast = adverse_corridor(view, plan, graph_pair, controller.dt, controller.control,
                                        forecast_launch=window.shift_step * controller.control)[0]
            records.extend(band_rows(key, shot, view, plan, graph_pair, forecast, "screen_from_original_snapshot"))
            checks["screen_from_original_snapshot_min_width_m"] = open_value(np.min(forecast.width))
        for name, band in options.items():
            data = list(band_rows(key, shot, state, plan, pair, band, name))
            records.extend(data)
            first = next((x for x in data if x["width_m"] is not None and x["width_m"] < 0), None)
            finite = [x["width_m"] for x in data if x["width_m"] is not None]
            checks[f"{name}_min_width_m"] = min(finite, default=None)
            checks[f"{name}_first_conflict_s"] = first["from_shift_s"] if first else None
            if first and name == "execution_both":
                checks.update(first_upper_source=first["upper_source"], first_lower_m=first["lower_m"],
                              first_upper_m=first["upper_m"], first_conflict_abs_s=first["actual_time_s"],
                              first_reference_tail_margin_m=first["road_margin_m"],
                              conflict_with_front_alone=bool(first["front_upper_m"] is not None
                                                           and first["front_upper_m"] < first["lower_m"]),
                              conflict_with_road_alone=bool(first["road_upper_m"] is not None
                                                          and first["road_upper_m"] < first["lower_m"]))
        if np.any(adverse.width < 0):
            for delta in (-2., 2., 4.):
                speed = np.clip(adverse.speed + delta, 0, 31)
                low, high, _, _ = position_bounds(state.road, speed, adverse.overlap,
                                                    np.isfinite(adverse.road_upper), adverse.front, adverse.rear)
                checks[f"fixed_envelope_width_dv_{delta:+g}_m"] = open_value(np.min(high - low))
            checks["fixed_envelope_without_road_min_width_m"] = open_value(np.min(adverse.front_upper - adverse.lower))
            # Translate only the target trajectory to show reference-to-band sensitivity.
            # Translating the target cannot change a band defined by the same fixed speed and vehicle envelopes.
            for delta in (-3., 3.):
                reference = adverse.position + delta
                slack = np.minimum(adverse.upper - reference, reference - adverse.lower)
                checks[f"fixed_envelope_reference_slack_ds_{delta:+g}_m"] = open_value(np.min(slack))
        capture = True
        try:
            return original_shift(controller, state, plan, pair, elapsed)
        finally:
            capture = False

    def pilot(controller, state):
        if checks:
            raise ReplayCaptured()
        if state.tick == 0 and state.ego.id == ident:
            controller.reset_for(state.ego)
            runtime = controller.round4_runtime
            runtime.head = ident
            runtime.active = Active(window, 0)
        if state.ego.id == ident and state.tick > window.shift_step * controller.control_ticks:
            raise ReplayCaptured()
        return original_calc(controller, state)

    LongitudinalMPC.solve, ctl.recovery_shift, ctl.merge_safety = solver, recovery, sweep
    try:
        if row["snapshot_id"] in (POSITIVE, SWEEP_FAILURE):
            base = guarded_trial(cfg, shot, None, run, None)
            outcome = guarded_trial(cfg, shot, window, run, base)
            checks.update({f"micro_{k}": val for k, val in outcome.items()})
        else:
            Controller.calculate = pilot
            profile = dict(cfg, warmup=0, count_time=15, followup=0, enforce_deadline=False,
                           graph_budget_ms=0, round5_causal_handoff=True)
            try:
                simulate(profile, shot["scenario"], shot["seed"], "d11", run, snapshot=shot)
            except ReplayCaptured:
                pass
    finally:
        Controller.calculate = original_calc
        LongitudinalMPC.solve, ctl.recovery_shift, ctl.merge_safety = original_solve, original_shift, original_sweep
    if not checks:
        checks.update(**key, status="prefix_not_reached", archive_status=row["qp_status"])
    if failure := next((r for r in sweep_rows if r["failed"]), None):
        checks.update(sweep_first_failure_s=failure["from_shift_s"],
                      sweep_first_failure_rear_m=failure["rear_margin_m"],
                      sweep_first_failure_front_m=failure["front_margin_m"],
                      sweep_first_failure_road_m=failure["road_margin_m"])
    return records, checks, sweep_rows


def draw_corridors(out, timeline, outcomes):
    import matplotlib.pyplot as plt

    conflict = next((r for r in outcomes if r.get("status") == "inconsistent_bounds"), None)
    selected = [r for r in outcomes if r["snapshot_id"] in (POSITIVE, SWEEP_FAILURE)]
    if conflict:
        selected.insert(0, conflict)
    fig, axes = plt.subplots(1, len(selected), figsize=(5 * len(selected), 4), squeeze=False)
    for axis, result in zip(axes[0], selected):
        sample = [r for r in timeline if r["snapshot_id"] == result["snapshot_id"]
                  and r["candidate_id"] == result["candidate_id"] and r["mode"] == "execution_both"]
        t = [r["from_shift_s"] for r in sample]
        for col, label in (("upper_m", "Upper bound"), ("lower_m", "Lower bound"),
                           ("ego_reference_s", "Ego reference"), ("road_upper_m", "Ramp edge")):
            axis.plot(t, [r[col] for r in sample], label=label)
        axis.set(title=result["snapshot_id"], xlabel="Time after lateral start (s)", ylabel="Position (m)")
        if result.get("execution_both_first_conflict_s") is not None:
            axis.axvline(result["execution_both_first_conflict_s"], color=".35", linestyle=":")
    axes[0, 0].legend()
    save_figure(fig, out / "figures", "corridor_timeline")


def run_corridor(out, workers):
    out.mkdir(parents=True, exist_ok=True)
    cfg = freeze(ROOT / "configs/round5_recovery_dev.yaml")
    folder = RUNS / "round5-candidate-mpc"
    shots = {r["snapshot_id"]: r for r in read_json(folder / "snapshots.json")}
    rows = csvrows(folder / "candidate_replay.csv")
    rows.sort(key=lambda r: (r["verified"] != "True", r["snapshot_id"] != SWEEP_FAILURE, r["snapshot_id"], r["candidate_id"]))
    jobs = [(cfg, shots[r["snapshot_id"]], r) for r in rows]
    timeline, outcomes, sweep = [], [], []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for idx, (t, result, sw) in enumerate(pool.map(replay_candidate, jobs), 1):
            timeline.extend(t)
            outcomes.append(result)
            sweep.extend(sw)
            if idx % 10 == 0:
                print(f"R6-1 replayed {idx}/{len(jobs)} registered candidates", flush=True)
    write_csv(out / "corridor_timeline.csv", timeline)
    write_csv(out / "qp_outcomes.csv", outcomes)
    write_csv(out / "candidate_replay.csv", outcomes)
    write_csv(out / "physical_sweep.csv", sweep)
    draw_corridors(out, timeline, outcomes)
    conflicts = [r for r in outcomes if r["status"] == "inconsistent_bounds"]
    counts = dict(Counter(r["status"] for r in outcomes))
    positive = next(r for r in outcomes if r.get("micro_verified")) if any(r.get("micro_verified") for r in outcomes) else None
    failed_sweep = next((r for r in outcomes if r.get("sweep_passed") is False), None)
    complete = len(conflicts) == 52 and positive is not None and failed_sweep is not None
    write_json(out / "gate_corridor.json", dict(status="pass" if complete else "review_required", passed=complete,
               candidates=len(outcomes), solver_status_counts=counts, positive=positive, sweep_failure=failed_sweep,
               first_conflict_sources=dict(Counter(r.get("first_upper_source") for r in conflicts)),
               conflicting_hybrid_counts={k: sum(r.get(f"{k}_first_conflict_s") is not None for r in conflicts)
                                          for k in ("nominal_at_actual_launch", "adverse_front_only", "adverse_rear_only")},
               offline_lp_status_counts=dict(Counter(str(r["offline_feasibility_status"]) for r in outcomes
                                                     if "offline_feasibility_status" in r))))
    print(f"R6-1 QP outcome counts: {counts}", flush=True)


def run_search(out, workers):
    from round6_search import audit_search

    audit_search(out, workers)
