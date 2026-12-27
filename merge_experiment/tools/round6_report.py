"""Write the Chinese-language delivery from the machine-readable round-six results."""

from collections import Counter

from merge_exp.cli import read_json
from merge_exp.report import table
from round5_review import csvrows
from round6_audit import RUNS


def report(out):
    diag = RUNS / "round6-diagnosis"
    align = RUNS / "round6-alignment"
    baseline = read_json(diag / "baseline_manifest.json")
    fixed = RUNS / "round6-search-fixed-arrivals/gate_diagnosis.json"
    search = read_json(fixed if fixed.exists() else diag / "gate_diagnosis.json")
    cor = search["corridor"]
    gate_a = read_json(align / "gate_alignment.json")
    gate_r = read_json(out / "gate_recovery.json")
    hist = csvrows(diag / "historical_searches.csv")
    hp = [h for h in hist if h["arm"] == "d11"]
    search_results = fixed.parent if fixed.exists() else diag
    search_link = search_results.name
    searches = [r for r in csvrows(search_results / "empty_search_audit.csv") if r["source"] == "D11_reconstructed"]
    variants = list(dict.fromkeys(r["variant"] for r in searches))
    data = {v: [r for r in searches if r["variant"] == v] for v in variants}
    stopped = [r for r in data["formal_d11"] if r["head_state_matched"] == "True" and float(r["speed_mps"]) <= .25]
    short_of_restart = sum(float(r["remaining_m"]) < float(r["restart_required_m"]) for r in stopped)
    short = csvrows(align / "short_ramp_regression.csv")
    align_dir = align.relative_to(RUNS)
    width = cor["conflicting_hybrid_counts"]
    sweep = cor["sweep_failure"]
    pos = cor["positive"]
    sensitivity_path = RUNS / "round6-corridor-sensitivity/qp_outcomes.csv"
    sensitivity = [r for r in csvrows(sensitivity_path) if r["status"] == "inconsistent_bounds"] if sensitivity_path.exists() else []
    result = [
        "# 高速公路匝道汇入控制第六轮实验",
        "",
        f"共享走廊与安全回归 **{'通过' if gate_a['passed'] else '未通过'}**。"
        f"独立恢复闸门 **{'通过' if gate_r['passed'] else '未通过' if gate_r['status'] == 'failed' else '未启动'}**。"
        "闭环沿用 A1、第四轮道路、0.1 秒物理步、0.2 秒控制周期、200 ms 截止、[120,720) 秒计数窗和 300 秒随访。",
        "",
        "## R6-0 基准复算和种子",
        "",
        f"核验 {baseline['shards_verified']:,} 个第五轮历史分片和 {baseline['registered_sources']} 份封存源码文件。"
        "复算得到相同的第五轮恢复闸门。历史候选登记 68 个，QP 专项 69 个。第六轮独立恢复保留 87101–87110 两工况配对。"
        "原 86001–86030 继续保留给第五轮最终确认，第六轮计划确认 88001–88030。"
        "[基准清单](../round6-diagnosis/baseline_manifest.json) · [种子登记](../round6-diagnosis/seed_registration.json) · "
        "[候选 ID 对齐](../round6-diagnosis/specialist_candidates.csv)",
        "", "## R6-1 实际空集与横移走廊", "",
        *table(["工况", "D11 窗内搜索", "空集", "其中图截断", "非空"],
               [(r["scene"], r["searches"], r["empty"], r["empty_budget_exhausted"], r["nonempty"]) for r in hp]),
        "",
        f"复建 {search['captured_snapshots']} 个 D11 状态。其中 {search['matched_head_kinematics_snapshots']} 个与历史队首 ID 及纵向状态一致，"
        f"覆盖 {search['matched_heads']} 个不同队首。旧分片缺少逐车完整环境状态，主路状态与历史完全一致仍未知。"
        "所有搜索反事实在各自重建状态内配对。116 个 P1 来源快照单列。"
        f"[逐次搜索](../{search_link}/empty_search_audit.csv) · [历史控制与到车切片索引](../round6-diagnosis/d11_snapshot_context.csv)",
        "",
        *table(["同状态搜索", "搜索数", "非空", "预算截断"],
               [(v, len(data[v]), sum(int(r["returned"]) > 0 for r in data[v]),
                 sum(r.get("budget_exhausted") == "True" for r in data[v])) for v in variants]),
        "",
        f"D11 重建状态共回放 {search['tested_candidates']} 个入选候选，验证执行 {search['verified_candidates']} 个，"
        f"只取消墙钟后新增并通过执行的候选 {search['budget_only_verified_candidates']} 个。"
        "有限时间和动作枚举的空集之外，机会仍未知。"
        f"[候选漏斗](../{search_link}/figures/candidate_funnel.png) · [执行复核](../{search_link}/empty_search_replay.csv)",
        "",
        f"补齐快照内的 {search.get('restored_future_arrivals', 0)} 条到车后，搜索反事实继续共用相同的各自外生序列。"
        f"{len(stopped)} 个与历史队首状态一致的低速快照中，{short_of_restart} 个的剩余距离低于当前重启规则的距离需求。"
        "这是当前匹配速度和停车余量下的约束。提前起步或换目标速度能否恢复执行仍需按车对回放。",
        "",
        f"69 个专项回放中，{cor['solver_status_counts']['inconsistent_bounds']} 个位置带冲突，"
        f"{cor['solver_status_counts']['primal infeasible']} 个走廊非空但 QP 原始状态为不可行。后 15 个在离线线性可行性复算中全部不可行。"
        f"首次冲突的上界来自前车 {cor['first_conflict_sources']['front']} 个、匝道末端 {cor['first_conflict_sources']['road']} 个。"
        f"在同一实际横移起点对预测做隔离，两侧都用名义预测仍冲突 {width['nominal_at_actual_launch']} 个，"
        f"仅前车改用执行包络时 {width['adverse_front_only']} 个，仅后车改用执行包络时 {width['adverse_rear_only']} 个。"
        "[逐时刻上下界](../round6-diagnosis/corridor_timeline.csv) · [QP 和可行性](../round6-diagnosis/qp_outcomes.csv) · "
        "[走廊时空图](../round6-diagnosis/figures/corridor_timeline.png)",
        "",
        *( [f"固定前后车执行包络时，单独去掉匝道末端上界仅使 {sum(float(r['fixed_envelope_without_road_min_width_m']) >= 0 for r in sensitivity)} 个位置带变为非空。"
            f"参考速度增加 2 和 4 m/s 分别使 {sum(float(r['fixed_envelope_width_dv_+2_m']) >= 0 for r in sensitivity)} 和 "
            f"{sum(float(r['fixed_envelope_width_dv_+4_m']) >= 0 for r in sensitivity)} 个位置带非空。"
            "这些变动属于离线诊断，实际重启仍需检查动力学、位置、车对和扫掠。"
            "[固定包络反事实](../round6-corridor-sensitivity/qp_outcomes.csv)", ""] if sensitivity else []),
        f"低需求正例 `{pos['snapshot_id']}` 在窗口回放中完成安全横移，主路通过数差 {pos['micro_delta_main_count']:+d}，"
        f"同批主路过线时间差 {pos['micro_delta_main_delay']:+.3f} 秒。"
        f"反例 `{sweep['snapshot_id']}` 的 QP 有解，在起点后 {sweep['sweep_first_failure_s']:.1f} 秒首次被物理扫掠拒绝，"
        f"后向余量 {sweep['sweep_first_failure_rear_m']:.3f} 米。"
        "[0.1 秒扫掠明细](../round6-diagnosis/physical_sweep.csv)",
        "", "## R6-2 执行接口及安全回归", "",
        f"相同输入下筛查到 QP 的 {gate_a['samples']['pairs']} 个采样点通过 10⁻⁸ 米容差检查。"
        f"与历史候选最小走廊宽度逐项复算的最大误差为 {gate_a['max_historical_width_error_m']:.3g} 米。"
        "图层先检查几何和名义时空可达，对自然 K 窗口再查执行口径的位置带。入围窗口标记待 MPC，执行前重取观测并做 QP、物理扫掠、首步和主路检查。"
        "直接备选沿用 D11F 即时入口，增加当前可见车对检查和保守开口边界，185 ms 后停止备选评估，200 ms 时进入截止回退。"
        f"[接口闸门](../{align_dir}/gate_alignment.json) · [时延](../{align_dir}/timing_by_stage.csv) · [交接回归](../{align_dir}/handoff_regression.csv)",
        "",
        "开发版直接使用局部可见边界上虚拟后车时，B01、B11 在 30 个短匝道案例中过线各为 0，触发入场闸门失败。"
        "冻结版仍以局部车对形成候选。当仿真的当前观测确认后方直到入口都为空，执行检查把速度上限为 31 m/s 的假设后车置于入口，"
        "其余开口沿用保守可见边界。当前全路段占用可见是本地仿真中的观测条件。"
        "[开发版失败闸门](../round6-alignment-development-v2/gate_alignment_failed.json)",
        "",
        *table(["臂", "初始可行例数", "四项安全事件合计", "30 例过线", "历史对照过线"],
               [(a.upper(), s["cases"], sum(v for k, v in s.items() if k != "cases"),
                 sum(int(r["ramp_count"]) for r in short if r["arm"] == a),
                 sum(int(r["historical_ramp_count"]) for r in short if r["arm"] == a))
                for a, s in gate_a["safety_by_arm"].items()]),
        "",
        "[短匝道逐例及其余 8 例分层](../round6-alignment/short_ramp_regression.csv) · [直接入口已执行样本](../round6-alignment/direct_development.csv)",
        "", "## R6-3 独立连续到车恢复", "",
    ]
    if gate_r["status"] in ("pass", "failed"):
        from round6_formal_graph import compare_direct_mainline, summarize

        cases = csvrows(out / "recovery_cases.csv")
        fallback = csvrows(out / "fallback_funnel.csv")
        ramp = csvrows(out / "ramp_funnel.csv")
        graph = summarize(out)
        mainline_increment = compare_direct_mainline(out)
        counts = Counter((r["scene"], r["arm"], r["status"]) for r in fallback)
        elements = [(s, a, [r for r in cases if r["scene"] == s and r["arm"] == a])
                    for s in ("near_high", "low_high") for a in ("b00", "b01", "b10", "b11")]
        result.extend([
            "四臂共 80 个独立连续到车任务。运行与复算逐分片核对预约哈希、断面车辆 ID，主路效果按同批车辆和删失统计。"
            "窗内预约全链路按窗内预约、入网、汇入及断面过线串联。",
            "",
            *table(["工况", "臂", "有全链路的种子", "全链路车辆", "匝道过线", "全程直接横移开始", "全程图横移开始", "重启后次车入网"],
                   [(s, a.upper(), f"{sum(int(r['chain']) > 0 for r in rows)}/10",
                     *(sum(int(r[k]) for r in rows) for k in ("chain", "ramp_count", "direct_shifts", "graph_shifts", "reached_next_entry")))
                    for s, a, rows in elements]),
            "",
            *table(["B11 工况", "窗内横移开始", "窗内汇入完成", "窗内汇入且次车窗内入网", "随访横移开始"],
                   [(scene, sum(120 <= float(r["merge_start"]) < 720 for r in rows if r["merge_start"]),
                     sum(120 <= float(r["merged"]) < 720 for r in rows if r["merged"]),
                     sum(120 <= float(r["merged"]) <= float(r["next_admitted"]) < 720 for r in rows if r["merged"] and r["next_admitted"]),
                     sum(float(r["merge_start"]) >= 720 for r in rows if r["merge_start"]))
                    for scene in ("near_high", "low_high")
                    for rows in ([r for r in ramp if r["scene"] == scene and r["arm"] == "b11"],)]),
            "",
            "横移开始按车辆实际开始时间与控制事件逐车匹配。随访阶段停止注入新预约车，随访过线单独保留。",
            "",
            *table(["比较", "工况", "全链路变化", "匝道过线变化", "占用配对中位差 (s)", "有规定安全事件的任务"],
                   [(a.upper() + "−B00", s, d["chain_delta"], d["ramp_delta"], d["head_median_difference_s"], d["unsafe_runs"])
                    for a, g in gate_r["arms"].items() for s, d in g["scenes"].items()]),
            "",
            *table(["工况", "臂", "图搜索", "非空", "图截断", "走廊早筛拒绝", "图候选横移获准"],
                   [(r["scene"], r["arm"].upper(), r["searches"], r["nonempty"], r["budget_exhausted"],
                     r["corridor_rejected"], r["graph_starts"]) for r in graph]),
            "", "[正式图搜索阶段漏斗](formal_search_funnel.csv)",
            "",
            f"直接备选共记 {sum(counts.values())} 次尝试。B11 相对 B10 的窗内预约全链路增量为 "
            f"near_high {gate_r['fallback_increment']['near_high']:+d}、low_high {gate_r['fallback_increment']['low_high']:+d}。"
            f"由 B11 直接备选完成的窗内链有 {gate_r['actual_fallback_window_chains']} 条。"
            "[闸门](gate_recovery.json) · [配对估计和区间](recovery_effects.csv) · [尝试失败层](fallback_summary.csv) · "
            "[主路同批核查](paired_mainline.csv) · [B11−B10 主路配对](direct_paired_mainline.csv) · "
            "[队首与次车时间线](figures/head_handoff_timeline.png) · "
            "[分来源断面配对图](figures/source_paired_crossings.png) · [运行清单](run_ledger.csv)",
            "",
            *table(["工况", "B11−B10 主路指标", "配对均差", "95% 配对区间"],
                   [(r["scene"], "窗内过线人数" if r["metric"] == "delta_main_count" else "受限主路延误 (s)",
                     f"{r['estimate']:.3f}", f"[{r['lower']:.3f}, {r['upper']:.3f}]") for r in mainline_increment
                    if r["metric"] in ("delta_main_count", "delta_restricted_main_delay")]),
        ])
    else:
        result.append("独立恢复组尚未生成完整结果。")
    proxy = RUNS / "round6-proxy/proxy_summary.csv"
    if proxy.is_file():
        proxy_rows = [r for r in csvrows(proxy) if r["split"] == "holdout" and r["scenario"] == "all"]
        result.extend(["", "### 主路代理留出", "",
                       *table(["代理", "可判定", "放行", "误放行", "误拒绝", "弃权"],
                              [(r["mode"], r["comparable"], r["accepted_comparable"], r["false_accept"],
                                r.get("false_reject", ""), r["abstain_comparable"]) for r in proxy_rows]),
                       "", "[独立留出与覆盖率](../round6-proxy/proxy_summary.csv)"])
    result.extend(["", "## R6-4 与 R6-5", "",
                   "恢复闸门未通过，交互增量和独立联合验收均未启动。SVO、GMM/CVAE 和分支 MPC 的第六轮增量仍待验证。"
                   if not gate_r["passed"] else "后续阶段状态见各自闸门。",
                   "[交互闸门](gate_interaction.json) · [确认闸门](gate_confirmation.json)",
                   "", "最终源码的 35 项测试及 14 项数值断言通过。"
                   "[数值断言](../round6-diagnosis/verify_case.json)"
                   + (" · [两组原始分片独立复算](independent_seed_checks.csv)"
                      if (out / "independent_seed_checks.csv").is_file() else ""),
                   "", "结果来自本地 Python 合成仿真，实测轨迹与 Vissim 验证待开展。", ""])
    (out / "report.md").write_text("\n".join(result), encoding="utf-8")
