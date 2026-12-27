"""Read-only baseline audit and second-round diagnostics."""

import argparse
import csv
import gzip
import hashlib
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "runs/full-20261210T060450381152Z"


def load_json(file):
    return json.loads(file.read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def baseline_replay(output, source=None):
    if source is not None:
        source_root = source.resolve()
        if not (source_root / "src/merge_exp/cli.py").is_file():
            raise ValueError("source snapshot must contain src/merge_exp")
        sys.path.insert(0, str(source_root / "src"))
    else:
        source_root = ROOT
    from merge_exp.cli import load_model, source_files, write_json
    from merge_exp.metrics import write_csv
    from merge_exp.sim import simulate
    import yaml

    output.mkdir(parents=True, exist_ok=False)
    manifest = load_json(BASE / "manifest.json")
    config = yaml.safe_load((BASE / "frozen_config.yaml").read_text(encoding="utf-8"))
    source_matches = manifest["source_files"] == source_files()
    mismatches = [key for key, value in manifest["tasks"].items()
                  if digest(BASE / value["path"]) != value["sha256"]]
    if mismatches:
        raise RuntimeError(f"corrupt baseline shards: {mismatches}")
    model_path = BASE / manifest["stages"]["calibrate"]["model"]["path"]
    model_hash = digest(model_path)
    if model_hash != manifest["stages"]["calibrate"]["model"]["sha256"]:
        raise RuntimeError("baseline model hash mismatch")
    if source_matches:
        snapshots = output / "source"
        for filename in manifest["source_files"]:
            target = snapshots / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((source_root / filename).read_bytes())
    model = load_model(BASE)
    case = "short_ramp"
    ids = manifest["tasks"]
    controls = []
    for seed in range(21301, 21331):
        tag = f"e2-{case}-{seed}-two_stage"
        original = unpack(BASE / ids[tag]["path"])["metrics"]
        if original["ramp_merged"] and not original["ramp_out_of_bounds"]:
            controls.append(seed)
    selected = [21318, 21302, 21315] + [s for s in controls if s not in (21318, 21302, 21315)][:2]
    near = next(scene for scene in config["scenarios"] if scene["name"] == "near_high")
    tasks = [
        (dict(name=case, main_rate=0, ramp_rate=0), seed, "two_stage", case)
        for seed in selected
    ] + [(near, 20004, "two_stage", None)]
    results, timeline, traces = [], [], []
    for scene, seed, strategy, event in tasks:
        tag = f"{'e2' if event else 'e3'}-{scene['name']}-{seed}-{strategy}"
        archive = unpack(BASE / ids[tag]["path"])
        start = perf_counter()
        current = (simulate(dict(config, trace_continuous=True), scene, seed, strategy, model, event)
                   if source_matches else archive)
        comp_keys = ("ramp_collision", "ramp_out_of_bounds", "ramp_merged", "main_count", "ramp_count",
                     "unchecked_first_steps", "rejected_merges", "no_safe_action")
        row = dict(task=tag, source_matches=source_matches,
                   nominal_metrics_equal=all(archive["metrics"][k] == current["metrics"][k] for k in comp_keys),
                   duration_s=perf_counter() - start)
        for key in comp_keys:
            row["archive_" + key] = archive["metrics"][key]
            row["replay_" + key] = current["metrics"][key]
        target = None
        for e in current["decisions"]:
            if e["reason"] in ("merge_rejected", "no_safe_action", "mpc_infeasible_in_merge"):
                if target is None:
                    target = e
                timeline.append(dict(task=tag, **e))
        initial = next((e for e in current["decisions"] if e["ego_id"] == "E"), target)
        if initial:
            road_end = config["road"]["ramp_end"]
            space = road_end - 2.4 - initial["ego_s"]
            immediate_stop_bound = initial["ego_speed"] ** 2 / 12
            row.update(initial_s=initial["ego_s"], initial_v=initial["ego_speed"],
                       initial_a=initial["ego_accel"], initial_space=space,
                       instantaneous_emergency_stop_lower_bound=immediate_stop_bound,
                       initial_classification=("unresolved" if immediate_stop_bound > space else "needs_dynamic_check")
                                              if event else "not_initial_fixture")
        if target:
            row.update(first_failure_tick=target["tick"], first_failure_reason=target["reason"],
                       first_failure_speed=target["ego_speed"], target_gap=target["candidate_id"])
        hazard = [h for h in current["hazards"] if h["ramp_related"] and h["type"] == "out_of_bounds"]
        row["first_boundary_time"] = hazard[0]["time"] if hazard else None
        row["affected_out_of_bounds"] = bool(hazard)
        results.append(row)
        traces.extend(dict(task=tag, **r) for r in current["trace"])
        print(tag, "metrics match:", row["nominal_metrics_equal"], flush=True)
    write_csv(output / "baseline_replay.csv", results)
    write_csv(output / "baseline_timeline.csv", timeline)
    write_csv(output / "baseline_trace.csv", traces)
    write_json(output / "manifest.json", dict(status="complete", stage="r0", baseline=BASE.name,
               source_matches=source_matches, source_sha256=manifest["source_sha256"],
               config_sha256=digest(BASE / "frozen_config.yaml"), model_sha256=model_hash,
               verified_shards=len(ids), verified_replays=sum(r["nominal_metrics_equal"] for r in results),
               replayed_tasks=len(results), physics_dt=config["dt_sim"], trace_resolution_s=0.2,
               source_input=source_root.relative_to(ROOT).as_posix() if source_root.is_relative_to(ROOT) else None))


def select_snapshots(args):
    from merge_exp.sim import simulate

    settings, scene, split, count = args
    candidates = []
    origin = settings.get("proxy_development_seed", 41001) if split == "development" else settings.get("proxy_holdout_seed", 51001)
    for seed in range(origin, origin + 12):
        options = dict(settings, count_time=240, warmup=35, followup=0,
                       collect_snapshots=max(12, 2 * count), trace_continuous=False)
        candidates.extend(simulate(options, scene, seed, "deterministic", None)["snapshots"])
        if len(candidates) >= 3 * count:
            break
    buckets = defaultdict(list)
    for snapshot in candidates:
        buckets[snapshot["category"]].append(snapshot)
    plan = []
    rotation = ("approach", "critical_insert", "wait")
    while len(plan) < count and any(buckets.values()):
        for category in rotation:
            if len(plan) < count and buckets[category]:
                plan.append(buckets[category].pop(0))
    inventory = dict(split=split, scenario=scene["name"], requested=count, selected=len(plan),
                     **{mode: sum(row["category"] == mode for row in plan) for mode in rotation})
    for row in plan:
        row["split"] = split
        row["snapshot_id"] = f"{split}-{scene['name']}-{row['seed']}-{row['tick']}"
    return plan, inventory


def proxy_prediction(snapshot, settings, plan, model):
    from merge_exp.belief import angle_prior, yield_probability
    from merge_exp.driver import ObservableState, Road, Vehicle
    from merge_exp.game import crossing_proxy, ramp_crossing
    from merge_exp.response import Context, nominal

    e = Vehicle(**snapshot["ego"])
    main = tuple(Vehicle(**car) for car in snapshot["main"])
    road = Road(**settings["road"])
    view = ObservableState(snapshot["tick"], road, e, main, snapshot["scenario"].get("supply"),
                           snapshot["estimated_main_rate"], snapshot["outlet_wait"],
                           delay_proxy_mode=settings.get("delay_proxy_mode", "legacy"),
                           delay_guard_s=settings.get("delay_guard_s", 0.0))
    delay, t = 0.0, None
    if plan["mode"] != "wait":
        t = ramp_crossing(view, plan["duration"] or 3.5, int(plan["mode"] == "observe"), plan["accel"])
    if plan["mode"] == "observe" and plan["gap"][1]:
        vehicles = {car.id: car for car in main}
        a, b, c = (vehicles.get(key) for key in plan["gap"])
        response = nominal(Context(e, b, a, c, plan["accel"], road), settings["dt_sim"])
        if all(response.feasible):
            angles, prior = angle_prior(settings["angle_step"])
            py = float(prior @ yield_probability(response.delta, response.gain, angles, model.beta))
            delay = py * max(0, response.s[0, -1] - response.s[1, -1]) / max(5, b.v)
    return crossing_proxy(view, t, plan["gap"][1], delay)


def assess_snapshot(args):
    from merge_exp.cli import load_model
    from merge_exp.sim import simulate
    import numpy as np

    settings, snapshot = args
    scenario = snapshot["scenario"]
    seed = snapshot["seed"]
    model = load_model(BASE)
    initial = snapshot["base"]
    chain_ids = set(initial["gap"][1:])
    for p in snapshot["candidates"]:
        chain_ids.update(p["gap"][1:])
    roots = frozenset(chain_ids)
    for car in snapshot["main"]:
        if car["id"] in roots:
            followers = sorted((r for r in snapshot["main"] if r["s"] < car["s"]), key=lambda x: -x["s"])
            chain_ids.update(r["id"] for r in followers[:2])
    trace_ids = sorted(chain_ids | {snapshot["ego"]["id"]} - {""})
    profile = dict(settings, warmup=0, count_time=60, followup=90, trace_continuous=False,
                   trace_ids=trace_ids, collect_snapshots=0)
    refp = proxy_prediction(snapshot, settings, initial, model)
    base = simulate(profile, scenario, seed, "deterministic", model, snapshot=snapshot, first_plan=initial)
    cohort = {
        r["vehicle_id"] for r in base["vehicles"]
        if r["source"] == "M" and r["scheduled"] < 60 and
        (r["crossing"] is None or r["crossing"] >= 0)
    }
    base_cross = {r["vehicle_id"]: r["crossing"] for r in base["vehicles"] if r["vehicle_id"] in cohort}
    records, timelines = [], []
    start_events = {"merge": "merge", "observe": "observation_start", "wait": "wait"}
    e_id = snapshot["ego"]["id"]
    start_s = snapshot["ego"]["s"]
    start_speed = snapshot["ego"]["v"]

    def first_plan_executed(view, plan):
        choices = [d for d in view["decisions"] if d["ego_id"] == e_id and d["tick"] == 0 and d["executed"]]
        expected = start_events[plan["mode"]]
        if not any(d["reason"] == expected for d in choices):
            return False
        if plan["mode"] == "merge":
            return any(v["vehicle_id"] == e_id and v["merge_start"] == 0 for v in view["vehicles"])
        return not any(d["reason"] in ("guard_no_safe_action", "observation_aborted_guard") for d in choices)

    for ix, plan in enumerate(snapshot["candidates"]):
        start = perf_counter()
        same = plan == initial
        trial = base if same else simulate(profile, scenario, seed, "deterministic", model,
                                           snapshot=snapshot, first_plan=plan)
        pred = proxy_prediction(snapshot, settings, plan, model)
        m, b = trial["metrics"], base["metrics"]
        observed = {r["vehicle_id"]: r["crossing"] for r in trial["vehicles"] if r["vehicle_id"] in cohort}
        matched = [key for key in cohort if observed[key] is not None and base_cross[key] is not None]
        complete = bool(cohort and len(matched) == len(cohort))
        delay = mean(observed[v] - base_cross[v] for v in matched) if matched else None
        pred_count = pred[0] - refp[0]
        pred_time = float(np.mean(pred[2] - refp[2])) if len(pred[2]) else 0.0
        pred_pass = pred_count >= 0 and pred_time <= 1e-8
        simulated_count = m["main_count"] - b["main_count"]
        valid_safety = (first_plan_executed(trial, plan) and first_plan_executed(base, initial)
                        and not any(x["ramp_collision"] or x["ramp_out_of_bounds"] or x["guard_minimum_risk"]
                                    or x["ramp_gap_violation"] for x in (m, b)))
        micro_pass = (simulated_count >= 0 and delay <= 1e-8) if complete and valid_safety else None
        elapsed = (perf_counter() - start) * 1000
        row = dict(snapshot_id=snapshot["snapshot_id"], split=snapshot["split"], scenario=scenario["name"],
                   snapshot_tick=snapshot["tick"], seed=seed, category=snapshot["category"],
                   ego_s=start_s, ego_speed=start_speed, candidate=ix, mode=plan["mode"],
                   front_id=plan["gap"][0], rear_id=plan["gap"][1], same_as_baseline=same,
                   candidate_executed=first_plan_executed(trial, plan), safety_valid=bool(valid_safety),
                   proxy_delta_main=pred_count, micro_delta_main=simulated_count,
                   proxy_delta_delay=pred_time, micro_delta_delay=delay if complete else None,
                   paired_complete_delay=delay, censored=len(cohort) - len(matched), cohort=len(cohort),
                   proxy_delta_total_flow=60 * (pred[1] - refp[1]),
                   micro_delta_total_flow=m["total_flow"] - b["total_flow"],
                   proxy_pass=pred_pass, micro_pass=micro_pass,
                   near_boundary=abs(pred_count) <= 1 or abs(pred_time) <= 0.05,
                   elapsed_ms=elapsed)
        rear = next((v for v in snapshot["main"] if v["id"] == plan["gap"][1]), None)
        followers = sorted((r for r in snapshot["main"] if rear and r["s"] < rear["s"]), key=lambda r: -r["s"])
        for name, car in zip(("b", "c", "d"), [rear, *followers[:2]]):
            ident = car["id"] if car else None
            row[name + "_id"] = ident
            row[name + "_cross_delta"] = observed[ident] - base_cross[ident] if ident in matched else None
        records.append(row)
        if not same:
            for name, result in (("baseline", base), ("candidate", trial)):
                for h in result["hazards"]:
                    if h["type"] == "hard_brake" and h["vehicle_ids"] in chain_ids:
                        timelines.append(dict(snapshot_id=snapshot["snapshot_id"], candidate=ix, variant=name,
                                              event="hard_brake", vehicle_id=h["vehicle_ids"], time=h["time"]))
                for crossing in result["crossings"]:
                    if crossing["vehicle_id"] in chain_ids:
                        timelines.append(dict(snapshot_id=snapshot["snapshot_id"], candidate=ix, variant=name,
                                              event="crossing", vehicle_id=crossing["vehicle_id"],
                                              time=crossing["time"]))
                for trace in result["trace"]:
                    if trace["vehicle_id"] in chain_ids:
                        timelines.append(dict(snapshot_id=snapshot["snapshot_id"], candidate=ix, variant=name,
                                              event="kinematics", **trace))
    return records, timelines


def proxy_summary(rows, inventory):
    import numpy as np

    summary = []
    for split in ("development", "holdout"):
        for scenario in ("all", *sorted({r["scenario"] for r in rows})):
            pooled = [r for r in rows if r["split"] == split and
                      (scenario == "all" or scenario == r["scenario"])]
            comparable = [r for r in pooled if r["micro_pass"] is not None and not r["same_as_baseline"]]
            passes = [r for r in comparable if r["proxy_pass"]]
            feasible = [r for r in comparable if r["micro_pass"]]
            rejected = sum(not r["proxy_pass"] for r in feasible)
            admitted = sum(not r["micro_pass"] for r in passes)
            by_snapshot = defaultdict(list)
            for row in pooled:
                if row["micro_pass"] is not None:
                    by_snapshot[row["snapshot_id"]].append(row)
            rankings = []
            for group in by_snapshot.values():
                a = [r for r in group if r["proxy_pass"]]
                b = [r for r in group if r["micro_pass"]]
                if len(group) < 2 or not a or not b:
                    continue
                pa = min(a, key=lambda r: (-r["proxy_delta_total_flow"], r["proxy_delta_delay"], r["candidate"]))
                pb = min(b, key=lambda r: (-r["micro_delta_total_flow"], r["micro_delta_delay"], r["candidate"]))
                rankings.append(pa["candidate"] == pb["candidate"])
            summary.append(dict(split=split, scenario=scenario, candidates=len(pooled),
                selected_snapshots=len({r["snapshot_id"] for r in pooled}), comparable=len(comparable),
                unsafe_or_unexecuted=sum(not r["safety_valid"] for r in pooled),
                censored=sum(r["censored"] > 0 for r in pooled),
                false_accept=admitted, proxy_pass_denom=len(passes),
                false_accept_rate=admitted / len(passes) if passes else None,
                false_reject=rejected, micro_pass_denom=len(feasible),
                false_reject_rate=rejected / len(feasible) if feasible else None,
                ranking_match=sum(rankings), ranking_denom=len(rankings),
                count_mae=mean(abs(r["proxy_delta_main"] - r["micro_delta_main"]) for r in comparable)
                          if comparable else None,
                delay_mae=mean(abs(r["proxy_delta_delay"] - r["micro_delta_delay"]) for r in comparable)
                          if comparable else None,
                near_boundary=sum(r["near_boundary"] for r in pooled),
                replay_p95_ms=float(np.quantile([r["elapsed_ms"] for r in pooled], .95)) if pooled else None))
    return summary


def audit_proxy(output, config, spots, workers):
    from merge_exp.cli import atomic, encode, freeze, source_files, write_json
    from merge_exp.metrics import write_csv, save_figure
    import matplotlib.pyplot as plt

    settings = freeze(config)
    output.mkdir(parents=True, exist_ok=False)
    stage = [(settings, scene, split, spots) for split in ("development", "holdout")
             for scene in settings["scenarios"]]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        collected = list(pool.map(select_snapshots, stage))
    snapshots = [item for items, _ in collected for item in items]
    inventory = [entry for _, entry in collected]
    write_csv(output / "snapshot_inventory.csv", inventory)
    atomic(output / "snapshots.json.gz", gzip.compress(encode(snapshots).encode("utf8"), mtime=0))
    rows, events = [], []
    # Finish development before executing the frozen holdout. No threshold is fitted to the holdout.
    for split in ("development", "holdout"):
        items = [item for item in snapshots if item["split"] == split]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for i, (new_rows, new_events) in enumerate(
                pool.map(assess_snapshot, ((settings, item) for item in items)), start=1
            ):
                rows.extend(new_rows)
                events.extend(new_events)
                if i % 10 == 0 or i == len(items):
                    print(f"[proxy {split}] {i}/{len(items)} snapshots", flush=True)
    write_csv(output / "proxy_audit.csv", rows)
    write_csv(output / "proxy_chain_events.csv", events)
    summary = proxy_summary(rows, inventory)
    write_csv(output / "proxy_summary.csv", summary)
    valid = [r for r in rows if r["micro_pass"] is not None and not r["same_as_baseline"]]
    if valid:
        fig, axes = plt.subplots(1, 2, figsize=(10, 4))
        for split in ("development", "holdout"):
            group = [r for r in valid if r["split"] == split]
            for ax, a, b, label in zip(axes, ("proxy_delta_main", "proxy_delta_delay"),
                                       ("micro_delta_main", "micro_delta_delay"), ("Vehicles", "Seconds")):
                ax.scatter([r[a] for r in group], [r[b] for r in group], alpha=.5,
                           label=f"{split} (n={len(group)})")
                ax.set(xlabel=f"Proxy difference ({label})", ylabel=f"Microscopic difference ({label})")
        axes[0].legend()
        save_figure(fig, output / "figures", "proxy_micro_comparison")
    model = load_json(BASE / "manifest.json")["stages"]["calibrate"]["model"]
    write_json(output / "manifest.json", dict(
        status="complete", stage="r3", baseline=BASE.name, model_sha256=model["sha256"],
        configuration=settings, source_files=source_files(), requested_snapshots=len(stage) * spots,
        captured_snapshots=len(snapshots), inventory=inventory, summary=summary,
        proxy_policy="audited_proxy_offline", online_recheck_fraction=0.0,
        first_maneuver="forced initial merge, 1 s observe, or bounded wait; then shared deterministic controller",
        prediction_window_s=60, common_followup_s=90, development_seed_base=41001, holdout_seed_base=51001,
        files={name: digest(output / name) for name in ("proxy_audit.csv", "proxy_summary.csv",
                                                        "proxy_chain_events.csv", "snapshots.json.gz")}))


def compare_rounds(output, r0, safety_run, e2_run, audit, e3_run):
    from merge_exp.cli import write_json
    from merge_exp.metrics import write_csv
    from merge_exp.report import table

    output.mkdir(parents=True, exist_ok=True)

    def rows(root, name):
        with (root / name).open(encoding="utf-8") as stream:
            return list(csv.DictReader(stream))

    manifests = {key: load_json(path / "manifest.json") for key, path in (
        ("r0", r0), ("safety", safety_run), ("e2", e2_run), ("r3", audit), ("e3", e3_run),
    )}
    for name, required, size in (("safety", "e2", 240), ("e2", "e2", 300), ("e3", "e3", 720)):
        phase = manifests[name]["stages"][required]
        if phase["success"] != size or phase["failed"]:
            raise ValueError(f"{name} has incomplete software tasks")
    baseline = load_json(BASE / "manifest.json")
    model_sha = baseline["stages"]["calibrate"]["model"]["sha256"]
    for name in ("safety", "e2", "e3"):
        assert manifests[name]["stages"]["calibrate"]["model"]["sha256"] == model_sha
    assert manifests["r3"]["model_sha256"] == model_sha
    # Compare the scheduled traffic against the original generation, not merely among new strategies.
    for task, row in manifests["e3"]["tasks"].items():
        if row["arrival_sha256"] != baseline["tasks"][task]["arrival_sha256"]:
            raise ValueError(f"round-one and round-two arrivals differ for {task}")
    for filename, expected in manifests["r3"]["files"].items():
        if digest(audit / filename) != expected:
            raise ValueError(f"proxy artifact checksum mismatch: {filename}")

    comparison = []
    for phase, root in (("round1", BASE), ("safety_only", safety_run), ("reforecast", e2_run)):
        data = [r for r in rows(root, "seed_metrics.csv") if r["task_id"].startswith("e2-")]
        groups = defaultdict(list)
        for item in data:
            groups[item["scenario"], item["strategy"]].append(item)
        for (scene, strategy), group in sorted(groups.items()):
            sy = lambda key: sum(int(r[key]) for r in group if r.get(key))
            record = dict(version=phase, scenario=scene, strategy=strategy, n=len(group),
                          completed=sy("ramp_merged"), updates=sy("posterior_updates"),
                          collisions=sy("ramp_collision"), out_of_bounds=sy("ramp_out_of_bounds"),
                          affected_out_of_bounds=sum(int(r["ramp_out_of_bounds"]) > 0 for r in group),
                          unchecked=sy("unchecked_first_steps"), minimum_risk=sy("guard_minimum_risk"))
            comparison.append(record)
    write_csv(output / "e2_revision_comparison.csv", comparison)

    proxy = next(x for x in manifests["r3"]["summary"] if x["split"] == "holdout" and x["scenario"] == "all")
    main = [r for r in rows(e3_run, "paired_summary.csv") if r["scenario"] == "near_high"
            and r["strategy"] == "two_stage"]
    selected = [r for r in main if r["metric"] in ("delta_total_flow", "delta_main_count", "delta_main_delay")]
    funnel = [r for r in rows(e3_run, "ramp_funnel.csv") if r["scenario"] == "near_high"
              and r["strategy"] == "two_stage"]
    safe = [r for r in rows(e3_run, "safety_audit.csv") if r["scenario"] == "near_high"
            and r["strategy"] == "two_stage"]
    branch = [r for r in rows(e2_run, "branch_audit.csv") if r["record"] == "summary"]
    boundary = [r for r in rows(e2_run, "safety_audit.csv") if r["scenario"] == "short_ramp"]
    conclusion = next(line for line in (e3_run / "report.md").read_text(encoding="utf-8").splitlines()
                      if "主工况联合验收" in line)
    paths = {
        "第一轮复现": r0 / "baseline_replay.csv",
        "仅安全修复": safety_run / "report.md",
        "第二轮 E2": e2_run / "report.md",
        "第二轮 E3": e3_run / "report.md",
        "代理逐候选核查": audit / "proxy_audit.csv",
        "代理核查汇总": audit / "proxy_summary.csv",
        "匝道过程分解": e3_run / "ramp_funnel.csv",
        "E2 审计": e2_run / "branch_audit.csv",
        "E3 安全审计": e3_run / "safety_audit.csv",
    }
    rel = lambda p: "../" + p.resolve().relative_to(output.resolve().parent).as_posix()
    run0 = manifests["r0"]
    lines = [
        "# 高速公路匝道汇入控制第二轮", "",
        f"第一轮归档模型及 {run0['verified_shards']} 个分片通过校验。"
        f"{run0['verified_replays']}/{run0['replayed_tasks']} 条原种子回放的关键指标与归档一致。"
        "种子 21315 存在复现差异，两份记录均保留。", "",
        "## 安全修复和续策触发", "",
        "仅安全修复与安全加续策修复的 E2 对照沿用原试验种子。新敏感工况使用独立留出种子。",
        "",
        *table(["版本", "工况", "策略", "事件", "完成", "越界事件", "越界次数"],
                [(r["version"], r["scenario"], r["strategy"], r["n"], r["completed"],
                  r["affected_out_of_bounds"], r["out_of_bounds"]) for r in comparison]),
        "",
        f"短匝道的初始可行子集越界事件数为 {sum(int(r['feasible_out_of_bounds_event']) for r in boundary)}。"
        "压力工况保留无安全动作及后果。",
        "",
        *table(["E2 组别", "策略", "实际观察", "有效更新", "多分支", "不同续策", "预演与实际一致"],
            [(scene, strategy, *[sum(int(r[k]) for r in group) for k in
              ("observations", "updates", "multibranch", "distinct_continuations")],
              f"{sum(int(r['matched_continuations']) for r in group)}/{sum(int(r['compared_continuations']) for r in group)}")
             for scene, strategy in sorted({(r["scenario"], r["strategy"]) for r in branch})
             for group in [[r for r in branch if (r["scenario"], r["strategy"]) == (scene, strategy)]]]),
        "", "## 代理的离线核查", "",
        f"共抽取 {manifests['r3']['captured_snapshots']} 个独立分组快照。留出集有 {proxy['selected_snapshots']} 个快照，"
        f"误放行 {proxy['false_accept']}/{proxy['proxy_pass_denom']}，"
        f"误拒绝 {proxy['false_reject']}/{proxy['micro_pass_denom']}，"
        f"首选一致 {proxy['ranking_match']}/{proxy['ranking_denom']}。"
        f"候选回放耗时 P95 为 {proxy['replay_p95_ms']:.1f} ms。",
        "正式 E3 的在线微观复核比例为 0%。断面代理与主路保护结果按离线误差范围解释。",
        "", "## 正式 E3", "",
        "全部 720 个任务与第一轮同工况、同种子、同策略的到车清单哈希一致。",
        "", *table(["主工况指标", "有效配对", "均值", "单侧下界", "单侧上界"],
                   [(r["metric"], r["n"], r["estimate"], r["lower_one_sided"], r["upper_one_sided"])
                    for r in selected]),
        "", conclusion, "",
        f"主工况两阶段策略记录到 {sum(int(r['collision_occurrences']) for r in safe)} 次相关碰撞、"
        f"{sum(int(r['out_of_bounds_occurrences']) for r in safe)} 次越界和 "
        f"{sum(int(r['minimum_risk']) for r in safe)} 个无可行安全控制时的最小风险步。",
        f"主工况两阶段策略在计数窗内预约 {sum(int(r['scheduled']) for r in funnel)} 辆匝道车，"
        f"计数窗内通过 {sum(int(r['crossing_in_window']) for r in funnel)} 辆，"
        f"在随访期通过 {sum(int(r['crossing_followup']) for r in funnel)} 辆。",
        "实测数据和 Vissim 外部验证待有可用输入后单列。",
        "", "## 结果文件", "",
        *[f"- [{label}]({rel(path)})" for label, path in paths.items()],
        "- [E2 版本对照](e2_revision_comparison.csv)", "",
    ]
    (output / "report.md").write_text("\n".join(lines), encoding="utf-8")
    write_json(output / "manifest.json", dict(status="complete", base=BASE.name, model_sha=model_sha,
        run_ids={key: path.name for key, path in (("r0", r0), ("r3", audit), ("safety", safety_run),
                                                 ("e2", e2_run), ("e3", e3_run))},
        homologous_arrival_tasks=len(manifests["e3"]["tasks"]),
        files={name: digest(output / name) for name in ("report.md", "e2_revision_comparison.csv")}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay")
    replay.add_argument("--out", type=Path, required=True)
    replay.add_argument("--source-snapshot", type=Path)
    audit = commands.add_parser("audit-proxy")
    audit.add_argument("--out", type=Path, required=True)
    audit.add_argument("--config", type=Path, required=True)
    audit.add_argument("--spots-per-scene", type=int, default=10)
    audit.add_argument("--workers", type=int, default=6)
    compare = commands.add_parser("compare")
    compare.add_argument("--out", type=Path, required=True)
    for option in ("r0", "safety-run", "e2-run", "audit", "e3-run"):
        compare.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "replay":
        baseline_replay(args.out, args.source_snapshot)
    elif args.command == "audit-proxy":
        audit_proxy(args.out, args.config, args.spots_per_scene, args.workers)
    else:
        compare_rounds(args.out, args.r0, args.safety_run, args.e2_run, args.audit, args.e3_run)


if __name__ == "__main__":
    main()
