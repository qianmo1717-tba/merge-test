"""Third-round baseline replay and decision diagnostics."""

import argparse
import csv
import gzip
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUND2 = ROOT / "runs/round2-e3-formal"
T0_CASES = (("near_high", 20004), ("near_high", 20006), ("near_high", 20020),
            ("near_high", 20023), ("low_low", 20008))


def read_json(p):
    return json.loads(p.read_text(encoding="utf-8"))


def sha(p):
    with p.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def gunzip(p):
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def baseline_replay_one(args):
    source, scene_name, seed = args
    sys.path.insert(0, str(source / "src"))
    import numpy as np
    import yaml
    from merge_exp.cli import load_model
    from merge_exp.driver import LENGTH
    from merge_exp.game import DURATIONS, Gap, constant_forecast, gaps, matching_accel
    from merge_exp.planner import margins, merge_window, projected_ego, time_axis
    from merge_exp.sim import Controller, simulate

    cfg = yaml.safe_load((ROUND2 / "frozen_config.yaml").read_text(encoding="utf-8"))
    scene = next(s for s in cfg["scenarios"] if s["name"] == scene_name)
    model = load_model(ROUND2)
    run = f"e3-{scene_name}-{seed}-two_stage"
    old = gunzip(ROUND2 / "shards" / (run + ".json.gz"))
    old_funnels = {x["vehicle_id"]: x for x in old["vehicles"] if x["source"] == "R"}
    chosen = sorted((r for r in old_funnels.values() if r["admitted"] is not None),
                    key=lambda r: -max(0, min(720, r["merged"] or 1020) - max(120, r["admitted"])))[:2]
    quick = next((r for r in old_funnels.values() if r["merged"] and r["merged"] - r["admitted"] < 5), None)
    if quick:
        chosen.append(quick)
    names = {r["vehicle_id"] for r in chosen}
    rows, trial = [], []
    seen = set()
    original = Controller.calculate
    dt = cfg["dt_sim"]
    times = time_axis(dt, 4.8)
    dt_ticks = round(cfg["dt_control"] / dt)

    def check(self, view):
        e = view.ego
        tick = view.tick
        if e.id in names and tick % dt_ticks == 0:
            elapsed = tick * dt - old_funnels[e.id]["admitted"]
            if e.id not in seen or (elapsed < 18 and tick % 10 == 0) or tick % 30 == 0:
                seen.add(e.id)
                original_keys = {x.key for x in gaps(view)}
                cars = sorted(view.main, key=lambda v: (-v.s, v.id))
                candidates = [Gap(cars[i - 1] if i else None,
                                  cars[i] if i < len(cars) else None,
                                  cars[i + 1] if i + 1 < len(cars) else None)
                              for i in range(len(cars) + 1)]
                expanded_good, original_good = 0, 0
                counts = dict(tail=0, front=0, rear=0, feasible=0)
                best_rear = -float("inf")
                for g in candidates:
                    fstate, bstate = constant_forecast(g, times)
                    for a in dict.fromkeys((matching_accel(e, g), 0.0, -1.5, -2.8)):
                        ps, pv, _, _ = projected_ego(e, a, dt, len(times))
                        for d in DURATIONS:
                            lane, _, until, complete = merge_window(dt, float(times[-1]), 0, d)
                            if not complete or np.max(ps[until]) + LENGTH / 2 > view.road.ramp_end + 1e-7:
                                counts["tail"] += 1
                                continue
                            f, b = margins(ps[lane], pv[lane],
                                           tuple(x[lane] for x in fstate) if fstate else None,
                                           tuple(x[lane] for x in bstate) if bstate else None, view.road)
                            front, rear = float(np.min(f)), float(np.min(b))
                            category = "front" if front < 0 else "rear" if rear < 0 else "feasible"
                            counts[category] += 1
                            if front >= 0:
                                best_rear = max(best_rear, rear)
                            if category == "feasible":
                                expanded_good += 1
                                original_good += int(g.key in original_keys)
                            if g.key in original_keys:
                                trial.append(dict(task=run, ego_id=e.id, tick=tick, front_id=g.key[0],
                                                  rear_id=g.key[1], elapsed_s=tick * dt, accel=a,
                                                  ego_s=e.s, ego_v=e.v, expected_s=float(ps[round(d / dt)-1]),
                                                  expected_v=float(pv[round(d / dt)-1]), duration=d,
                                                  front_margin=front, rear_margin=rear, reason=category))
                rows.append(dict(task=run, ego_id=e.id, tick=tick, time=tick * dt, x=e.s, speed=e.v,
                                 rear_margin=best_rear if np.isfinite(best_rear) else None,
                                 remaining=view.road.ramp_end - LENGTH / 2 - e.s,
                                 original_feasible=original_good, expanded_feasible=expanded_good, **counts))
        return original(self, view)

    Controller.calculate = check
    try:
        new = simulate(cfg, scene, seed, "two_stage", model)
    finally:
        Controller.calculate = original
    comparison_keys = ("main_count", "ramp_count", "ramp_merged", "ramp_collision", "ramp_out_of_bounds")
    confirmations = dict(task_id=run, metrics_match=all(old["metrics"][k] == new["metrics"][k] for k in comparison_keys),
                         crossing_ids_equal=[x["vehicle_id"] for x in old["crossings"]]
                                            == [x["vehicle_id"] for x in new["crossings"]],
                         n_states=len(rows), source_verified=True)
    queue = []
    for r in sorted(old_funnels.values(), key=lambda item: item["scheduled"]):
        pre = sum(v["scheduled"] <= r["scheduled"] and
                  (v["admitted"] is None or v["admitted"] > r["scheduled"]) for v in old_funnels.values())
        queue.append(dict(task=run, entrance_queue_at_appointment=pre, **r))
    return confirmations, rows, trial, queue


def run_t0(output, source_snapshot=None, cases=T0_CASES):
    from merge_exp.cli import write_json
    from merge_exp.metrics import save_figure, write_csv
    import matplotlib.pyplot as plt

    old = read_json(ROUND2 / "manifest.json")
    review = ROOT / "runs/round2-review/manifest.json"
    proxy = ROOT / "runs/round2-r3-extended/manifest.json"
    original_model = ROUND2 / old["stages"]["calibrate"]["model"]["path"]
    if sha(original_model) != old["stages"]["calibrate"]["model"]["sha256"]:
        raise RuntimeError("round-two model hash mismatch")
    output.mkdir(parents=True, exist_ok=False)
    source = output.resolve() / "source"
    version = source_snapshot.resolve() if source_snapshot else ROOT
    for rel, expected in old["source_files"].items():
        path = version / rel
        if sha(path) != expected:
            raise RuntimeError(f"source changed before T0 archive: {rel}")
        target = source / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    for value in old["tasks"].values():
        if sha(ROUND2 / value["path"]) != value["sha256"]:
            raise RuntimeError(f"bad round-two shard: {value['path']}")
    write_json(output / "manifest.json", dict(status="source_archived", baseline=ROUND2.name,
               source_hash=old["source_sha256"], baseline_manifest=sha(ROUND2 / "manifest.json"),
               model_sha=sha(original_model), verified_shards=len(old["tasks"]),
               review_sha=sha(review), proxy_sha=sha(proxy)))
    with ProcessPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(baseline_replay_one, [(source, name, seed) for name, seed in cases]))
    checks, states, trials, queue = zip(*results)
    write_csv(output / "head_blocking.csv", (row for group in states for row in group))
    write_csv(output / "gap_failure.csv", (row for group in trials for row in group))
    write_csv(output / "ramp_arrival_queue.csv", (row for group in queue for row in group))
    write_csv(output / "compatibility.csv", checks)
    summarize_t0(output)
    fig, axes = plt.subplots(2, 1, figsize=(9, 6.3), sharex=True)
    for group in states:
        head = group[0]["ego_id"] if group else None
        selected = [q for q in group if q["ego_id"] == head]
        if not selected:
            continue
        label = selected[0]["task"].replace("e3-", "").replace("-two_stage", "") + " " + head
        axes[0].plot([q["time"] for q in selected], [q["x"] for q in selected], label=label)
        axes[1].plot([q["time"] for q in selected], [q["speed"] for q in selected], label=label)
    axes[0].set_ylabel("Ramp position (m)")
    axes[0].legend(fontsize=7)
    axes[1].set(xlabel="Simulation time (s)", ylabel="Speed (m/s)")
    save_figure(fig, output / "figures", "baseline_head_trajectory")
    m = read_json(output / "manifest.json")
    m.update(status="complete", checks=list(checks),
             source_files=old["source_files"], scope="original second-round E3 state and strategy replay")
    write_json(output / "manifest.json", m)


def summarize_t0(path):
    from collections import defaultdict

    from merge_exp.metrics import write_csv

    def read(name):
        with (path / name).open(encoding="utf8") as stream:
            return list(csv.DictReader(stream))

    trace = defaultdict(list)
    for row in read("head_blocking.csv"):
        trace[row["task"], row["ego_id"]].append(row)
    queue = {(r["task"], r["vehicle_id"]): r for r in read("ramp_arrival_queue.csv")}
    rows = []
    for (task, ego), frames in sorted(trace.items()):
        record = queue[task, ego]
        first_good = next((q for q in frames if int(q["expanded_feasible"])), None)
        first_lost = next((q for i, q in enumerate(frames[:-2]) if first_good and
                           float(q["time"]) > float(first_good["time"]) and
                           not any(int(p["expanded_feasible"]) for p in frames[i:i + 3])), None)
        # Zero means the sampled search never showed a future recoverable period, not continuous proof.
        terminal = [q for q in frames if float(q["x"]) >= 540 and float(q["speed"]) <= 0.25]
        close = float(record["merged"]) if record["merged"] else 1020.0
        duration = max(0, min(720, close) - max(120, float(record["admitted"])))
        rows.append(dict(task=task, ego_id=ego, admitted=record["admitted"],
                         merge_start=record["merge_start"], merged=record["merged"], crossing=record["crossing"],
                         head_window_s=duration, admission_position_m=frames[0]["x"],
                         admission_speed_mps=frames[0]["speed"],
                         observed_feasible_time_s=first_good["time"] if first_good else None,
                         first_three_sample_loss_s=first_lost["time"] if first_lost else None,
                         observed_terminal_stop_s=terminal[0]["time"] if terminal else None,
                         observed_terminal_stop_x_m=terminal[0]["x"] if terminal else None,
                         extended_candidates_front_failures_at_loss=first_lost["front"] if first_lost else None,
                         extended_candidates_rear_failures_at_loss=first_lost["rear"] if first_lost else None,
                         extended_candidates_tail_failures_at_loss=first_lost["tail"] if first_lost else None))
    write_csv(path / "first_gap_loss.csv", rows)


def proxy_pair(args):
    from time import perf_counter

    import numpy as np
    from round2_diagnostics import assess_snapshot, proxy_prediction
    from merge_exp.cli import load_model

    settings, snapshot = args
    rows, events = assess_snapshot((settings, snapshot))
    model = load_model(ROUND2)
    chain = dict(settings, delay_proxy_mode="chain")
    ref = proxy_prediction(snapshot, chain, snapshot["base"], model)
    group = sorted([r for r in snapshot["main"] if r["s"] < settings["road"]["section"]],
                   key=lambda r: (-r["s"], r["id"]))
    main_index = {r["id"]: i for i, r in enumerate(r for r in group if r["source"] == "M")}
    for row, planned in zip(rows, snapshot["candidates"]):
        start = perf_counter()
        estimate = proxy_prediction(snapshot, chain, planned, model)
        row["chain_runtime_ms"] = (perf_counter() - start) * 1000
        row["chain_count"] = estimate[0] - ref[0]
        made = estimate[2] - ref[2]
        row["chain_delay"] = float(np.mean(made)) if len(made) else 0.0
        row["chain_total_flow"] = 60 * (estimate[1] - ref[1])
        row["chain_pass"] = row["chain_count"] >= 0 and row["chain_delay"] <= 1e-8
        for key in ("b", "c", "d"):
            idx = main_index.get(row.get(key + "_id"))
            row["chain_cross_delta_" + key] = made[idx].item() if idx is not None else None
    return rows, events


def estimates(rows, margin):
    import numpy as np
    from statistics import mean

    summary = []
    for split in ("development", "holdout"):
        for scene in ("all", *sorted({row["scenario"] for row in rows})):
            pool = [r for r in rows if r["split"] == split and (scene == "all" or r["scenario"] == scene)]
            comparable = [r for r in pool if not r["same_as_baseline"] and r["micro_pass"] is not None]
            for mode in ("legacy", "chain", "calibrated"):
                timings = [r["chain_runtime_ms"] for r in pool if not r["same_as_baseline"]]
                raw = "proxy" if mode == "legacy" else "chain"
                time_key = "proxy_delta_delay" if raw == "proxy" else "chain_delay"
                flow_key = "proxy_delta_total_flow" if raw == "proxy" else "chain_total_flow"
                count_key = "proxy_delta_main" if raw == "proxy" else "chain_count"

                def rule(row):
                    if row[count_key] < 0 or row[time_key] > 1e-8:
                        return "reject"
                    if mode == "calibrated" and row[time_key] + margin > 1e-8:
                        return "abstain"
                    return "pass"

                accept = [r for r in comparable if rule(r) == "pass"]
                real_pass = [r for r in comparable if r["micro_pass"]]
                false_reject = sum(rule(r) == "reject" for r in real_pass)
                candidates = {r["snapshot_id"] for r in pool}
                rankings = []
                for k in candidates:
                    matched = [r for r in pool if r["snapshot_id"] == k and r["micro_pass"] is not None]
                    pred = [r for r in matched if rule(r) == "pass"]
                    actual = [r for r in matched if r["micro_pass"]]
                    if len(matched) < 2 or not actual or not pred:
                        continue
                    expected = min(pred, key=lambda r: (-r[flow_key], r[time_key], r["candidate"]))
                    observed = min(actual, key=lambda r: (-r["micro_delta_total_flow"], r["micro_delta_delay"],
                                                          r["candidate"]))
                    rankings.append(expected["candidate"] == observed["candidate"])
                summary.append(dict(split=split, scenario=scene, mode=mode, snapshots=len(candidates),
                    candidates=len(pool), comparable=len(comparable), safe_execution=sum(r["safety_valid"] for r in pool),
                    censored=sum(r["censored"] > 0 for r in pool),
                    abstain_all=sum(rule(r) == "abstain" for r in pool),
                    abstain_comparable=sum(rule(r) == "abstain" for r in comparable),
                    false_accept=sum(not r["micro_pass"] for r in accept), accepted_comparable=len(accept),
                    false_reject=false_reject, actually_admissible=len(real_pass), rank_agree=sum(rankings),
                    rank_denom=len(rankings),
                    delay_mae=mean(abs(r[time_key] - r["micro_delta_delay"]) for r in comparable)
                              if comparable else None,
                    count_mae=mean(abs(r[count_key] - r["micro_delta_main"]) for r in comparable)
                              if comparable else None,
                    chain_prediction_p95_ms=float(np.quantile(timings, .95)) if timings else None,
                    replay_p95_ms=float(np.quantile([r["elapsed_ms"] for r in pool], .95)) if pool else None))
    return summary


def audit_proxy(output, config, workers):
    import matplotlib.pyplot as plt
    import numpy as np
    from round2_diagnostics import select_snapshots

    from merge_exp.cli import atomic, encode, freeze, source_files, write_json
    from merge_exp.metrics import save_figure, write_csv

    base = freeze(config)
    settings = dict(base, upstream_gap_search=False, ramp_admission_limit=1, delay_proxy_mode="legacy",
                    proxy_development_seed=61001, proxy_holdout_seed=63001)
    output.mkdir(parents=True, exist_ok=False)
    work = [(settings, scene, split, 10) for split in ("development", "holdout") for scene in settings["scenarios"]]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        selected = list(pool.map(select_snapshots, work))
    inventory = [s for _, s in selected]
    snapshots = [q for rows, _ in selected for q in rows]
    write_csv(output / "snapshot_inventory.csv", inventory)
    atomic(output / "snapshots.json.gz", gzip.compress(encode(snapshots).encode("utf8"), mtime=0))
    records, events = [], []
    margin = None
    for split in ("development", "holdout"):
        cohort = [q for q in snapshots if q["split"] == split]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for i, (rows, detail) in enumerate(pool.map(proxy_pair, ((settings, q) for q in cohort)), 1):
                records.extend(rows)
                events.extend(detail)
                if i % 10 == 0 or i == len(cohort):
                    print(f"[T3 {split}] {i}/{len(cohort)} snapshots", flush=True)
        if split == "development":
            residual = [r["micro_delta_delay"] - r["chain_delay"] for r in records
                        if not r["same_as_baseline"] and r["micro_pass"] is not None]
            margin = max(0.0, float(np.quantile(residual, .95, method="higher"))) if residual else 0.0
            write_json(output / "frozen_proxy_rule.json", dict(
                residual_count=len(residual), residual_quantile=.95, delay_guard_s=margin,
                minimum_comparable_development=20, minimum_holdout_pass=8,
                control_budget_ms=200, development_seeds=list(range(61001, 61013)),
                holdout_seeds=list(range(63001, 63013)), maximum_available_snapshots=120,
                comparison="legacy and IDM chain, then chain with a one-sided development residual guard"))
    for r in records:
        r["calibrated_upper_delay_s"] = r["chain_delay"] + margin
        r["calibrated_decision"] = ("reject" if r["chain_count"] < 0 or r["chain_delay"] > 1e-8
                                    else "abstain" if r["calibrated_upper_delay_s"] > 1e-8 else "pass")
    summary = estimates(records, margin)
    core = {(r["split"], r["mode"]): r for r in summary if r["scenario"] == "all"}
    old, candidate = core["holdout", "legacy"], core["holdout", "calibrated"]
    eligible = (len(residual) >= 20 and candidate["accepted_comparable"] >= 8
                and candidate["false_accept"] < old["false_accept"]
                and candidate["chain_prediction_p95_ms"] <= 200)
    write_csv(output / "proxy_audit.csv", records)
    write_csv(output / "proxy_summary.csv", summary)
    write_csv(output / "proxy_chain_events.csv", events)
    fig, ax = plt.subplots(figsize=(7.2, 4.6))
    truth = [r for r in records if r["split"] == "holdout" and not r["same_as_baseline"]
             and r["micro_pass"] is not None]
    for field, label in (("proxy_delta_delay", "Legacy"), ("chain_delay", "IDM chain")):
        ax.scatter([r[field] for r in truth], [r["micro_delta_delay"] for r in truth], alpha=.55, label=label)
    ax.axhline(0, color="gray", lw=.6)
    ax.axvline(0, color="gray", lw=.6)
    ax.set(xlabel="Predicted mainline delay difference (s)", ylabel="Microscopic delay difference (s)",
           title=f"Holdout comparison, n={len(truth)}")
    ax.legend()
    save_figure(fig, output / "figures", "proxy_delay_error")
    write_json(output / "manifest.json", dict(status="complete", source_files=source_files(),
               config=settings, selected=len(snapshots), inventory=inventory, summary=summary,
               eligible_for_online_extension=bool(eligible),
               formal_primary_proxy="legacy", online_micro_recheck_fraction=0.0,
               audited_files={name: sha(output / name) for name in ("proxy_audit.csv", "proxy_summary.csv",
                                                                    "frozen_proxy_rule.json", "snapshots.json.gz")}))


def replay_posterior(out, audit, config):
    from merge_exp.belief import Beliefs
    from merge_exp.cli import freeze, load_model, write_json
    from merge_exp.driver import ObservableState, Road, Vehicle
    from merge_exp.game import decide
    from merge_exp.metrics import write_csv
    from merge_exp.sim import random_stream
    from merge_exp.upstream import search

    settings = freeze(config)
    model = load_model(ROUND2)
    snapshots = gunzip(audit / "snapshots.json.gz")
    roads = Road(**settings["road"])
    rows = []
    for q in snapshots:
        snapshot_id = q["snapshot_id"]
        view = ObservableState(q["tick"], roads, Vehicle(**q["ego"]),
                               tuple(Vehicle(**v) for v in q["main"]), q["scenario"].get("supply"),
                               q["estimated_main_rate"], q["outlet_wait"])
        belief = Beliefs(settings["angle_step"])
        _, candidates, immediate, _ = search(view, settings["dt_sim"], settings["upstream_preview_s"],
            settings["upstream_spacing_s"], settings["upstream_reserve_m"], settings["upstream_hold_s"])
        extra = {}
        for choice in immediate:
            extra.setdefault(choice.gap.key, []).append(choice.acceleration)
        judged = {}
        for mode in ("branch", "frozen"):
            rand = random_stream(snapshot_id, "same-posterior-counterfactual")
            selected, audit_options = decide(view, belief, model, settings["dt_sim"],
                settings["samples_per_response"], rand, "two_stage", True, None, True,
                mode, candidates, extra)
            judged[mode] = selected, {(*o.gap.key, o.accel): o.policy for o in audit_options if o.policy}
        a, b = (judged[mode] for mode in ("branch", "frozen"))
        assert not belief.masses
        common = a[1].keys() & b[1].keys()
        for key in sorted(common):
            for label in a[1][key].keys() & b[1][key].keys():
                actual, fixed = a[1][key][label], b[1][key][label]
                rows.append(dict(snapshot_id=snapshot_id, scenario=q["scenario"], candidate=key, bin=label,
                                 policy=actual["key"], frozen_policy=fixed["key"], gap=actual["gap"],
                                 frozen_gap=fixed["gap"], p_y=actual["continuation_p_y"],
                                 frozen_p_y=fixed["continuation_p_y"],
                                 selected_mode=a[0].mode, frozen_selected_mode=b[0].mode))
        if not common:
            rows.append(dict(snapshot_id=snapshot_id, scenario=q["scenario"], candidate=None, bin=None,
                             selected_mode=a[0].mode, frozen_selected_mode=b[0].mode,
                             branch_candidates=len(a[1]), frozen_candidates=len(b[1])))
    out.mkdir(parents=True, exist_ok=False)
    write_csv(out / "paired_branch_states.csv", rows)
    valid = [r for r in rows if r["candidate"]]
    write_json(out / "manifest.json", dict(status="complete", snapshots=len(snapshots),
               matched_branch_options=len(valid),
               continuation_changes=sum((r["policy"], r["gap"]) != (r["frozen_policy"], r["frozen_gap"]) for r in valid),
               changed_probabilities=sum(r["p_y"] is not None and r["frozen_p_y"] is not None and
                                         abs(r["p_y"] - r["frozen_p_y"]) > 1e-10 for r in valid),
               prior="shared uniform on frozen angle grid", input_sha=sha(audit / "snapshots.json.gz"),
               no_real_belief_write=True))


def short_ramp(out, config):
    from collections import Counter

    from merge_exp.cli import freeze, load_model, write_json
    from merge_exp.metrics import write_csv
    from merge_exp.sim import simulate

    s = freeze(config)
    model = load_model(ROUND2)
    original = ROOT / "runs/round2-e2-20261210T073929272348Z"
    first = ROOT / "runs/full-20261210T060450381152Z"
    scene = dict(name="short_ramp", main_rate=0, ramp_rate=0)
    rows, events = [], []
    for seed in range(21301, 21331):
        key = f"e2-short_ramp-{seed}-two_stage.json.gz"
        archived = gunzip(original / "shards" / key)["metrics"]
        old = gunzip(first / "shards" / key)["metrics"]
        for arm in ("p0", "p1"):
            got = simulate(s, scene, seed, arm, model, "short_ramp")
            m = got["metrics"]
            causes = Counter(q.get("feasibility") for q in got["decisions"]
                             if q["reason"] == "guard_no_safe_action")
            rows.append(dict(seed=seed, strategy=arm, initial_feasible=m["initially_feasible"],
                             initial_infeasible=m["initially_infeasible"], initial_unresolved=m["unresolved"],
                             lost_feasibility=causes["lost_feasibility"], collisions=m["ramp_collision"],
                             boundary_violations=m["ramp_out_of_bounds"], completed=m["ramp_merged"],
                             guard_minimum_risk=m["guard_minimum_risk"],
                             round2_boundary=archived["ramp_out_of_bounds"],
                             round1_boundary=old["ramp_out_of_bounds"]))
            if seed == 21315 or m["ramp_out_of_bounds"]:
                for e in got["decisions"]:
                    if e["reason"] in ("initial_feasibility", "guard_no_safe_action", "merged"):
                        events.append(dict(e, seed=seed, strategy=arm))
    out.mkdir(parents=True, exist_ok=False)
    write_csv(out / "short_ramp_safety.csv", rows)
    write_csv(out / "short_ramp_events.csv", events)
    write_json(out / "manifest.json", dict(status="complete", tasks=len(rows), model_sha=sha(ROUND2 / "models/calibrated.pkl"),
             config_sha=sha(config), special_seed_evidence=[r for r in rows if r["seed"] == 21315],
             round_one_source_reproduction_note="The archived 21315 boundary event was absent in the round-two R0 source replay."))


def write_review(out, old, dev, main, admission, confirm, proxy, posterior):
    import matplotlib.pyplot as plt

    from merge_exp.cli import write_json
    from merge_exp.metrics import save_figure, write_csv
    from merge_exp.report import display, table

    def csv_rows(path):
        with path.open(encoding="utf8") as stream:
            return list(csv.DictReader(stream))

    runs = dict(T0=old, T1=dev, T2=admission, T3=proxy, posterior=posterior, T4=main, confirmation=confirm)
    evidence = {name: read_json(folder / "manifest.json") for name, folder in runs.items()}
    if not all(q["metrics_match"] and q["crossing_ids_equal"] for q in evidence["T0"]["checks"]):
        raise ValueError("round-two reproduction mismatch")
    pinned = read_json(ROUND2 / "manifest.json")
    model = pinned["stages"]["calibrate"]["model"]["sha256"]
    exact_arrivals = 0
    for name, expected in (("T1", 60), ("T2", 120), ("T4", 726), ("confirmation", 120)):
        m = evidence[name]
        if m["stages"]["calibrate"]["model"]["sha256"] != model or m["stages"]["e3"]["success"] != expected:
            raise ValueError(f"incomplete or incompatible formal arm: {name}")
        for task, shard in m["tasks"].items():
            if shard["status"] != "success" or sha(runs[name] / shard["path"]) != shard["sha256"]:
                raise ValueError(f"invalid shard: {task}")
            if name in ("T2", "T4"):
                stem = task.rsplit("-", 1)[0]
                original = pinned["tasks"][stem + "-two_stage"]
                if shard["arrival_sha256"] != original["arrival_sha256"]:
                    raise ValueError(f"round-two/round-three arrival mismatch: {task}")
                exact_arrivals += 1
    old_ids = set(pinned["seeds"])
    for name in ("T0", "T1", "T2", "T4"):
        old_ids.update(evidence[name].get("seeds", ()))
    if set(evidence["confirmation"]["seeds"]) & old_ids:
        raise ValueError("overlapping confirmation seeds")
    for name, expected in evidence["T3"]["audited_files"].items():
        if sha(proxy / name) != expected:
            raise ValueError(f"invalid proxy artifact: {name}")
    primary = {name: read_json(runs[name] / "joint_assessment.json") for name in ("T4", "confirmation")}
    group = {}
    for name in ("T1", "T2", "T4", "confirmation"):
        group[name] = [m for m in csv_rows(runs[name] / "seed_metrics.csv") if m["scenario"] == "near_high"]
    holdout = [q for q in evidence["T3"]["summary"] if q["split"] == "holdout" and q["scenario"] == "all"]
    effect = [m for m in csv_rows(admission / "admission_effect.csv") if m["scenario"] == "near_high"]
    post = evidence["posterior"]
    short_path = out.parent / "round3-short-ramp"
    short_rows = (csv_rows(short_path / "short_ramp_safety.csv")
                  if (short_path / "short_ramp_safety.csv").is_file() else [])
    compatibility = []
    for arm, legacy in (("p0", "two_stage"), ("p3", "deterministic")):
        for seed in range(20001, 20031):
            stem = f"e3-near_high-{seed}-"
            archived = gunzip(ROUND2 / pinned["tasks"][stem + legacy]["path"])
            replayed = gunzip(main / evidence["T4"]["tasks"][stem + arm]["path"])
            ref = {r["vehicle_id"]: r for r in archived["vehicles"] if r["source"] == "R"}
            trial = {r["vehicle_id"]: r for r in replayed["vehicles"] if r["source"] == "R"}
            if ref.keys() != trial.keys():
                raise ValueError(f"ramp IDs differ for {seed} {arm}")
            statuses = {}
            for key in ("admitted", "merged", "crossing"):
                statuses["different_" + key + "_time"] = sum(
                    (a[key] is None) != (trial[ident][key] is None)
                    or (a[key] is not None and trial[ident][key] is not None
                        and abs(a[key] - trial[ident][key]) > 1e-6)
                    for ident, a in ref.items())
            counts = {f"delta_{k}": replayed["metrics"][k] - archived["metrics"][k] for k in
                      ("ramp_count", "main_count", "ramp_merged", "ramp_gap_violation")}
            compatibility.append(dict(seed=seed, arm=arm, **statuses, **counts,
                                      counts_match=not any(counts.values())))
    metrics_matches = {arm: sum(x["counts_match"] for x in compatibility if x["arm"] == arm)
                       for arm in ("p0", "p3")}
    out.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 高速公路匝道汇入控制第三轮总报告", "",
        f"T0 的 {len(evidence['T0']['checks'])} 个冻结基准复演均与第二轮关键指标、过车 ID 顺序一致。"
        f"{exact_arrivals} 个旧种子第三轮对照任务的到车清单与第二轮相应工况逐项一致。",
        f"旧工况共 {primary['T4']['archive_donors']} 个非主工况 P0/P3 档案对照分片。"
        "主工况四组、新种子四组和双车准入组均执行了仿真。",
        f"主工况 P0 和 P3 的关键计数与基准分别有 {metrics_matches['p0']}/30、{metrics_matches['p3']}/30 "
        "个种子一致。个别种子的轨迹时刻和计数差异保留在兼容对照表中，统计使用本轮重跑分片。",
        "正式旧工况按原样配对。新种子确认组未进入控制开发或断面代理校准。",
        "", "## 上游选隙与准入对照", "",
        "P0 为第二轮两阶段，P1 和 P2 分别为上游两阶段、单阶段，P3 为确定性基线。"
        "A2 仅允许第二辆车按匝道真实前车跟驰，队首独占汇入控制。", "",
        *table(["试验", "策略", "任务数", "窗内匝道过线", "预约 cohort 入网", "预约 cohort 过线",
                "末端低速秒数", "上游低速秒数", "相关碰撞", "越界", "净距违规", "最小风险步"],
               [(stage, arm, len(arms), *[
                   ("–" if not any(q.get(k) for q in arms) else display(sum(float(q.get(k) or 0) for q in arms), 1))
                   if k.endswith("_s")
                   else sum(int(float(q.get(k) or 0)) for q in arms)
                   for k in ("ramp_count", "ramp_window_admitted", "ramp_window_crossed",
                             "terminal_stop_window_s", "upstream_stop_window_s", "ramp_collision", "ramp_out_of_bounds",
                             "ramp_gap_violation", "guard_minimum_risk")])
                for stage, h in group.items() for arm in sorted({m["strategy"] for m in h})
                for arms in [[m for m in h if m["strategy"] == arm]]]),
        "", "双车准入效应以 30 个旧种子的 2×2 表区分策略和环境变化。", "",
        *table(["对照", "指标", "有效配对", "估计", "95% 下界", "95% 上界"],
               [(i["contrast"], i["metric"], i["n"], i["estimate"], i["lower"], i["upper"])
                for i in effect if i["metric"] in ("ramp_count", "ramp_window_admitted", "second_ramp_window_s",
                                                   "terminal_stop_window_s", "upstream_stop_window_s")]),
        "", "## 后验复演与延误代理", "",
        f"同状态后验消融覆盖 {post['snapshots']} 个快照，{post['matched_branch_options']} 个匹配的候选分支。"
        f"有 {post['changed_probabilities']} 个分支的续段让行概率变化，"
        f"{post['continuation_changes']} 个分支的续策或目标变化。真实车辆后验未被反事实回放写入。",
        "代理用独立开发组冻结残差界，通过独立留出组核验。正式主对照保持旧代理，以保持 P1 和 P0 的可比性。",
        "", *table(["留出方式", "快照", "可判定候选", "误放行/预测放行", "误拒绝/实际可行",
                    "弃权候选", "首选一致", "延误 MAE（秒）"],
                   [(x["mode"], x["snapshots"], x["comparable"], f"{x['false_accept']}/{x['accepted_comparable']}",
                      f"{x['false_reject']}/{x['actually_admissible']}", x["abstain_comparable"],
                      f"{x['rank_agree']}/{x['rank_denom']}", display(x["delay_mae"])) for x in holdout]),
        "", "## 主工况联合验收", "",
    ]
    for name, m in primary.items():
        title = "旧种子可比复跑" if name == "T4" else "独立新种子确认"
        lines += [title + f" **{'达到冻结门槛' if m['passed'] else '未达到或证据不足'}**。"
                  f"有 {m['unsafe_seed_count']} 个 P1 种子存在预设安全问题。", "",
                  *table(["指标", "有效配对", "点估计", "单侧下界", "单侧上界"], [
                      (label, item["n"], display(item["estimate"]), display(item["lower_one_sided"]),
                       display(item["upper_one_sided"])) for label, item in
                      (("总流率", m["throughput"]), ("主路通过数", m["main_count"]), ("主路延误", m["main_delay"]))
                  ]), ""]
    lines += [
        "上表按冻结的配对统计口径计算。720 秒截止后停止新到车，随访通过量是积压消化。",
        "主路保护仍要放在在线旧代理和离线核查误差的条件下解释。Vissim 和实测验证单列。",
        "", "## 可复核文件", "",
        *[f"- [{name}](../{folder.name}/{'manifest.json' if name in ('T0','T3','posterior') else 'report.md'})"
          for name, folder in runs.items()],
        "- [主工况兼容回放差异](round2_compatibility.csv)",
        "- [正式流率区间](figures/formal_flow_pairs.png)", "",
    ]
    if short_rows:
        lines += ["## 短匝道安全回归", "",
                  *table(["策略", "事件", "完成", "初始不可行", "初始未定", "越界事件"],
                         [(key, len(part), *[sum(int(r[col]) for r in part) for col in
                           ("completed", "initial_infeasible", "initial_unresolved")],
                           sum(int(r["boundary_violations"]) > 0 for r in part))
                          for key in ("p0", "p1")
                          for part in [[r for r in short_rows if r["strategy"] == key]]]),
                  "", "种子 21315 的首轮归档记录过越界，源码回放没有复现该事件。"
                  "第二轮和第三轮均沿用已验证的初始状态和安全边界。"
                  "[短匝道逐种子证据](../round3-short-ramp/short_ramp_safety.csv)", ""]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    write_csv(out / "round2_compatibility.csv", compatibility)
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ylabels = []
    for dataset in (main, confirm):
        for row in csv_rows(dataset / "paired_summary.csv"):
            if row["strategy"] != "p1" or row["metric"] != "delta_total_flow" or not row["lower"]:
                continue
            center, low, high = (float(row[k]) for k in ("estimate", "lower", "upper"))
            ax.plot([low, high], [len(ylabels)] * 2, lw=2, color="#236382")
            ax.plot(center, len(ylabels), "o", color="#16384d")
            ylabels.append(row["scenario"] + (" confirm" if dataset == confirm else " old") + " (n=" + row["n"] + ")")
    ax.axvline(0, color="0.5", linestyle=":")
    ax.set(yticks=range(len(ylabels)), yticklabels=ylabels, xlabel="P1 minus P3 (vehicles/h)",
           title="Formal paired flow and 95% bootstrap intervals")
    save_figure(fig, out / "figures", "formal_flow_pairs")
    write_json(out / "manifest.json", dict(status="complete", archive_model_sha256=model,
               runs={name: p.name for name, p in runs.items()}, verified_old_arrival_inventories=exact_arrivals,
               verified_technical_tasks=sum(len(evidence[k]["tasks"]) for k in ("T1", "T2", "T4", "confirmation")),
               assessments=primary, report_sha256=sha(out / "report.md")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    t0 = commands.add_parser("replay")
    t0.add_argument("--out", type=Path, required=True)
    t0.add_argument("--source-snapshot", type=Path)
    t0.add_argument("--scenario", default="near_high")
    t0.add_argument("--seed", type=int)
    t3 = commands.add_parser("audit-proxy")
    t3.add_argument("--out", type=Path, required=True)
    t3.add_argument("--config", type=Path, required=True)
    t3.add_argument("--workers", type=int, default=4)
    recheck = commands.add_parser("posterior")
    recheck.add_argument("--out", type=Path, required=True)
    recheck.add_argument("--audit", type=Path, required=True)
    recheck.add_argument("--config", type=Path, required=True)
    short = commands.add_parser("short-ramp")
    short.add_argument("--out", type=Path, required=True)
    short.add_argument("--config", type=Path, required=True)
    compact = commands.add_parser("summarize-t0")
    compact.add_argument("--out", type=Path, required=True)
    review = commands.add_parser("review")
    for option in ("out", "old", "dev", "main", "admission", "confirm", "proxy", "posterior"):
        review.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "replay":
        cases = ((args.scenario, args.seed),) if args.seed is not None else T0_CASES
        run_t0(args.out, args.source_snapshot, cases)
    elif args.command == "audit-proxy":
        audit_proxy(args.out, args.config, args.workers)
    elif args.command == "posterior":
        replay_posterior(args.out, args.audit, args.config)
    elif args.command == "summarize-t0":
        summarize_t0(args.out)
    elif args.command == "short-ramp":
        short_ramp(args.out, args.config)
    else:
        write_review(args.out, args.old, args.dev, args.main, args.admission, args.confirm, args.proxy, args.posterior)


if __name__ == "__main__":
    main()
