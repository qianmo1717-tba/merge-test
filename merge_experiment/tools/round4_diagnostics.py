"""Recheck the frozen P1/P3 baselines and screen the P1 head snapshots."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import yaml

from merge_exp.cli import fingerprint, load_model, open_shard, read_json, source_files, write_json
from merge_exp.driver import LENGTH, RAMP_D
from merge_exp.metrics import save_figure, write_csv
from merge_exp.planner import ACC, DURATIONS, bounded_jerk, integrate
from merge_exp.sim import Controller, simulate
from merge_exp.spacetime import search
from merge_exp.upstream import search as legacy_search

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "runs" / "round3-t4-old"
CASES = (("near_high", 20004), ("near_high", 20006), ("near_high", 20020),
         ("near_high", 20023), ("low_low", 20008))
METRICS = ("main_count", "ramp_count", "ramp_merged", "ramp_collision", "ramp_out_of_bounds",
           "ramp_gap_violation", "guard_minimum_risk", "unchecked_first_steps")


def domain_sanity():
    groups = {
        "closed_loop_development": (81001, 81010),
        "near_high_confirmation": (82001, 82030),
        "event_confirmation": (83001, 83030),
        "event_development": (83101, 83110),
        "proxy_development": (84001, 84010),
        "proxy_confirmation": (84101, 84110),
    }
    histories = defaultdict(set)
    manifests = sorted((ROOT / "runs").glob("*/manifest.json"))
    for path in manifests:
        if path.parent.name.startswith("round4-"):
            continue
        manifest = read_json(path)
        for seed in manifest.get("seeds", ()):
            histories[int(seed)].add(path.parent.name)
        tasks = manifest.get("tasks", {})
        if isinstance(tasks, dict):
            for key in tasks:
                for part in key.split("-"):
                    if part.isdecimal():
                        histories[int(part)].add(path.parent.name)
        config = path.parent / "frozen_config.yaml"
        if config.is_file():
            frozen = yaml.safe_load(config.read_text(encoding="utf-8"))
            for key, value in frozen.items():
                if key.endswith("seeds") and isinstance(value, list):
                    for seed in value:
                        if isinstance(seed, int):
                            histories[seed].add(path.parent.name)
    result = {}
    for name, (a, b) in groups.items():
        seeds = list(range(a, b + 1))
        conflicts = {seed: sorted(histories[seed]) for seed in seeds if seed in histories}
        result[name] = dict(seeds=seeds, manifest_conflicts=conflicts, used_in_this_run=False)
    return result


def pick_snapshots(old, settings):
    begin = settings["warmup"]
    end = begin + settings["count_time"]
    dt = settings["dt_sim"]
    ramps = [r for r in old["vehicles"] if r["source"] == "R" and r.get("head_since") is not None]
    delayed = sorted(ramps, key=lambda r: r.get("head_window_s", 0), reverse=True)[:2]
    by_id = defaultdict(list)
    for d in old["decisions"]:
        if d["reason"] == "upstream_preview":
            by_id[d["ego_id"]].append(d)
    selected = defaultdict(list)
    for r in delayed:
        if r.get("head_window_s", 0) < 15:
            continue
        e = r["vehicle_id"]
        frames = by_id[e]
        if not frames:
            continue
        available = next((i for i, row in enumerate(frames) if row["preview_gap"] is not None), None)
        lost = next((row for i, row in enumerate(frames[:-2])
                     if available is not None and i > available and
                     not any(z["preview_gap"] is not None for z in frames[i:i+3])), None)
        low = next((z for z in frames if z["ego_speed"] <= 0.25), None)
        low_window = next((z for z in frames if z["ego_speed"] <= 0.25
                           and begin <= z["tick"] * dt < end), None)
        for label, frame in (("admission", frames[0]), ("after_admission", frames[min(5, len(frames)-1)]),
                             ("first_preview", frames[available] if available is not None else None),
                             ("three_preview_misses_after_hit", lost),
                             ("first_low_speed", low), ("low_speed_in_window", low_window)):
            if frame:
                selected[e, frame["tick"]].append(label)
    return selected


def reacceleration(view, control, dt):
    cars = sorted(view.main, key=lambda car: (abs(car.s - view.ego.s), car.id))[:4]
    if not cars:
        return dict(target_speed_mps=None, accel_only_s=None, accel_only_m=None, align_plus_shift_m=None)
    target = float(np.median([v.v for v in cars]))
    s, v, a = view.ego.s, view.ego.v, view.ego.a
    steps = 0
    while v < target - 1e-7:
        jerk = bounded_jerk(a, ACC[1], control)
        for _ in range(round(control / dt)):
            s, v, a = integrate(s, v, a, jerk, dt)
        steps += 1
    return dict(target_speed_mps=target, accel_only_s=steps * control, accel_only_m=s - view.ego.s,
                align_plus_shift_m=s - view.ego.s + target * min(DURATIONS))


def replay(job):
    scene_name, seed, arm, snapshots = job
    settings = yaml.safe_load((BASE / "frozen_config.yaml").read_text(encoding="utf-8"))
    model = load_model(BASE)
    scene = next(s for s in settings["scenarios"] if s["name"] == scene_name)
    task = f"e3-{scene_name}-{seed}-{arm}"
    ref = read_json(BASE / "manifest.json")["tasks"][task]
    if fingerprint(BASE / ref["path"]) != ref["sha256"]:
        raise ValueError(f"invalid reference shard: {task}")
    old = open_shard(BASE, ref)
    wanted = pick_snapshots(old, settings) if snapshots else {}
    captured = {}
    calculate = Controller.calculate

    def capture(controller, view):
        key = view.ego.id, view.tick
        if key in wanted and abs(RAMP_D - view.ego.d) < 1e-8:
            captured[key] = view
        return calculate(controller, view)

    Controller.calculate = capture
    try:
        out = simulate(settings, scene, seed, arm, model)
    finally:
        Controller.calculate = calculate

    def crossings(result):
        return [(r["vehicle_id"], r["source"], r["time"], r["counted"]) for r in result["crossings"]]

    def trips(result):
        return {r["vehicle_id"]: tuple(r[key] for key in ("scheduled", "admitted",
                   "merge_start", "merged", "crossing")) for r in result["vehicles"]}

    def results(result):
        return {key: result["metrics"].get(key) for key in METRICS}

    checks = dict(task_id=task, frozen_shard=ref["sha256"], historical_donor=ref.get("archive_donor"),
                  metrics_match=results(old) == results(out), arrival_list_equal=old["arrivals"] == out["arrivals"],
                  crossing_ids_equal=[r[0] for r in crossings(old)] == [r[0] for r in crossings(out)],
                  crossings_equal=crossings(old) == crossings(out), trip_times_equal=trips(old) == trips(out),
                  hazards_equal=old["hazards"] == out["hazards"], snapshots_planned=len(wanted),
                  snapshots_captured=len(captured), **results(out))
    extra = set(trips(old)).symmetric_difference(trips(out))
    changes = sorted(v for v, vals in trips(out).items() if vals != trips(old).get(v))
    if extra and not changes:
        changes = sorted(extra)
    checks["changed_trips"] = len(changes)
    checks["changed_ids_sample"] = "|".join(changes[:10])
    def decisions_for(result):
        return [tuple(row.get(k) for k in ("tick", "ego_id", "reason", "guard_reason", "emergency_reason"))
                for row in result["decisions"]
                if "guard" in row["reason"] or "fallback" in row["reason"] or "no_safe_action" in row["reason"]]
    checks["fallback_reasons_equal"] = decisions_for(old) == decisions_for(out)
    trips_data = [dict(task_id=task, **r) for r in out["vehicles"]]
    crossing_data = [dict(task_id=task, **r) for r in out["crossings"]]
    trajectory = [dict(task_id=task, time_s=row["tick"] * settings["dt_sim"],
                       ego_id=row["ego_id"], position_m=row["ego_s"], speed_mps=row["ego_speed"])
                  for row in out["decisions"] if row["reason"] == "upstream_preview"]
    data, funnel, state_rows = [], [], []
    for (car, tick), labels in sorted(wanted.items()):
        if (car, tick) not in captured:
            data.append(dict(task_id=task, ego_id=car, tick=tick, phase="|".join(labels), state="missing"))
            continue
        view = captured[car, tick]
        dt, control = settings["dt_sim"], settings["dt_control"]
        started = perf_counter()
        graph, counts = search(view, dt, control, stride=0.6, beam=16)
        graph_ms = (perf_counter() - started) * 1000
        legacy, _, immediate, legacy_counts = legacy_search(view, dt, settings["upstream_preview_s"],
            settings["upstream_spacing_s"], settings["upstream_reserve_m"], settings["upstream_hold_s"])
        snapshot_id = f"{scene_name}-{seed}-{arm}-{car}-{tick}"
        data.append(dict(task_id=task, snapshot_id=snapshot_id, ego_id=car, tick=tick, time_s=tick * dt,
                         phase="|".join(labels), state="nominal_screen", position_m=view.ego.s,
                         speed_mps=view.ego.v, remaining_m=view.road.ramp_end - LENGTH / 2 - view.ego.s,
                         graph_windows=len(graph), graph_immediate=sum(c.t_lateral_window[0] == 0 for c in graph),
                         legacy_preview=legacy is not None, legacy_immediate=len(immediate),
                         first_graph_shift_s=graph[0].t_lateral_window[0] if graph else None,
                         **reacceleration(view, control, dt)))
        funnel.append(dict(snapshot_id=snapshot_id, graph_ms=graph_ms, **counts,
                           **{f"legacy_{key}": val for key, val in legacy_counts.items()}))
        state_rows.append(dict(snapshot_id=snapshot_id, view=asdict(view),
                               candidates=[asdict(c) for c in graph]))
    print(f"[baseline] {task} trip_times={checks['trip_times_equal']} snapshots={len(captured)}", flush=True)
    return checks, trips_data, crossing_data, trajectory, data, funnel, state_rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=False)
    seeds = domain_sanity()
    write_json(out / "seed_reservations.json", seeds)
    if any(r["manifest_conflicts"] for r in seeds.values()):
        raise ValueError("a reserved seed appears in a historical run")
    jobs = [(scene, seed, arm, arm == "p1" and seed in (20004, 20006))
            for scene, seed in CASES for arm in ("p1", "p3")]
    source = read_json(BASE / "manifest.json")
    config = yaml.safe_load((BASE / "frozen_config.yaml").read_text(encoding="utf-8"))
    write_json(out / "frozen_config.json", dict(third_round=config, cases=CASES,
               graph=dict(horizon=10, launch_stride=0.6, beam=16, response="K",
                          geometry="visible interior pairs", evidence="reference IDM nominal screen")))
    manifest = dict(status="running", baseline=BASE.name, baseline_manifest_sha256=fingerprint(BASE / "manifest.json"),
                    frozen_config_sha256=fingerprint(BASE / "frozen_config.yaml"),
                    gmm_sha256=fingerprint(BASE / "models/calibrated.pkl"),
                    current_source=source_files(), old_source=source["source_files"],
                    diagnostic_sha256=fingerprint(Path(__file__)), planned=jobs)
    write_json(out / "manifest.json", manifest)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(replay, jobs))
    checks, trips, crossings, trajectory, inventory, funnel, state_rows = zip(*results)
    for filename, rows in (("baseline_replay", checks), ("baseline_trips", sum(trips, [])),
                           ("baseline_crossings", sum(crossings, [])), ("head_trajectory", sum(trajectory, [])),
                           ("opportunity_inventory", sum(inventory, [])), ("candidate_funnel", sum(funnel, []))):
        write_csv(out / f"{filename}.csv", rows)
    write_json(out / "opportunity_snapshots.json", sum(state_rows, []))
    fig, axes = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    targets = {q["task_id"]: q["ego_id"] for q in reversed(sum(inventory, []))}
    for group in trajectory:
        if not group:
            continue
        task = group[0]["task_id"]
        if task not in targets:
            continue
        head = targets[task]
        rows = [row for row in group if row["ego_id"] == head]
        axes[0].plot([q["time_s"] for q in rows], [q["position_m"] for q in rows],
                     label=f"{task.split('-')[-2]} {head}")
        axes[1].plot([q["time_s"] for q in rows], [q["speed_mps"] for q in rows])
    axes[0].legend()
    axes[0].set_ylabel("Position (m)")
    axes[1].set(xlabel="Simulation time (s)", ylabel="Speed (m/s)")
    save_figure(fig, out / "figures", "head_trajectory")
    manifest.update(status="complete", results=list(checks),
                    artifacts={p.relative_to(out).as_posix(): fingerprint(p)
                               for p in sorted(out.rglob("*")) if p.is_file() and p.name != "manifest.json"})
    write_json(out / "manifest.json", manifest)


if __name__ == "__main__":
    main()
