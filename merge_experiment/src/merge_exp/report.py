"""Chinese-language report generated from observed run results."""

import json


def display(value, digits=3):
    return "–" if value is None else f"{value:.{digits}f}"


def table(columns, rows):
    return ["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |",
            *("| " + " | ".join(map(str, row)) + " |" for row in rows)]


def write_report(path, settings, manifest, metrics, pairs):
    fixtures = json.loads((path / "fixtures.json").read_text(encoding="utf-8"))
    stages = manifest["stages"]
    lines = [
        "# 基于 SVO 的高速公路匝道汇入控制实验", "",
        f"运行 {manifest['run_id']}，状态 {manifest['status']}。",
        f"计数窗口为 {settings['warmup']}–{settings['warmup'] + settings['count_time']} s，"
        f"延长随访 {settings['followup']} s，主检验工况为 {settings['primary']}。",
        "驾驶员响应、SVO 真值和到车均来自合成仿真。未做实测外部验证。"
        "仿真后端为本地 Python，Vissim 许可、接口与外部路网尚未验证。",
        "", "## 完成情况", "",
    ]
    lines += table(["阶段", "状态", "成功", "失败", "未完成", "耗时（s）"], [
        (stage, d["status"], d.get("success", "–"), d.get("failed", "–"),
         d["planned"] - d["success"] - d["failed"] if "planned" in d else "–",
         display(d.get("elapsed_s"), 1))
        for stage, d in stages.items()
    ])
    lines += ["", "开发与正式种子分离。输入、模型和分片校验值保存在 manifest.json。"
              "软件失败按任务记录，仿真冲突及控制拒绝记录为事件。", "", "## E0 公式复算与闭环", ""]
    capacity = manifest.get("capacity_validation", [])
    if capacity:
        lines[-2:] = ["## 无匝道放行能力", "", *table(["指令容量（辆/h）", "种子", "断面（辆/h）",
          "出口（辆/h）", "入口最大队列"], [
            (r["commanded_supply"] or "自由排放", r["seed"], display(r["section_flow"], 0),
             r["outlet_flow"], r["main_max_queue"]) for r in capacity
        ]), "", "## E0 公式复算与闭环", ""]
    lines.append(f"{sum(c['passed'] for c in fixtures['checks'].values())}/{len(fixtures['checks'])} 项数值断言通过。")
    fixture_rows = fixtures.get("simulation_checks", {})
    if fixture_rows:
        lines += ["", *table(["场景", "回放验收", "后验更新", "匝道车过断面", "碰撞", "越界"], [
            (name, "通过" if r["passed"] else "未通过", r["metrics"]["posterior_updates"],
             r["metrics"]["ramp_count"], r["metrics"]["ramp_collision"], r["metrics"]["ramp_out_of_bounds"])
            for name, r in fixture_rows.items()
        ])]
    if (path / "figures/e0_space_time.png").is_file():
        lines += ["", "![单事件时空回放](figures/e0_space_time.png)",
                  "", "![主路跟驰链响应](figures/e0_disturbance.png)"]
    if (path / "figures/e0_posterior.png").is_file():
        lines += ["", "![后验演进](figures/e0_posterior.png)"]
    e1 = stages["e1"].get("summary", [])
    if e1:
        lines += ["", "## E1 响应预测与角度识别", ""]
        calibration = stages["calibrate"]["calibration"]
        counts = stages["data"]
        lines.append("训练、验证、同模型测试和独立生成器测试的有效片段数分别为 "
                     + "、".join(str(counts[n]["retained"]) for n in (
                         "train", "validation", "test_same", "test_independent")) + "。"
                     f" K/Y 的 GMM 分量为 {calibration['selected_components']}，β={calibration['beta']:.3f}，"
                     f"固定 SVO 为 {calibration['fixed_angle']:.2f}°。")
        lines += ["", *table(["生成器", "模型", "n", "Brier", "NLL", "ADE（m）", "FDE（m）",
                             "轨迹覆盖率", "角度 MAE（°）", "角度覆盖率"], [
            (r["generator"], r["model"], r["n"], *[display(r.get(key)) for key in (
                "brier", "nll", "ade", "fde", "trajectory_coverage", "angle_mae", "angle_coverage"
            )])
            for r in e1
        ]), "", "角度误差和覆盖率在每位驾驶员最后一次观测更新后计算。"
                 "同一事件的比较方法共用条件轨迹模型。",
                  "", "![临界角与让行曲线](figures/e1_critical_angle.png)",
                  "", "![概率校准](figures/e1_calibration.png)",
                  "", "![四秒轨迹及预测区间](figures/e1_trajectory.png)"]
    e2 = [r for r in metrics if r["task_id"].startswith("e2-")]
    if e2:
        lines += ["", "## E2 独立事件闭环", ""]
        rows = []
        for scene, strategy in sorted({(r["scenario"], r["strategy"]) for r in e2}):
            cohort = [r for r in e2 if r["scenario"] == scene and r["strategy"] == strategy]
            rows.append((scene, strategy, len(cohort), *[
                sum(r[key] for r in cohort) for key in ("ramp_merged", "switches", "rejected_merges",
                                                        "merge_attempts", "safety_disposals",
                                                        "ramp_collision", "ramp_out_of_bounds")
            ]))
        lines += table(["场景", "策略", "事件", "完成", "换隙", "拒绝", "汇入选择", "安全处置", "碰撞", "越界"], rows)
        lines += ["", "e2_summary.csv 给出两阶段减单阶段的配对估计和区间。"
                  "等待差使用两种策略均完成汇入的事件。"]
    e3 = [r for r in metrics if r["task_id"].startswith("e3-")]
    if e3:
        lines += ["", "## E3 连续来车与主路保护", ""]
        primary = settings["primary"]
        groups = sorted({(r["scenario"], r["strategy"]) for r in e3})
        rows = []
        for scene, strategy in groups:
            cohort = [r for r in e3 if r["scenario"] == scene and r["strategy"] == strategy]
            n = len(cohort)
            rows.append((scene, strategy, n, *[
                display(sum(r[key] for r in cohort) / n, 1)
                for key in ("total_flow", "main_count", "ramp_count")
            ], *[sum(r[key] for r in cohort) for key in (
                "main_censored", "ramp_collision", "ramp_out_of_bounds", "unchecked_first_steps"
            )]))
        lines += table(["工况", "策略", "种子", "总流率（辆/h）", "主路通过", "匝道通过", "主路删失",
                        "匝道相关碰撞", "匝道越界", "MPC 不可行时首步"], rows)
        lines += ["", "主工况采用三项单侧 Bonferroni 区间，完整主路平均延误要求配对的同批车辆全部通过。"
                  "删失时的受限随访结果和完成车辆诊断列于 paired_summary.csv。", ""]
        primary_rows = {r["metric"]: r for r in pairs if r["scenario"] == primary and r["strategy"] == "two_stage"}
        keys = ("delta_total_flow", "delta_main_count", "delta_main_delay")
        lines += table(["主工况指标", "有效配对", "估计", "单侧下界", "单侧上界"], [
            (key, r.get("n", 0), display(r.get("estimate")),
             display(r.get("lower_one_sided")), display(r.get("upper_one_sided")))
            for key in keys for r in [primary_rows.get(key, {})]
        ])
        eligible = (settings["name"] in ("full", "round2-e3") and
                    all(primary_rows.get(k, {}).get("n") == len(settings["seeds"]) for k in keys) and
                    all(primary_rows[k].get("lower_one_sided") is not None for k in keys))
        method = [r for r in e3 if r["scenario"] == primary and r["strategy"] == "two_stage"]
        protected = (eligible and primary_rows["delta_total_flow"]["lower_one_sided"] > 0 and
                     primary_rows["delta_main_count"]["lower_one_sided"] >= 0 and
                     primary_rows["delta_main_delay"]["upper_one_sided"] <= 0 and method and
                     not any(r["ramp_collision"] or r["ramp_out_of_bounds"]
                             or r["unchecked_first_steps"] or r["ramp_gap_violation"]
                             or r.get("guard_minimum_risk") for r in method))
        lines += ["", f"主工况联合验收 **{'达到预设阈值' if protected else '未达到或证据不足'}**。"]
        proxy = sum(r["crossing_proxy_evaluations"] for r in e3)
        checked = sum(r["evaluated_candidates"] for r in e3 if r["strategy"] != "deterministic")
        lines += ["", f"高级策略记录的跨断面代理评估占比为 {proxy / max(1, checked):.1%}（{proxy}/{checked}）。"
                  "决策端以车距、预测到达时刻和连续服务车头时距估计 60 s 断面变化。"
                  "事后流率与删失由微观仿真的固定断面记录计算。",
                  "", "![流率配对差值](figures/e3_throughput.png)"]
    lines += [
        "", "## 实现口径与局限", "",
        "- 候选接近使用加速度目标作局部预测。横移开始后滚动求解 OSQP，并在 0.1 s 物理步检查实际车身占用。"
        "执行期安全违规和求解不可行均保留在记录中。",
        "- 主路约束在断面代理上判断，尚缺逐候选 60 s 微观跟驰反事实。"
        "两阶段接近至少需要一个在样本中通过几何检查的汇入续策。",
        "- 仿真采用离线运行。超时统计使用 200 ms 门槛，冻结配置中的 enforce_deadline 控制是否执行超时回退。",
        "- 未入网、计数窗后通过和随访结束仍未通过的车辆均保留。"
        "合成结果适用于冻结的道路、需求和驾驶行为设置。",
        "", "## 可复核文件", "",
        "- frozen_config.yaml、requirements-lock.txt、manifest.json、fixtures.json。",
        "- models/calibration.json、models/parameters.json、seed_metrics.csv、paired_summary.csv。",
        "- events/vehicles.csv、events/crossings.csv、events/decision_events.jsonl、events/hazards.csv。",
        "- shards/ 保存逐任务原始数据、到车和回放记录。", "",
    ]
    (path / "report.md").write_text("\n".join(lines), encoding="utf-8")
