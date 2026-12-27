"""Frozen study arms and ramp-following dynamics for round three."""

from .driver import LENGTH, RAMP_D, Vehicle, advance, clip, idm, safety_distance

ARMS = {
    "p0": ("two_stage", False, 1, "branch"),
    "p1": ("two_stage", True, 1, "branch"),
    "p2": ("single_stage", True, 1, "branch"),
    "p3": ("deterministic", False, 1, "branch"),
    "p1_frozen": ("two_stage", True, 1, "frozen"),
    "p0_a2": ("two_stage", False, 2, "branch"),
    "p1_a2": ("two_stage", True, 2, "branch"),
}


def policy(settings, arm):
    if arm not in ARMS:
        return settings, arm
    controller, upstream, admission, posterior = ARMS[arm]
    return dict(settings, upstream_gap_search=upstream and settings["upstream_gap_search"],
                ramp_admission_limit=min(admission, settings["ramp_admission_limit"]),
                branch_posterior_mode=posterior if posterior == "frozen" else settings["branch_posterior_mode"],
                round3_monitor=True), controller


def follower_entry_speed(head, free_speed, road):
    gap = head.s - road.ramp_start - LENGTH
    if gap < 8:
        return None
    speed = min(free_speed, max(0, head.v + 1))
    if gap + 1e-8 < safety_distance(speed, head.v, road):
        return None
    return speed


def step_ramp_follower(follower, head, next_head, driver, road, dt):
    gap = head.s - follower.s - LENGTH
    ac = clip(clip(idm(follower.v, head.v, gap, driver), -3, 2.5),
              follower.a - 2.5 * dt, follower.a + 2.5 * dt)
    s, v = advance(follower.s, follower.v, ac, dt)
    margin = next_head.s - s - LENGTH - safety_distance(v, next_head.v, road)
    if margin < -1e-7:
        ac = min(ac, -6.0)
        s, v = advance(follower.s, follower.v, ac, dt)
        margin = next_head.s - s - LENGTH - safety_distance(v, next_head.v, road)
    return Vehicle(follower.id, "R", s, v, ac if v > 0 else 0.0, RAMP_D), margin


def add_archive_metrics(out, settings):
    """Recover exact occupancy and an interval estimate of stopped time from archived events."""
    from collections import defaultdict

    warmup, finish = settings["warmup"], settings["warmup"] + settings["count_time"]
    dt = settings["dt_sim"]
    by_id = defaultdict(list)
    for event in out["decisions"]:
        if event["executed"] and event["reason"] in ("wait", "observe", "merge", "merged"):
            by_id[event["ego_id"]].append(event)
    head_time = stopped = upper_stopped = 0.0
    ramp = [r for r in out["vehicles"] if r["source"] == "R"]
    states = 0
    for row in ramp:
        if row["admitted"] is None:
            continue
        row["head_since"] = row["admitted"]
        close = row["merged"] if row["merged"] is not None else finish + settings["followup"]
        row["head_window_s"] = max(0, min(close, finish) - max(row["admitted"], warmup))
        head_time += row["head_window_s"]
        records = by_id[row["vehicle_id"]]
        times = [q["tick"] * dt for q in records] + [close]
        consecutive = longest = in_window = upstream_window = 0.0
        for q, a, b in zip(records, times, times[1:]):
            if q["reason"] == "wait" and q["ego_s"] >= 540 and q["ego_speed"] <= 0.25:
                row.setdefault("first_terminal_stop", a)
                consecutive += b - a
                longest = max(longest, consecutive)
                in_window += max(0, min(b, finish) - max(a, warmup))
            else:
                consecutive = 0.0
                if q["reason"] == "wait" and q["ego_s"] < 540 and q["ego_speed"] <= 0.25:
                    upstream_window += max(0, min(b, finish) - max(a, warmup))
        row["terminal_stop_window_s"] = in_window
        row["upstream_stop_window_s"] = upstream_window
        row["terminal_stop_longest_s"] = longest
        stopped += in_window
        upper_stopped += upstream_window
        states += int(longest >= 15)
    cohort = [r for r in ramp if warmup <= r["scheduled"] < finish]
    out["metrics"].update(ramp_admission_limit=1, head_window_s=head_time, second_ramp_window_s=0.0,
                          max_ramp_occupancy=int(bool(by_id)), terminal_stop_window_s=stopped,
                          upstream_stop_window_s=upper_stopped,
                          head_longest_window_s=max((r.get("head_window_s", 0) for r in ramp), default=0),
                          prolonged_terminal_episodes=states, ramp_window_appointments=len(cohort),
                          ramp_window_admitted=sum(r["admitted"] is not None and r["admitted"] < finish
                                                   for r in cohort),
                          ramp_window_crossed=sum(r["crossing"] is not None and r["crossing"] < finish
                                                  for r in cohort),
                          deadline_enforced=settings.get("enforce_deadline", False),
                          stop_measurement="archived_decision_intervals")


def mechanism_effects(metrics, settings):
    from collections import defaultdict
    from statistics import mean

    import numpy as np

    from .metrics import interval

    by_seed = defaultdict(dict)
    for m in metrics:
        if m["task_id"].startswith("e3-"):
            by_seed[m["scenario"], m["seed"]][m["strategy"]] = m
    contrasts = {
        "upstream_a1": {"p1": 1, "p0": -1},
        "upstream_a2": {"p1_a2": 1, "p0_a2": -1},
        "admission_p0": {"p0_a2": 1, "p0": -1},
        "admission_p1": {"p1_a2": 1, "p1": -1},
        "interaction": {"p1_a2": 1, "p0_a2": -1, "p1": -1, "p0": 1},
        "two_minus_single": {"p1": 1, "p2": -1},
        "posterior_reforecast": {"p1": 1, "p1_frozen": -1},
    }
    measures = ("total_flow", "main_count", "ramp_count", "ramp_window_admitted", "ramp_window_crossed",
                "head_window_s", "head_longest_window_s", "upstream_stop_window_s", "terminal_stop_window_s",
                "prolonged_terminal_episodes",
                "second_ramp_window_s", "ramp_max_queue", "posterior_updates", "ramp_collision",
                "ramp_out_of_bounds", "ramp_gap_violation")
    pairs, groups = [], defaultdict(list)
    for (scene, seed), arms in sorted(by_seed.items()):
        for name, weights in contrasts.items():
            if not weights.keys() <= arms.keys():
                continue
            for metric in measures:
                if any(metric not in arms[key] for key in weights):
                    continue
                delta = sum(arms[key][metric] * value for key, value in weights.items())
                pairs.append(dict(scenario=scene, seed=seed, contrast=name, metric=metric, delta=delta))
                groups[scene, name, metric].append(delta)
    random = np.random.default_rng(settings["bootstrap_seed"])
    estimates = [dict(scenario=scene, contrast=name, metric=metric,
                      **interval(values, random, settings["bootstrap_draws"]))
                 for (scene, name, metric), values in sorted(groups.items())]
    return pairs, estimates


def summarize(path, settings, manifest, metrics, baseline_pairs):
    from collections import Counter

    import matplotlib.pyplot as plt

    from .cli import open_shard, write_json
    from .metrics import save_figure, write_csv
    from .report import display, table
    from .round2 import summarize as existing_audits

    existing_audits(path, settings, manifest, include_narrative=False)
    heads, gaps, policies = [], [], []
    primary = settings["primary"]
    successful = {k: v for k, v in manifest["tasks"].items() if v["status"] == "success"}
    for key, shard in successful.items():
        out = open_shard(path, shard)
        d = out["metrics"]
        by_id = {}
        for entry in out["decisions"]:
            if entry["reason"] == "upstream_preview":
                status = by_id.setdefault(entry["ego_id"], {})
                if entry["preview_gap"] is not None:
                    status.setdefault("first_preview_feasible_s", entry["tick"] * settings["dt_sim"])
                elif "first_preview_feasible_s" in status:
                    status.setdefault("first_preview_lost_s", entry["tick"] * settings["dt_sim"])
                status.setdefault("first_preview_remaining_m", entry["remaining_acceleration_m"])
                rejections = entry["preview_rejections"]
                gaps.append(dict(task_id=key, seed=d["seed"], arm=d["strategy"], ego_id=entry["ego_id"],
                                 tick=entry["tick"], s=entry["ego_s"], v=entry["ego_speed"],
                                 remaining=entry["remaining_acceleration_m"], selected=entry["selected_mode"],
                                 target=entry["preview_gap"], completion=entry["preview_completion_position"],
                                 forecast_start=entry["preview_start_s"], front_rear_margin=entry["preview_margin"],
                                 **rejections))
            if entry["reason"] == "observe" and entry["executed"] and entry.get("policy"):
                policies.append(dict(task_id=key, scenario=d["scenario"], seed=d["seed"], arm=d["strategy"],
                                     ego_id=entry["ego_id"], tick=entry["tick"],
                                     bins=len(entry["policy"]),
                                     distinct_continuations=len({(q["key"], tuple(q["gap"]))
                                                                  for q in entry["policy"].values()})))
        for row in out["vehicles"]:
            if row["source"] != "R":
                continue
            heads.append(dict(task_id=key, scenario=d["scenario"], seed=d["seed"], arm=d["strategy"],
                              vehicle_id=row["vehicle_id"], scheduled=row["scheduled"], admitted=row["admitted"],
                              head_since=row.get("head_since"), merge_start=row["merge_start"],
                              merged=row["merged"], crossing=row["crossing"],
                              head_window_s=row.get("head_window_s", 0.0),
                              terminal_stop_window_s=row.get("terminal_stop_window_s", 0.0),
                              upstream_stop_window_s=row.get("upstream_stop_window_s"),
                              terminal_stop_longest_s=row.get("terminal_stop_longest_s", 0.0),
                              first_terminal_stop=row.get("first_terminal_stop"),
                              stop_measurement=d.get("stop_measurement", "physical_steps"),
                              **by_id.get(row["vehicle_id"], {})))
    for name, rows in (("head_blocking", heads), ("gap_failure", gaps), ("branch_policies", policies)):
        if rows:
            write_csv(path / (name + ".csv"), rows)
    paired, effect = mechanism_effects(metrics, settings)
    write_csv(path / "mechanism_pairs.csv", paired)
    write_csv(path / "admission_effect.csv", effect)
    current = [m for m in metrics if m["task_id"].startswith("e3-") and m["scenario"] == primary]
    counts = Counter(m["strategy"] for m in current)
    sims = settings.get("strategies", ())
    stages = manifest["stages"]
    e3 = stages["e3"]
    archived = sum(bool(shard.get("archive_donor")) for shard in successful.values())
    rows = {r["metric"]: r for r in baseline_pairs if r["scenario"] == primary and r["strategy"] == "p1"}
    q, n, delay = (rows.get(key, {}) for key in ("delta_total_flow", "delta_main_count", "delta_main_delay"))
    tested = [m for m in current if m["strategy"] == "p1"]
    hazard = lambda m: any(m.get(key) for key in ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation",
                                                  "guard_minimum_risk", "unchecked_first_steps"))
    eligible = ("p3" in counts and tested and
                all(metric.get("n") == len(settings["seeds"]) for metric in (q, n, delay)) and
                q.get("lower_one_sided") is not None and delay.get("upper_one_sided") is not None)
    passed = bool(eligible and q["lower_one_sided"] > 0 and n["lower_one_sided"] >= 0
                  and delay["upper_one_sided"] <= 0 and not any(hazard(m) for m in tested))
    lines = [
        "# 高速公路匝道汇入控制第三轮实验", "",
        f"运行 {manifest['run_id']}。E3 已完成 {e3.get('success', 0)}/{e3.get('planned', 0)}，"
        f"软件失败 {e3.get('failed', 0)}，其中 {archived} 个对照分片从第二轮逐文件验证后引用。",
        f"主工况 {primary}。计数窗 {settings['warmup']}–{settings['warmup'] + settings['count_time']} s，"
        f"共同随访 {settings['followup']} s。主对照使用 A1。在线断面代理为 {settings['delay_proxy_mode']}，"
        f"强制截止回退为 {settings.get('enforce_deadline', False)}。", "",
        "## 主工况运行与安全", "",
        *table(["策略", "配对种子", "预约", "窗内入网", "窗内预约且过线", "全体窗内匝道穿越",
                "末端低速秒数", "相关碰撞", "越界", "净距违规", "最小风险步"],
               [(arm, counts[arm], *[sum(m.get(key, 0) for m in current if m["strategy"] == arm)
                 for key in ("ramp_window_appointments", "ramp_window_admitted", "ramp_window_crossed", "ramp_count")],
                 display(sum(m.get("terminal_stop_window_s", 0) for m in current if m["strategy"] == arm), 1),
                 *[sum(m.get(key, 0) for m in current if m["strategy"] == arm)
                 for key in ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation", "guard_minimum_risk")])
                for arm in sims if arm in counts]),
        "", "## 机制配对", "",
        *table(["对照", "指标", "有效配对", "差值", "95% 下界", "95% 上界"],
            [(r["contrast"], r["metric"], r["n"], display(r["estimate"]), display(r["lower"]), display(r["upper"]))
             for r in effect if r["scenario"] == primary and r["metric"] in
             ("ramp_count", "ramp_window_admitted", "terminal_stop_window_s", "upstream_stop_window_s",
              "head_longest_window_s", "second_ramp_window_s")]),
        "", ("## P1 相对 P3 的联合验收" if "p3" in counts else "## P1 相对 P0 的机制配对"), "",
        *table(["指标", "有效配对", "均值", "单侧下界", "单侧上界"],
               [(key, r.get("n", 0), display(r.get("estimate")), display(r.get("lower_one_sided")),
                 display(r.get("upper_one_sided"))) for key, r in
                (("断面流率差", q), ("主路通过数差", n), ("主路延误差", delay))]),
        "", (f"联合验收 **{'达到冻结门槛' if passed else '未达到或证据不足'}**。"
             if "p3" in counts else "本阶段的配对用于机制对照。联合验收见正式 P1 与 P3 比较。"),
        "联合验收同时要求增流、主路通过数与延误满足单侧区间门槛，并通过安全检查。"
        "未完成主路同批随访的配对限制延误判定。",
        "", "## 复核口径", "",
        "head_blocking.csv 保存逐车成为队首的时间与计数窗内占用。末端低速要求里程至少 540 米且车速至多 0.25 米/秒。"
        "归档引用分片的低速时长按原决策日志区间估计，其他分片按物理步累计。",
        "gap_failure.csv 保存名义预瞄的候选和几何筛选数。进入横移前继续使用响应重预测、MPC 和共用首步检查。"
        "预约 ID 的窗内过线与停止新到车后的积压消化见 ramp_funnel.csv。",
        "branch_audit.csv 与 branch_policies.csv 记录观察、续策分化和执行状态。"
        "旧种子场景用于可比复跑，新种子确认独立列示。", "",
    ]
    (path / "report.md").write_text("\n".join(lines), encoding="utf-8")
    write_json(path / "joint_assessment.json", dict(eligible=bool(eligible), passed=passed,
               throughput=q, main_count=n, main_delay=delay, unsafe_seed_count=sum(hazard(m) for m in tested),
               archive_donors=archived))
    fig, ax = plt.subplots(figsize=(8.2, 4.2))
    data = [m for m in current if m["strategy"] in counts]
    if data:
        by_arm = [arm for arm in sims if arm in counts]
        values = [[sum(m.get(k, 0) for m in data if m["strategy"] == arm) for arm in by_arm]
                  for k in ("ramp_window_appointments", "ramp_window_admitted", "ramp_window_crossed")]
        for group, label in zip(values, ("Appointments", "Entered in window", "Crossed in window")):
            offsets = range(len(by_arm))
            ax.plot(offsets, group, marker="o", label=label)
        ax.set(xticks=range(len(by_arm)), xticklabels=by_arm, ylabel="Ramp vehicles",
               title=f"{primary} appointment cohort outcomes")
        ax.legend()
        save_figure(fig, path / "figures", "ramp_cohort_funnel")
    else:
        plt.close(fig)
