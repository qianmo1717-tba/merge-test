"""Round-five sampled parking arms, event selection and safety gate."""

import csv
from collections import defaultdict

from .metrics import write_csv

FORMAL_ARMS = ("l0", "l1", "l2")
UNCAPPED_ARMS = tuple(arm + "_uncapped" for arm in FORMAL_ARMS)
ARMS = (*FORMAL_ARMS, *UNCAPPED_ARMS, "l2_stress")
MODES = {"l0": "legacy", "l1": "sampled_guard", "l2": "sampled_graph"}
FROZEN_REFERENCE = "runs/round4-safety-stop-diagnostic/sampled_stop_comparison.csv"
SAFETY = ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation", "unchecked_first_steps")
AUDITED = (*SAFETY, "guard_minimum_risk", "guard_no_safe_action", "ramp_merged", "timeouts")


def events(settings):
    for seed in settings["round5_stop_seeds"]:
        for arm in settings["e2_arms"]:
            scene = "short_deadline" if arm == "l2_stress" else "short_ramp"
            yield dict(name=scene, main_rate=0, ramp_rate=0), seed, arm, "short_ramp"


def settings_for_arm(settings, arm):
    if arm not in ARMS:
        raise ValueError(f"incompatible round-five parking arm: {arm}")
    mode = MODES[arm.split("_")[0]]
    out = dict(settings, round4_arm="m2_g_o", round3_monitor=True,
               parking_model=mode, trace_stop_checks=True)
    if arm.endswith("_uncapped"):
        out.update(enforce_deadline=False, graph_budget_ms=0)
    elif arm == "l2_stress":
        out["deadline_ms"] = 0.05
    return out


def frozen_labels(root):
    with (root / FROZEN_REFERENCE).open(encoding="utf-8", newline="") as stream:
        return {int(row["seed"]): next(k for k in ("initially_feasible", "initially_infeasible", "unresolved")
                                      if int(row[k]) == 1)
                for row in csv.DictReader(stream) if row["sampled"] == "False"}


def summarize(path, settings, manifest, metrics, pairs):
    from .cli import ROOT, fingerprint, open_shard, write_json
    from .report import table

    labels = frozen_labels(ROOT)
    cases, trace, safety, errors = [], [], [], []
    groups = defaultdict(list)
    for task, record in manifest["tasks"].items():
        if record.get("status") != "success":
            continue
        out = open_shard(path, record)
        m = out["metrics"]
        arm, seed = m["strategy"], m["seed"]
        status = labels[seed]
        expected_class = next(k for k in ("initially_feasible", "initially_infeasible", "unresolved") if m[k])
        if status != expected_class:
            errors.append(dict(task_id=task, problem="different_initial_class", frozen=status, new=expected_class))
        events = out["decisions"]
        steps = [d for d in events if d["reason"] == "round5_applied_step"]
        rejected = [d for d in events if d["reason"] == "round5_stop_check" and not d["certified"]]
        lost = next((d for d in events if d["reason"]=="guard_no_safe_action"), None)
        graph = [e for e in events if e["reason"] == "round4_search"]
        covered = [d for d in events if d["reason"]=="round5_stop_check"]
        unverified = sum(not d["certified"] for d in steps)
        if len(steps) != m["end_to_end_samples"] or unverified != m["guard_minimum_risk"]:
            errors.append(dict(task_id=task, problem="executed_step_audit_does_not_match",
                               applied=len(steps), sampled=m["end_to_end_samples"], unverified=unverified,
                               registered_minimum_risk=m["guard_minimum_risk"]))
        trips = [v for v in out["vehicles"] if v["source"] == "R"]
        row = dict(task_id=task, seed=seed, arm=arm, frozen_initial_class=status,
                   initial_class=expected_class, applied_steps=len(steps), failed_check_count=len(rejected),
                   sampled_certificates=sum(d["stop_kind"]=="emergency" for d in covered),
                   unknown_certificates=sum(d.get("stop_status")=="unknown" for d in covered),
                   unverified_applied=unverified, graph_searches=len(graph),
                   graph_with_candidates=sum(d["graph_candidates"]>0 for d in graph),
                   graph_budget_cutoffs=sum(bool(d["graph_counts"].get("budget_exhausted")) for d in graph),
                   sampled_graph_pruned=sum(d["graph_counts"].get("sampled_stop_pruned",0) for d in graph),
                   graph_comfort_exits=sum(d["graph_counts"].get("comfort_safe_exits",0) for d in graph),
                   first_lost_tick=lost["tick"] if lost else None,
                   first_lost_cause=lost.get("guard_reason") if lost else None,
                   first_lost_emergency_reason=lost.get("emergency_reason") if lost else None,
                   first_merge_s=trips[0]["merged"] if trips else None,
                   control_deadline_ms=m["control_deadline_ms"],
                   end_to_end_p95_ms=m["end_to_end_p95_ms"],
                   **{k:m[k] for k in AUDITED})
        cases.append(row)
        groups[arm, status].append(row)
        for d in events:
            if d["reason"] in ("initial_feasibility","round5_stop_check","round5_applied_step",
                               "round5_comfort_wait_limited","round4_search","round4_deadline",
                               "round4_prefix_rejected","round4_shift_rejected","round4_window_lost"):
                trace.append(dict(task_id=task, arm=arm, seed=seed, time_s=d["tick"]*settings["dt_sim"], **d))
            if d["reason"].startswith(("guard_", "verified_")) or d["reason"]=="round4_deadline":
                safety.append(dict(task_id=task, arm=arm, seed=seed, **d))
        safety.extend(dict(task_id=task, arm=arm, seed=seed, reason="physical_event", **event)
                      for event in out["hazards"])
    grouped = [dict(arm=arm, initial_class=status, events=len(completed),
                 unsafe_cases=sum(any(row[k] for k in SAFETY) for row in completed),
                 **{k:sum(row[k] for row in completed) for k in AUDITED},
                 graph_searches=sum(row["graph_searches"] for row in completed),
                 graph_with_candidates=sum(row["graph_with_candidates"] for row in completed))
               for (arm,status),completed in sorted(groups.items())]
    by_seed = {(r["seed"],r["arm"]):r for r in cases}
    differences=[]
    for capped in (True,False):
        names = FORMAL_ARMS if capped else UNCAPPED_ARMS
        for seed in settings["round5_stop_seeds"]:
            if not all((seed,arm) in by_seed for arm in names):
                continue
            for a,b in zip(names[1:],names):
                shot, baseline = by_seed[seed,a],by_seed[seed,b]
                differences.append(dict(seed=seed, enforced=capped, target=a, reference=b,
                        initial_class=shot["frozen_initial_class"],
                        **{k:shot[k]-baseline[k] for k in (*AUDITED,"graph_with_candidates")}))
    for name, rows in (("stop_replay",cases),("stop_trace",trace),("safety_events",safety),
                       ("stop_summary",grouped),("stop_paired_seeds",differences),("stop_audit_errors",errors)):
        write_csv(path/(name+".csv"),rows)
    formal = groups["l2","initially_feasible"]
    full = set(settings["round5_stop_seeds"])==set(range(21301,21331))
    n = manifest["stages"]["e2"].get("planned",0)
    complete = n > 0 and manifest["stages"]["e2"].get("success")==n and len(cases)==n
    enough = len(formal)==22 and full and complete
    gates = {arm:dict(initially_feasible=len(groups[arm,"initially_feasible"]),
                **{k:sum(r[k] for r in groups[arm,"initially_feasible"]) for k in AUDITED})
             for arm in FORMAL_ARMS}
    missing_sampled = any(row["sampled_certificates"]==0 for row in formal)
    passed = enough and not errors and not missing_sampled and not any(r[k] for r in formal for k in SAFETY)
    gate = dict(status="pass" if passed else "failed" if enough else "diagnostic_only",
                passed=bool(passed), tested_full_short_ramp=full, completed_tasks=len(cases), planned_tasks=n,
                reference_sha256=fingerprint(ROOT/FROZEN_REFERENCE), strata=gates,
                missing_sampled_certificate=missing_sampled, audit_errors=errors,
                downstream="allowed" if passed else "not_started",
                limit="zero ramp collisions, boundaries, gap violations and unchecked first steps")
    write_json(path/"gate_stop.json", gate)
    lines = ["# 第五轮 R5-1 采样停车闸门", "",
             f"运行 {manifest['run_id']}，{len(cases)}/{n} 个任务已核对。"
             f"正式闸门状态为 **{gate['status']}**。正式批次图子预算 45 ms、评分上限 170 ms、控制截止 200 ms。"
             "关闭墙钟组与极小截止冒烟均单独登记。",
             "", *table(["策略","冻结初始可行性","事件","汇入","碰撞","越界","净距违规","未校验首步","最小风险步"],
                  [(r["arm"],r["initial_class"],r["events"],r["ramp_merged"],*(r[k] for k in SAFETY),
                    r["guard_minimum_risk"]) for r in grouped]),
             "", "初始分类采用第四轮冻结口径。L1 只切换执行停车证书和复核回退，L2 同时采用常规离散停车剪枝和等待检查。",
             "停车证书记录预承诺控制周期、执行端采样积分、停车位置、余量和已执行动作核验。",
             "逐种子差在 stop_paired_seeds.csv，首次保持可行性失败原因在 stop_replay.csv。",""]
    (path/"report.md").write_text("\n".join(lines),encoding="utf-8")
