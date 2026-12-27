"""Derive second-round audit tables from formal result shards."""

from collections import Counter, defaultdict
from statistics import mean

from .metrics import write_csv


def avg(data):
    return mean(data) if data else None


def trip_funnel(out, task, settings):
    start = settings["warmup"]
    cutoff = start + settings["count_time"]
    end = cutoff + settings["followup"]
    ramp = [v for v in out["vehicles"] if v["source"] == "R" and start <= v["scheduled"] < cutoff]
    counts = {}
    for field in ("admitted", "merge_start", "merged", "crossing"):
        times = [v[field] for v in ramp if v[field] is not None]
        counts[field + "_in_window"] = sum(t < cutoff for t in times)
        counts[field + "_followup"] = sum(cutoff <= t <= end for t in times)
        counts[field + "_unresolved"] = len(ramp) - counts[field + "_in_window"] - counts[field + "_followup"]
    durations = {}
    for label, a, b in (
        ("entrance_wait", "scheduled", "admitted"), ("ramp_lane_wait", "admitted", "merge_start"),
        ("lateral_time", "merge_start", "merged"), ("merged_to_section", "merged", "crossing"),
    ):
        values = [v[b] - v[a] for v in ramp if v[b] is not None and v[a] is not None]
        durations[label + "_n"] = len(values)
        durations[label + "_mean"] = avg(values)
    return dict(task_id=task, scenario=out["metrics"]["scenario"], strategy=out["metrics"]["strategy"],
                seed=out["metrics"]["seed"], scheduled=len(ramp), **counts, **durations)


def behavior(out, task):
    m = out["metrics"]
    events = out["decisions"]
    obs = [e for e in events if e["reason"] == "observe" and e["executed"]]
    completions = [e for e in events if e.get("continuation_match") is not None]
    branches = [o["policy"] for o in obs if o.get("policy")]
    records = []
    for row in obs:
        for label, policy in (row.get("policy") or {}).items():
            records.append(dict(task_id=task, record="branch", scenario=m["scenario"], strategy=m["strategy"],
                                seed=m["seed"], ego_id=row["ego_id"], tick=row["tick"],
                                candidate_id=row["candidate_id"], bin=label, **policy))
    summary = dict(task_id=task, record="summary", scenario=m["scenario"], strategy=m["strategy"],
                   seed=m["seed"], decisions=m["decisions"], candidates=m["evaluated_candidates"],
                   observations=len(obs), updates=m["posterior_updates"],
                   multibranch=sum(sum(step["probability"] > 0 for step in b.values()) > 1 for b in branches),
                   distinct_continuations=sum(len({(step["key"], tuple(step["gap"]))
                                                   for step in b.values() if step["probability"] > 0}) > 1
                                              for b in branches),
                   compared_continuations=len(completions),
                   matched_continuations=sum(e["continuation_match"] for e in completions),
                   replanned_continuations=sum(not e["continuation_match"] for e in completions),
                   completion=m["ramp_merged"], scheduled=m["ramp_scheduled"], wait_completed=m["merge_wait"],
                   truncated_wait=m.get("ramp_wait_timeout"), planning_p95_ms=m["planning_p95_ms"])
    return summary, records


def summarize(path, settings, manifest, include_narrative=True):
    from .cli import open_shard
    from .report import table

    safety, branches, funnels = [], [], []
    active = defaultdict(list)
    for task, item in sorted(manifest["tasks"].items()):
        if item["status"] != "success":
            continue
        out = open_shard(path, item)
        m = out["metrics"]
        count = Counter(e.get("feasibility") for e in out["decisions"]
                        if e["reason"] == "guard_no_safe_action")
        initially_bad = {e["ego_id"] for e in out["decisions"]
                         if e["reason"] == "initial_feasibility"
                         and e.get("feasibility") != "initially_feasible"}
        initial_feasible_bad = {
            h["type"] for h in out["hazards"] if h["ramp_related"]
            and not set(h["vehicle_ids"].split("|")).intersection(initially_bad)
        }
        safety.append(dict(task_id=task, scenario=m["scenario"], strategy=m["strategy"], seed=m["seed"],
                           collision_event=int(m["ramp_collision"] > 0),
                           out_of_bounds_event=int(m["ramp_out_of_bounds"] > 0),
                           feasible_collision_event=int("collision" in initial_feasible_bad),
                           feasible_out_of_bounds_event=int("out_of_bounds" in initial_feasible_bad),
                           collision_occurrences=m["ramp_collision"],
                           out_of_bounds_occurrences=m["ramp_out_of_bounds"],
                           gap_violation_occurrences=m["ramp_gap_violation"],
                           guard_checks=m["guard_checks"], guard_rejected=m["guard_rejected"],
                           guard_validated=m["guard_validated"], verified_fallback=m["guard_safe_fallback"],
                           minimum_risk=m["guard_minimum_risk"], normal_unchecked=m["unchecked_first_steps"],
                           initially_feasible=m["initially_feasible"], initially_infeasible=m["initially_infeasible"],
                           unresolved_initial=m["unresolved"], lost_feasibility=count["lost_feasibility"],
                           initial_infeasibility_at_guard=count["initially_infeasible"],
                           unresolved_at_guard=count["unresolved"],
                           solver_or_validation_failure=m["mpc_infeasible"] + m["rejected_merges"]))
        row, detail = behavior(out, task)
        branches.extend([row, *detail])
        if task.startswith("e3-"):
            funnels.append(trip_funnel(out, task, settings))
        elif task.startswith("e2-"):
            active[m["scenario"], m["strategy"]].append((row, safety[-1]))
    if safety:
        write_csv(path / "safety_audit.csv", safety)
    if branches:
        write_csv(path / "branch_audit.csv", branches)
    if funnels:
        write_csv(path / "ramp_funnel.csv", funnels)
    if not include_narrative:
        return
    lines = [
        "", "## 第二轮实施与适用范围", "",
        f"复用第一轮 {settings['baseline_run']} 的 GMM、β、标准化与角度网格。"
        "第二轮目录中的模型文件与第一轮模型工件的 SHA-256 一致。",
        f"共用首步安全校验启用状态为 {settings['safety_guard']}。"
        f"预演阶段重新计算续策响应启用状态为 {settings['branch_reforecast']}。",
        "E3 在线策略使用原断面代理。冻结的 60 秒微观核查在离线完成，在线复核比例为 0%。"
        "离线快照不用于正式决策。主路保护的结论受代理误差限制。",
    ]
    if active:
        lines += ["", "### E2 机制暴露与安全分解", "", *table(
            ["工况", "策略", "事件", "汇入", "观察", "更新", "多分支", "续策不同", "一致/共同预案",
             "越界事件", "初始可行车辆越界事件"],
            [(scene, strategy, len(group), *[sum(r[k] for r, _ in group) for k in
                ("completion", "observations", "updates", "multibranch", "distinct_continuations")],
              f"{sum(r['matched_continuations'] for r, _ in group)}/{sum(r['compared_continuations'] for r, _ in group)}",
              sum(s["out_of_bounds_event"] for _, s in group),
              sum(s["feasible_out_of_bounds_event"] for _, s in group))
             for (scene, strategy), group in sorted(active.items())]
        )]
    if funnels:
        key = settings["primary"]
        lines += ["", "### 主工况匝道过程", "",
                  "同批匝道车按计数窗内预约 ID 确定。均值使用对应环节结束时间可见的车辆。",
                  "", *table(["策略", "预约", "计数窗入网", "计数窗开始横移", "计数窗汇入", "计数窗通过",
                               "随访通过", "随访仍未通过", "入网前等待均值（秒）", "匝道内等待均值（秒）"],
                    [(
                        strategy, *[sum(row[k] for row in part) for k in
                            ("scheduled", "admitted_in_window", "merge_start_in_window",
                             "merged_in_window", "crossing_in_window", "crossing_followup", "crossing_unresolved")],
                        *[round(sum(row[k + "_mean"] * row[k + "_n"] for row in part if row[k + "_n"]) /
                            max(1, sum(row[k + "_n"] for row in part)), 2)
                          for k in ("entrance_wait", "ramp_lane_wait")],
                    ) for strategy in sorted({r["strategy"] for r in funnels})
                    for part in [[r for r in funnels if r["strategy"] == strategy and r["scenario"] == key]]]
                  )]
    with (path / "report.md").open("a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
