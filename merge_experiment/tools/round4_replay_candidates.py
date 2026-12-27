"""Counterfactual simulation of nominal K opportunities on common arrivals."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
from pathlib import Path

import yaml

from merge_exp.cli import fingerprint, load_model, read_json, write_json
from merge_exp.game import Gap, Option, constant_forecast
from merge_exp.metrics import write_csv
from merge_exp.planner import merge_safety, plan_jerk, projected_ego, time_axis
from merge_exp.sim import Controller, simulate

BASE = Path(__file__).resolve().parents[1] / "runs" / "round3-t4-old"


def replay(job):
    seed, scene_name, baseline, state, candidate = job
    settings = yaml.safe_load((BASE / "frozen_config.yaml").read_text(encoding="utf-8"))
    model = load_model(BASE)
    scene = next(s for s in settings["scenarios"] if s["name"] == scene_name)
    dt, period = settings["dt_sim"], settings["dt_control"]
    control_ticks = round(period / dt)
    start = state["tick"]
    prefix = candidate["prefix"]
    begin = start + len(prefix) * control_ticks
    gap_key = candidate["front_id"], candidate["rear_id"]
    duration, target = candidate["lateral_duration"], candidate["target_accel"]
    status = dict(activated=False, guard_replaced=False, commit=False, failure=None)
    original_calculate, original_guard = Controller.calculate, Controller.guard

    def calculate(controller, view):
        if (view.tick < start or view.tick > begin or view.tick % control_ticks
                or status["failure"] or status["commit"]):
            return original_calculate(controller, view)
        if view.ego.id != state["ego"]["id"]:
            if view.tick == start:
                status["failure"] = "snapshot_id_mismatch"
            return original_calculate(controller, view)
        if view.tick == start:
            ego = state["ego"]
            if max(abs(getattr(view.ego, attr) - ego[attr]) for attr in ("s", "v", "a", "d")) > 1e-5:
                status["failure"] = "snapshot_kinematic_mismatch"
                return original_calculate(controller, view)
            if controller.merge or controller.observation:
                status["failure"] = "active_plan_at_snapshot"
                return original_calculate(controller, view)
            controller.reset_for(view.ego)
            status["activated"] = True
        if not status["activated"]:
            return original_calculate(controller, view)
        if view.tick < begin:
            controller.jerk = prefix[(view.tick - start) // control_ticks]
            controller.last_signal = "approach"
            return controller.jerk

        cars = sorted(view.main, key=lambda v: (-v.s, v.id))
        matching = [(i, f, r) for i, (f, r) in enumerate(zip(cars, cars[1:]))
                    if (f.id, r.id) == gap_key]
        status["alignment_position_error_m"] = view.ego.s - candidate["s_align"]
        status["alignment_speed_error_mps"] = view.ego.v - candidate["v_align"]
        if matching:
            i, front, rear = matching[0]
            gap = Gap(front, rear, cars[i + 2] if i + 2 < len(cars) else None)
            times = time_axis(dt, duration + period)
            s, v, _, _ = projected_ego(view.ego, target, dt, len(times))
            f, r = constant_forecast(gap, times)
            safe, front_margin, rear_margin = merge_safety(s, v, f, r, times, 0, duration, view.road)
            status["recheck_front_margin_m"] = float(front_margin)
            status["recheck_rear_margin_m"] = float(rear_margin)
            if safe:
                jerk = plan_jerk(view.ego, target, front, rear, view.road, period, dt, duration)
                if jerk is not None:
                    option = Option(gap, "merge", target, duration)
                    controller.merge, controller.merge_started = option, view.tick
                    controller.option, controller.last_signal = option, "merge"
                    controller.jerk = jerk
                    status["commit"] = True
                    return jerk
                status["failure"] = "mpc_infeasible_at_shift"
            else:
                status["failure"] = "shift_recheck_rejected"
        else:
            status["failure"] = "pair_no_longer_adjacent"
        controller.next_decision = view.tick
        return original_calculate(controller, view)

    def guard(controller, view, proposed):
        actual = original_guard(controller, view, proposed)
        if status["activated"] and start <= view.tick <= begin and view.tick % control_ticks == 0:
            if abs(actual - proposed) > 1e-7 or (view.tick == begin and status["commit"]
                                                  and controller.merge_started != view.tick):
                status["guard_replaced"] = True
                status["failure"] = status["failure"] or "shared_guard_replaced"
                controller.next_decision = view.tick + control_ticks
        return actual

    Controller.calculate, Controller.guard = calculate, guard
    try:
        out = simulate(settings, scene, seed, "p1", model)
    finally:
        Controller.calculate, Controller.guard = original_calculate, original_guard
    m = out["metrics"]
    vehicle = next(v for v in out["vehicles"] if v["vehicle_id"] == state["ego"]["id"])
    executed = (status["commit"] and not status["guard_replaced"] and vehicle["merge_start"] is not None
                and abs(vehicle["merge_start"] - begin * dt) <= 1e-7 and vehicle["merged"] is not None)
    ramp_safety = sum(m[k] for k in ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation",
                                    "guard_minimum_risk", "unchecked_first_steps"))
    if executed and ramp_safety == 0:
        status["label"] = "completed_with_guard"
    elif executed:
        status["label"] = "completed_with_safety_event"
    else:
        status["label"] = status["failure"] or "candidate_not_completed"
    arrival_match = baseline["arrivals"] == out["arrivals"]
    if not arrival_match:
        raise RuntimeError("counterfactual changed the exogenous arrival stream")
    return dict(scene=scene_name, seed=seed, candidate_id=candidate["candidate_id"],
                planned_shift_s=begin * dt, ego_id=vehicle["vehicle_id"],
                actual_shift_s=vehicle["merge_start"], actual_merge_s=vehicle["merged"],
                actual_crossing_s=vehicle["crossing"], arrival_list_equal=arrival_match,
                delta_total_flow=m["total_flow"] - baseline["metrics"]["total_flow"],
                delta_main_count=m["main_count"] - baseline["metrics"]["main_count"],
                delta_ramp_count=m["ramp_count"] - baseline["metrics"]["ramp_count"],
                **{f"delta_{k}": m[k] - baseline["metrics"][k] for k in
                   ("ramp_window_admitted", "ramp_window_crossed", "head_window_s", "head_longest_window_s")},
                **{k: m[k] for k in ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation",
                                     "guard_minimum_risk", "unchecked_first_steps")},
                **status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnostics", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=False)
    inventory = args.diagnostics / "opportunity_snapshots.json"
    active = [r for r in read_json(inventory) if r["candidates"]]
    jobs = []
    for snap in active:
        scene, listed_seed, arm, *_ = snap["snapshot_id"].split("-")
        seed = int(listed_seed)
        simulated = BASE / "shards" / f"e3-{scene}-{seed}-{arm}.json.gz"
        expected = read_json(BASE / "manifest.json")["tasks"][simulated.name.removesuffix(".json.gz")]
        if fingerprint(simulated) != expected["sha256"]:
            raise ValueError(f"changed counterfactual baseline: {simulated}")
        with gzip.open(simulated, "rt", encoding="utf-8") as stream:
            original = json.load(stream)
        jobs.extend((seed, scene, original, snap["view"], candidate) for candidate in snap["candidates"])
    manifest = dict(status="running", candidates=len(jobs), inventory_sha256=fingerprint(inventory),
                    diagnostic_sha256=fingerprint(Path(__file__)),
                    historical_baseline_sha256=fingerprint(BASE / "manifest.json"),
                    scope="nominal K graph candidates, one intervention per replay, A1")
    write_json(out / "manifest.json", manifest)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(replay, jobs))
    target = out / "candidate_counterfactuals.csv"
    write_csv(target, rows)
    manifest.update(status="complete", result_sha256=fingerprint(target))
    write_json(out / "manifest.json", manifest)
    print(f"[opportunities] evaluated={len(rows)}", flush=True)


if __name__ == "__main__":
    main()
