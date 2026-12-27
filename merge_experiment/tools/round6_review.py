"""Verify round-six shards and evaluate registered engineering gates."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import os
from pathlib import Path
from shutil import copy2
import sys

import numpy as np

from merge_exp.cli import encode, fingerprint, freeze, open_shard, read_json, source_files, task_id, task_matrix, write_json
from merge_exp.metrics import compare_seed, interval, save_figure, write_csv
from merge_exp.round6 import ARMS, settings_for_arm
from merge_exp.round5_stop import SAFETY, frozen_labels
from round5_review import csvrows
from round6_audit import POSITIVE, ROOT, RUNS, check_hash

DIAG = RUNS / "round6-diagnosis"
ALIGN = RUNS / "round6-alignment"
DEV = RUNS / "round6-alignment-development-v3"
FORMAL = RUNS / "round6-recovery"
CONTRASTS = {
    "B11-B10": {"b11": 1, "b10": -1}, "B01-B00": {"b01": 1, "b00": -1},
    "B10-B00": {"b10": 1, "b00": -1},
    "A×F": {"b11": 1, "b10": -1, "b01": -1, "b00": 1},
}


def checked_shards(path, stage, cfg):
    manifest = read_json(path / "manifest.json")
    check_hash(path / "frozen_config.yaml", manifest["config_sha256"])
    expected = {task_id(stage, t) for t in task_matrix(stage, cfg)}
    ids = {task for task in manifest["tasks"] if task.startswith(stage + "-")}
    if ids != expected or manifest["stages"][stage]["status"] != "success":
        raise ValueError(f"incomplete matrix for {path.name}/{stage}")
    for task in sorted(ids):
        entry = manifest["tasks"][task]
        assert entry["status"] == "success"
        check_hash(path / entry["path"], entry["sha256"])
        shard = open_shard(path, entry)
        assert shard["arrival_sha256"] == entry["arrival_sha256"]
        yield task, entry, shard


def stage_timing(task, m):
    for stage in ("graph", "control", "validation", "fallback", "end_to_end"):
        if f"{stage}_samples" not in m:
            continue
        yield dict(task=task, arm=m["strategy"], scene=m["scenario"], seed=m["seed"], stage=stage,
                   samples=m[f"{stage}_samples"], max_ms=m.get(f"{stage}_max_ms"), timeouts=m["timeouts"],
                   **{f"p{q}_ms": m[f"{stage}_p{q}_ms"] for q in (50, 95, 99)})


def register():
    directory = RUNS / "round6-registration"
    cfg_file = ROOT / "configs/round6_recovery.yaml"
    cfg = freeze(cfg_file)
    gate = ALIGN / "gate_alignment.json"
    assert read_json(gate)["passed"]
    diag = DIAG / "gate_diagnosis.json"
    assert read_json(diag)["passed"]
    archived = read_json(DIAG / "seed_registration.json")
    assert cfg["seeds"] == archived["reservations"]["recovery"]
    smoke = RUNS / "round6-smoke-v3/manifest.json"
    assert read_json(smoke)["status"] == "complete"
    code = source_files()
    assert read_json(smoke)["source_files"] == code == read_json(DEV / "manifest.json")["source_files"]
    assert (cfg["dt_sim"], cfg["dt_control"], cfg["deadline_ms"], cfg["warmup"], cfg["count_time"],
            cfg["followup"], cfg["ramp_admission_limit"]) == (0.1, 0.2, 200, 120, 600, 300, 1)
    from merge_exp.sim import arrivals
    from dataclasses import asdict

    schedule = {f'{scene["name"]}-{seed}': sha256(encode([asdict(a) for a in arrivals(scene, seed, 720)]).encode()).hexdigest()
                for scene in cfg["scenarios"] for seed in cfg["seeds"]}
    tasks = [task_id("e3", t) for t in task_matrix("e3", cfg)]
    assert len(tasks) == len(set(tasks)) == 80
    frozen_inputs = {p.relative_to(ROOT).as_posix(): fingerprint(p) for p in (
        cfg_file, RUNS / "round5-recovery/frozen_config.yaml", RUNS / cfg["baseline_run"] / "manifest.json",
        ROOT / "run.ps1", gate, diag, smoke, DIAG / "seed_registration.json",
        Path(__file__), Path(__file__).with_name("round6_validation.py"))}
    archived_review = directory / "source/tools/round6_review.py"
    if archived_review.is_file():
        frozen_inputs[Path(__file__).relative_to(ROOT).as_posix()] = fingerprint(archived_review)
    data = dict(status="frozen_before_independent_runs", code=code, inputs=frozen_inputs,
                configuration=cfg, tasks=tasks, arrival_hashes=schedule,
                executable=sys.executable, threads={k: os.environ[k] for k in
                    ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")},
                budgets_ms=dict(graph=45, scoring_cutoff=170, direct_cutoff=185, overall=200),
                order=list(CONTRASTS), safe_counters=list(SAFETY), minimum_seeds_with_window_chain=5,
                head_occupancy="paired difference of seed-specific medians over positive vehicle occupation",
                next_vehicle_chain="low-speed restart trigger at <=1 m/s, observed movement >1 m/s and >0.1 m, shift, merge and actual next admission",
                selection="prefer passing B10; B11 additionally requires positive B11-B10 appointment chains in both scenes and an actual direct window chain",
                bootstrap=dict(seed=cfg["bootstrap_seed"], draws=cfg["bootstrap_draws"]))
    manifest = directory / "manifest.json"
    if manifest.is_file():
        assert read_json(manifest) == data
        return
    assert not (FORMAL / "manifest.json").exists(), "cannot pre-register after formal recovery starts"
    for rel, digest in code.items():
        target = directory / "source" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        copy2(ROOT / rel, target)
        check_hash(target, digest)
    write_json(manifest, data)
    print(f"R6-3 frozen {len(tasks)} tasks and {len(schedule)} external arrival schedules", flush=True)


def positive_selection(cfg):
    from merge_exp.round4_graph import windows
    from round5_candidate_audit import reconstruct

    shot = next(s for s in read_json(DIAG / "exemplar_snapshots.json") if s["snapshot_id"] == POSITIVE)
    view = reconstruct(shot, cfg)
    target = next(r for r in csvrows(DIAG / "qp_outcomes.csv") if r["snapshot_id"] == POSITIVE)
    expected = target["front_id"], target["rear_id"]
    rows = []
    for arm in ("b00", "b10"):
        options, counts = windows(view, cfg["dt_sim"], cfg["dt_control"], settings_for_arm(cfg, arm))
        matching = [c for c in options if (c.info.front_id, c.info.rear_id) == expected and c.shift_step == 0]
        rows.append(dict(arm=arm, snapshot_id=POSITIVE, retained=bool(matching),
                         historical_id=target["candidate_id"], candidates=[c.info.candidate_id for c in matching], **counts))
    return rows


def alignment():
    cfg = freeze(ROOT / "configs/round6_alignment.yaml")
    old = read_json(RUNS / "round5-recovery-dev-v3/manifest.json")
    short, direct, timing, handoff, handoff_legacy = [], [], [], [], []
    labels = frozen_labels(ROOT)
    for task, _, shard in checked_shards(DEV, "e2", cfg):
        m = shard["metrics"]
        arm, seed = m["strategy"], m["seed"]
        timing.extend(stage_timing(task, m))
        performed = {d["ego_id"] for d in shard["decisions"] if d["reason"] == "round4_shift"
                     and d["executed"] and d.get("candidate", "").endswith(":direct_backup")}
        for trip in shard["vehicles"]:
            if trip["vehicle_id"] in performed:
                direct.append(dict(task=task, seed=seed, arm=arm, vehicle_id=trip["vehicle_id"],
                                   started=trip["merge_start"], merged=trip["merged"], crossing=trip["crossing"]))
        if m["event"] == "short_ramp":
            original = old["tasks"][f"e2-short_ramp-{seed}-{'d11f' if arm in ('b01', 'b11') else 'd11'}"]
            check_hash(RUNS / "round5-recovery-dev-v3" / original["path"], original["sha256"])
            historical = open_shard(RUNS / "round5-recovery-dev-v3", original)["metrics"]
            short.append(dict(task=task, seed=seed, arm=arm, initial_class=labels[seed],
                              ramp_count=m["ramp_count"], historical_ramp_count=historical["ramp_count"],
                              ramp_merged=m["ramp_merged"], guard_minimum_risk=m["guard_minimum_risk"],
                              attempts=sum(d["reason"] == "round6_fallback_attempt" for d in shard["decisions"]),
                              direct_started=len(performed), **{key: m[key] for key in SAFETY}))
    aligned = read_json(DIAG / "gate_corridor.json")
    qp = csvrows(DIAG / "qp_outcomes.csv")
    comparisons = []
    for r in qp:
        width, previous = r.get("execution_both_min_width_m"), r.get("archive_width_m")
        error = abs(float(width) - float(previous)) if width and previous else None
        comparisons.append(dict(snapshot_id=r["snapshot_id"], candidate_id=r["candidate_id"],
                                archive_width_m=previous, shared_width_m=width, error_m=error,
                                qp_status=r["status"], corridor_conflict=r["status"] == "inconsistent_bounds"))
    for r in csvrows(DIAG / "historical_handoff_cases.csv"):
        handoff_legacy.append(dict(source="historical", **r))
    from round6_validation import same_state_alignment, handoff_tests

    samples, checks = same_state_alignment(cfg)
    handoff = handoff_tests(cfg, handoff_legacy)
    selection = positive_selection(cfg)
    fixed = [r for r in short if r["initial_class"] == "initially_feasible"]
    by_arm = {arm: dict(cases=sum(r["arm"] == arm for r in fixed),
                        **{key: sum(r[key] for r in fixed if r["arm"] == arm) for key in SAFETY}) for arm in ARMS}
    safety = all(r["cases"] == 22 and not any(r[k] for k in SAFETY) for r in by_arm.values())
    drift = max(r["error_m"] for r in comparisons if r["error_m"] is not None)
    entrants = any(r["merged"] is not None for r in direct)
    passed = (aligned["passed"] and checks["passed"] and safety and drift <= 1e-8 and entrants
              and all(r["retained"] for r in selection) and all(r["passed"] for r in handoff if r["source"] == "replay"))
    ALIGN.mkdir(parents=True, exist_ok=True)
    for name, rows in (("alignment_pairs", samples), ("historical_width_comparison", comparisons),
                       ("handoff_regression", handoff_legacy + handoff), ("timing_by_stage", timing),
                       ("short_ramp_regression", short), ("direct_development", direct), ("positive_selection", selection)):
        write_csv(ALIGN / f"{name}.csv", rows)
    gate = dict(status="pass" if passed else "failed", passed=passed, safety_by_arm=by_arm, samples=checks,
                graph_positive_retained=all(r["retained"] for r in selection), natural_k_verified=aligned["positive"] is not None,
                direct_merged=entrants, short_ramp_safe=safety, max_historical_width_error_m=drift,
                source_manifest_sha256=fingerprint(DEV / "manifest.json"),
                screen_tolerance_m=1e-8, graph_budget_ms=45, score_cutoff_ms=170,
                fallback_cutoff_ms=185, final_cutoff_ms=200)
    write_json(ALIGN / "gate_alignment.json", gate)
    print(f"R6-2 alignment {gate['status']}, direct merges in development: {sum(r['merged'] is not None for r in direct)}",
          flush=True)


def measure(task, shard, cfg):
    start, end = cfg["warmup"], cfg["warmup"] + cfg["count_time"]
    dt = cfg["dt_sim"]
    m = shard["metrics"]
    source = Counter()
    seen = set()
    for r in shard["crossings"]:
        assert r["counted"] == (start <= r["time"] < end)
        assert r["vehicle_id"] not in seen
        seen.add(r["vehicle_id"])
        if r["counted"]:
            source[r["source"]] += 1
    assert (source["M"], source["R"]) == (m["main_count"], m["ramp_count"])
    assert m["count_conserved"]
    roster = {(r["id"], r["source"], r["time"]) for r in shard["arrivals"]}
    assert roster == {(r["vehicle_id"], r["source"], r["scheduled"]) for r in shard["vehicles"]}
    for kind in ("collision", "out_of_bounds", "gap_violation"):
        assert m[f"ramp_{kind}"] == sum(r["ramp_related"] and r["type"] == kind for r in shard["hazards"])
    events = defaultdict(list)
    for record in shard["decisions"]:
        events[record["ego_id"]].append(record)
    ramp = sorted((r for r in shard["vehicles"] if r["source"] == "R"), key=lambda r: (r["scheduled"], r["vehicle_id"]))
    keys = dict(task=task, scene=m["scenario"], seed=m["seed"], arm=m["strategy"])
    vehicles, restart, fallback_trials = [], [], []
    for idx, trip in enumerate(ramp):
        ident = trip["vehicle_id"]
        t = events[ident]
        next_car = ramp[idx + 1] if idx + 1 < len(ramp) else {}
        admitted = next_car.get("admitted")
        start_tick = round(trip["merge_start"] / dt) if trip["merge_start"] is not None else None
        shift = next((e for e in t if e["reason"] == "round4_shift" and e["executed"]
                      and e["tick"] == start_tick), None)
        shift_s = None if shift is None else shift["tick"] * dt
        path = None if shift is None else "direct" if shift.get("candidate", "").endswith(":direct_backup") else "graph"
        in_window = start <= trip["scheduled"] < end
        chain = in_window and all(trip[k] is not None and start <= trip[k] < end for k in ("admitted", "merged", "crossing"))
        vehicle = dict(**keys, window_appointment=in_window, full_window_chain=chain, path=path,
                       next_id=next_car.get("vehicle_id"), next_admitted=admitted, **trip)
        vehicles.append(vehicle)
        if shift and trip["merged"] is not None and admitted is not None and shift_s < trip["merged"] <= admitted:
            for low in (e for e in t if e["reason"] == "round5_restart_trigger" and e["ego_speed"] <= 1):
                moving = next((e for e in t if low["tick"] < e["tick"] <= shift["tick"] and e["ego_speed"] > 1
                               and e["ego_s"] > low["ego_s"] + .1), None)
                if moving and moving["tick"] <= shift["tick"] and low["tick"] * dt < end:
                    restart.append(dict(**keys, vehicle_id=ident, path=path, low_s=low["tick"] * dt,
                                        moved_s=moving["tick"] * dt, shift_s=shift_s, merge_s=trip["merged"],
                                        next_id=next_car["vehicle_id"], next_admitted=admitted, crossing=trip["crossing"]))
                    break
        by_tick = defaultdict(list)
        for e in t:
            by_tick[e["tick"]].append(e)
        for tick, related in by_tick.items():
            attempt = next((e for e in related if e["reason"] == "round6_fallback_attempt"), None)
            if not attempt:
                continue
            safety = next((e for e in related if e.get("candidate", "").endswith(":direct_backup") and
                           e["reason"] in ("round4_shift", "round4_shift_rejected")), None)
            approved = bool(safety and safety["reason"] == "round4_shift" and safety["executed"])
            executed = approved and tick == start_tick
            if executed:
                status = "shift_started"
            elif approved:
                status = "approval_without_recorded_start"
            elif safety:
                status = "deadline_rejected" if safety.get("deadline_rejected") else safety.get("reject_reason")
            else:
                status = attempt["fallback_status"]
            row = dict(**keys, vehicle_id=ident, tick=tick, time_s=tick * dt, trigger=attempt["trigger"], status=status,
                       front_id=attempt.get("front_id"), rear_id=attempt.get("rear_id"),
                       candidate_id=safety.get("candidate") if safety else None,
                       wait_end_cutoff_ms=attempt.get("fallback_cutoff_ms"),
                       elapsed_ms=attempt.get("elapsed_from_cycle_ms"), controller_approved=approved, shift_started=executed,
                       merged=trip["merged"] if executed else None, next_admitted=admitted if executed else None,
                       crossing=trip["crossing"] if executed else None, full_window_chain=chain if executed else False)
            fallback_trials.append(row)
    occupied = [r["head_window_s"] for r in ramp if r.get("head_window_s", 0) > 0]
    facts = dict(**keys, appointments=sum(r["window_appointment"] for r in vehicles),
                 chain=sum(r["full_window_chain"] for r in vehicles), ramp_count=m["ramp_count"], main_count=m["main_count"],
                 total_flow=m["total_flow"], window_actual_admissions=sum(r["admitted"] is not None and start <= r["admitted"] < end for r in ramp),
                 head_median_s=float(np.median(occupied)) if occupied else None, head_window_s=m["head_window_s"],
                 actual_merges=m["ramp_merged"], direct_shifts=sum(r["path"] == "direct" for r in vehicles),
                 graph_shifts=sum(r["path"] == "graph" for r in vehicles),
                 direct_window_chains=sum(r["path"] == "direct" and r["full_window_chain"] for r in vehicles),
                 reached_next_entry=len(restart), **{k: m[k] for k in (*SAFETY, "guard_minimum_risk", "timeouts", "main_censored")})
    return facts, vehicles, restart, fallback_trials


def decision(cases, chains, aligned):
    pairs = defaultdict(dict)
    for c in cases:
        pairs[c["scene"], c["seed"]][c["arm"]] = c
    evidence = {}
    for arm in ("b10", "b11"):
        scenes = {}
        for scene in ("near_high", "low_high"):
            selected = [(g[arm], g["b00"]) for (s, _), g in sorted(pairs.items()) if s == scene]
            deltas = [a["head_median_s"] - b["head_median_s"] for a, b in selected
                      if a["head_median_s"] is not None and b["head_median_s"] is not None]
            facts = dict(pairs=len(selected), seed_chain=sum(a["chain"] > 0 for a, _ in selected),
                         chain_delta=sum(a["chain"] - b["chain"] for a, b in selected),
                         ramp_delta=sum(a["ramp_count"] - b["ramp_count"] for a, b in selected),
                         occupancy_pairs=len(deltas), head_median_difference_s=float(np.median(deltas)) if deltas else None,
                         unsafe_runs=sum(any(a[k] for k in SAFETY) for a, _ in selected))
            checks = dict(pairs=facts["pairs"] == 10, five_chain_seeds=facts["seed_chain"] >= 5,
                          appointments_improved=facts["chain_delta"] > 0, flow_improved=facts["ramp_delta"] > 0,
                          time_improved=len(deltas) == 10 and facts["head_median_difference_s"] < 0,
                          safety=facts["unsafe_runs"] == 0)
            scenes[scene] = dict(**facts, checks=checks)
        restarts = sum(r["arm"] == arm for r in chains)
        passes = bool(aligned["passed"] and aligned["natural_k_verified"] and restarts
                      and all(all(row["checks"].values()) for row in scenes.values()))
        evidence[arm] = dict(passed=passes, scenes=scenes, restart_chains=restarts)
    increment = {scene: sum(g["b11"]["chain"] - g["b10"]["chain"] for (s, _), g in pairs.items() if s == scene)
                 for scene in ("near_high", "low_high")}
    link = sum(c["direct_window_chains"] for c in cases if c["arm"] == "b11")
    supports = all(v > 0 for v in increment.values()) and link > 0
    selected = "b10" if evidence["b10"]["passed"] else "b11" if evidence["b11"]["passed"] and supports else None
    return dict(status="pass" if selected else "failed", passed=bool(selected), selected_arm=selected,
                short_ramp_passed=aligned["short_ramp_safe"], arms=evidence, fallback_increment=increment,
                actual_fallback_window_chains=link, fallback_increment_supported=supports,
                interaction_and_confirmation="allowed" if selected else "not_started")


def factorial(cases, cfg):
    groups, pool = defaultdict(dict), defaultdict(list)
    for c in cases:
        groups[c["scene"], c["seed"]][c["arm"]] = c
    rows = []
    outcomes = ("chain", "ramp_count", "main_count", "total_flow", "head_median_s", "head_window_s", "window_actual_admissions",
                "actual_merges", "direct_window_chains", "timeouts", *SAFETY)
    for (scene, seed), group in sorted(groups.items()):
        for label, factors in CONTRASTS.items():
            for metric in outcomes:
                values = [group[k][metric] for k in factors]
                delta = sum(v * f for v, f in zip(values, factors.values())) if None not in values else None
                rows.append(dict(scene=scene, seed=seed, contrast=label, metric=metric, difference=delta))
                pool[(scene, label, metric)].append(delta)
    rng = np.random.default_rng(cfg["bootstrap_seed"])
    summaries = [dict(scene=s, contrast=c, metric=m, **interval(v, rng, cfg["bootstrap_draws"]))
                 for (s, c, m), v in sorted(pool.items())]
    return rows, summaries


def formal_results(out, cfg):
    cases, vehicles, chains, fallback, timings, ledger, main_pairs = [], [], [], [], [], [], []
    groups = defaultdict(dict)
    registered = read_json(RUNS / "round6-registration/manifest.json")
    formal_manifest = read_json(FORMAL / "manifest.json")
    assert registered["code"] == formal_manifest["source_files"]
    for task, entry, shard in checked_shards(FORMAL, "e3", cfg):
        c, v, r, f = measure(task, shard, cfg)
        assert shard["arrival_sha256"] == registered["arrival_hashes"][f'{c["scene"]}-{c["seed"]}']
        cases.append(c)
        vehicles.extend(v)
        chains.extend(r)
        fallback.extend(f)
        timings.extend(stage_timing(task, shard["metrics"]))
        groups[c["scene"], c["seed"]][c["arm"]] = shard
        ledger.append(dict(task=task, status=entry["status"], path=entry["path"], sha256=entry["sha256"],
                           arrival_sha256=entry["arrival_sha256"]))
    assert len(cases) == 80
    for group in groups.values():
        base = group["b00"]
        for arm, run in group.items():
            assert run["arrivals"] == base["arrivals"] and run["arrival_sha256"] == base["arrival_sha256"]
            if arm != "b00":
                main_pairs.append(compare_seed(run, base, cfg))
    detailed, effects = factorial(cases, cfg)
    gate = decision(cases, chains, read_json(ALIGN / "gate_alignment.json"))
    summary = Counter((r["scene"], r["arm"], r["trigger"], r["status"]) for r in fallback)
    for name, rows in (("recovery_cases", cases), ("recovery_factorial", detailed), ("recovery_effects", effects),
                       ("ramp_funnel", vehicles), ("fallback_funnel", fallback), ("restart_chains", chains),
                       ("timing_by_stage", timings), ("paired_mainline", main_pairs), ("run_ledger", ledger),
                       ("fallback_summary", [dict(scene=s, arm=a, trigger=t, status=k, attempts=n)
                                             for (s, a, t, k), n in sorted(summary.items())])):
        write_csv(out / f"{name}.csv", rows)
    write_json(out / "gate_recovery.json", gate)
    for stage in ("interaction", "confirmation"):
        write_json(out / f"gate_{stage}.json", dict(tested=False, status="ready" if gate["passed"] else "not_started",
                                                    dependency="round6 recovery", recovery_passed=gate["passed"]))
    plot_formal(out, cfg, cases, vehicles)
    return gate, cases, fallback


def plot_formal(out, cfg, cases, vehicles):
    import matplotlib.pyplot as plt

    per = {(r["scene"], r["seed"], r["arm"]): r for r in cases}
    fig, axes = plt.subplots(1, 2, figsize=(10, 4), sharey=True)
    for axis, scene in zip(axes, ("near_high", "low_high")):
        x = np.arange(len(cfg["seeds"]))
        for offset, lane, title in ((-.18, "main_count", "Mainline"), (.18, "ramp_count", "Ramp")):
            delta = [per[scene, seed, "b11"][lane] - per[scene, seed, "b10"][lane] for seed in cfg["seeds"]]
            axis.bar(x + offset, delta, width=.36, label=title)
        axis.set(title=scene, xlabel="Paired seed", xticks=x, xticklabels=cfg["seeds"])
        axis.tick_params(axis="x", rotation=45)
        axis.axhline(0, color=".4", linewidth=.6)
    axes[0].legend()
    axes[0].set_ylabel("Vehicles crossing, B11 - B10")
    save_figure(fig, out / "figures", "source_paired_crossings")
    chosen = next((r for r in vehicles if r["arm"] == "b11" and r["merged"] is not None and r["next_admitted"] is not None), None)
    if chosen is None:
        chosen = next((r for r in vehicles if r["arm"] == "b11" and r["admitted"] is not None and r["next_id"]), None)
    if chosen:
        fig, axis = plt.subplots(figsize=(8, 3.8))
        labels = ("First vehicle admitted", "Lateral start", "Merge complete", "Next vehicle admitted", "Section crossing")
        keys = ("admitted", "merge_start", "merged", "next_admitted", "crossing")
        for i, key in enumerate(keys):
            if chosen[key] is not None:
                axis.scatter(chosen[key], i, color="#2a6f97")
            else:
                axis.text(.98, i, "No event by end of follow-up", transform=axis.get_yaxis_transform(), ha="right")
        axis.set(yticks=range(len(keys)), yticklabels=labels, xlabel="Simulation time (s)",
                 title=f"{chosen['scene']} {chosen['seed']} · {chosen['vehicle_id']} → {chosen['next_id']}")
        axis.invert_yaxis()
        save_figure(fig, out / "figures", "head_handoff_timeline")


def review(out):
    from round6_report import report

    out.mkdir(parents=True, exist_ok=True)
    if (FORMAL / "manifest.json").is_file() and read_json(FORMAL / "manifest.json").get("stages", {}).get("e3", {}).get("status") == "success":
        formal_results(out, freeze(ROOT / "configs/round6_recovery.yaml"))
    else:
        for stage in ("recovery", "interaction", "confirmation"):
            write_json(out / f"gate_{stage}.json", dict(tested=False, status="not_started", dependency="preceding gate"))
    report(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=RUNS / "round6-review")
    parser.add_argument("--alignment", action="store_true")
    parser.add_argument("--register", action="store_true")
    args = parser.parse_args()
    if args.alignment:
        alignment()
    elif args.register:
        register()
    else:
        review(args.out)


if __name__ == "__main__":
    main()
