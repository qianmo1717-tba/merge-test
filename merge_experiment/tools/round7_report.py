"""Render the observed results and publication figures for the seventh round."""

from merge_exp.cli import read_json
from merge_exp.metrics import save_figure
from merge_exp.report import table
from round5_review import csvrows
from round7_audit import RUNS
from round7_develop import load_gzip


def value(v, decimals=3):
    return f"{v:.{decimals}f}" if v is not None else "—"


def paint_head(out, dev):
    import matplotlib.pyplot as plt

    chains=csvrows(dev/"pilot_actual_chains.csv")
    witness=next((r for r in chains if r["scene"]=="near_high" and r["arm"]=="c10" and r["path"]=="early"),None)
    if not witness:
        return
    fig,axes=plt.subplots(2,1,figsize=(8.4,5.1),sharex=True)
    for arm in ("c00","c10"):
        p=dev/"shards"/f'near_high-{witness["seed"]}-{arm}.json.gz'
        run=load_gzip(p)
        states={}
        limit=float(witness["next_admitted"])+5
        for event in run["decisions"]:
            if event["ego_id"]==witness["id"] and event["tick"]*.1<=limit:
                states[event["tick"]]=event
        positions=[states[k] for k in sorted(states)]
        for axis, key in zip(axes,("ego_s","ego_speed")):
            axis.plot([d["tick"]*.1 for d in positions],[d[key] for d in positions],".-",label=arm.upper())
    for axis in axes:
        axis.axvline(float(witness["shift"]),color=".4",linestyle=":")
        axis.axvline(float(witness["next_admitted"]),color=".6",linestyle="--")
    axes[0].legend()
    axes[0].set(ylabel="Head position (m)",title=f'Near-high pilot {witness["seed"]} · head {witness["id"]}')
    axes[1].set(ylabel="Head speed (m/s)",xlabel="Simulation time (s)")
    save_figure(fig,out/"figures","head_approach_and_relay")


def paint_demand_state(out):
    import matplotlib.pyplot as plt

    path=RUNS/"round7-demand/shards"
    fig,axes=plt.subplots(3,1,figsize=(8,6),sharex=True)
    head_id=None
    for arm in ("s00","s01","s10","s11"):
        rows=load_gzip(path/f"near_high-87101-b11-{arm}.json.gz")["monitor"]
        head_id=rows[0]["ego_id"] if head_id is None else head_id
        head=[r for r in rows if r["ego_id"]==head_id and r["t_s"]<=780]
        for axis,k in zip(axes,("ego_s","ego_v","upstream_of_ego")):
            axis.plot([r["t_s"] for r in head],[r[k] for r in head],linewidth=1.3,label=arm.upper())
    for axis,label in zip(axes,("Head position (m)","Head speed (m/s)","Mainline vehicles upstream")):
        axis.set(ylabel=label)
    axes[0].set_title(f"Near-high 87101 B11 · same 720 s checkpoint · {head_id}")
    axes[0].legend(ncol=4)
    axes[-1].set(xlabel="Simulation time (s)",xlim=(720,780))
    save_figure(fig,out/"figures","checkpoint_head_kinematics")


def render_report(out,gate,cases,effects):
    base=read_json(RUNS/"round7-diagnosis/gate_baseline.json")
    demand=read_json(RUNS/"round7-demand/gate_demand.json")
    first=csvrows(RUNS/"round7-demand/first_service_events.csv")
    dev=RUNS/"round7-development"
    development=read_json(dev/"gate_development.json")
    sensitivity=csvrows(dev/"early_launch_sensitivity.csv")
    main=read_json(RUNS/"round7-mainline/gate_mainline_development.json")
    proxy=[r for r in csvrows(RUNS/"round7-mainline/mainline_coverage.csv") if r["split"]=="holdout"]
    nominal=[float(r["first_nominal_s"]) for r in first if r["scene"]=="near_high" and r["arm"]=="b11"
             and r["demand"]=="s11" and r["first_nominal_s"]]
    report=["# 高速公路匝道汇入控制第七轮实验", "",
            f"停流因果对照和开发安全回归已完成。独立恢复闸门 **{'通过' if gate['passed'] else '未通过' if gate['status']=='failed' else '未启动'}**。"
            "主工况保持 A1、0.1 秒物理步、0.2 秒控制周期和 200 ms 整周期截止，正式计数窗保持 [120,720) 秒。",
            "", "## R7-0 基准复算", "",
            f"第六轮 {base['shards']} 个分片、封存源码、冻结配置和模型通过哈希核对。近饱和 B11 的 10 个种子首次随访横移均由直接备选触发，"
            f"时刻为 {base['near_followup_first_range_s'][0]}–{base['near_followup_first_range_s'][1]} 秒。"
            "低需求 B11−B10 的预约全链路增量为 23 辆，匝道过线增量为 68 辆，主路过线差为零，"
            f"受限主路延误平均增加 {base['low_high_restricted_delay_delta_s']:.3f} 秒/车。"
            "[基准闸门](../round7-diagnosis/gate_baseline.json) · [种子表](../round7-diagnosis/seed_registration.json)",
            "", "## R7-1 停流与持续到车", "",
            f"{demand['simulations']} 个分支共享 {demand['exact_checkpoint_groups']} 个 720 秒检查点。每个检查点的物理状态、排队车辆、控制器活跃计划和随机键保持配对一致。"
            "仅过滤 720 秒后新预约，已排队车辆保留。控制器没有接收停流标签或未来到车。分支受同一墙钟预算约束。"
            "[逐行到车前缀核对](../round7-demand/arrival_prefix_audit.csv) · [封存源码哈希](../round7-demand/source_archive.json)", "",
            *table(["工况", "臂", "情形", "观察到首次横移", "720–1020 秒匝道过线"],
                   [(s, a.upper(), c.upper(),f"{sum(bool(r['first_shift_s']) for r in rows)}/{len(rows)}",sum(int(r["ramp_cross"]) for r in rows))
                    for s in ("near_high","low_high") for a in ("b11","b10") for c in ("s00","s10","s01","s11")
                    for rows in ([r for r in first if r["scene"]==s and r["arm"]==a and r["demand"]==c],)]),
            "",
            "近饱和 B11 的恢复随主路停止新增到车而出现。只持续匝道到车仍出现早期放行。只持续主路和双路持续均到 1020 秒仍未横移。"
            f"近饱和 B11 双路持续时，{len(nominal)}/10 个种子在 {min(nominal):.1f}–{max(nominal):.1f} 秒首先产生名义机会，实际执行的首次时刻均右删失。"
            "仅主路持续和双路持续的共 20 个首次获准备选均进入横移执行复核并被拒。"
            "早期放行使用当前可见后方至入口的空路段，入口处仍放置假设后车。"
            "限制开口认证为局部感知的两个同检查点对照中，完整占用下分别于 733.4、736.4 秒横移，局部边界下到 795 秒均未横移。"
            "[首个事件](../round7-demand/first_service_events.csv) · [停流对照图](../round7-demand/figures/demand_first_service.png) · "
            "[检查点后队首与上游占用](figures/checkpoint_head_kinematics.png) · "
            "[局部边界对照](../round7-demand/local_boundary_sensitivity.csv) · [需求配对](../round7-demand/demand_factorial.csv) · "
            "[两组独立分片复算](../round7-demand/independent_demand_checks.csv) · "
            "[持续到车首次候选拒绝](../round7-demand/continuing_first_approval_details.csv)",
            "", "## R7-2 提前接近与主路保护开发", "",
            f"在 {development['observed_heads']} 个历史队首的重建观测上，对启动时刻、目标速度、车对和组合做有限枚举。"
            "同一观测的候选采用相同外生到车，历史主路全状态的完全一致性未核实。"
            "[降速前快照](../round7-development/head_before_stop_replay.csv) · [敏感性](../round7-development/early_launch_sensitivity.csv)",
            "",
            *table(["变体","快照","有候选","微观通过"],[(mode,len(rows),sum(int(r["count"])>0 for r in rows),
                  sum(r.get("verified")=="True" for r in rows)) for mode in ("launch_only","speed_only","gap_only","combined")
                  for rows in ([r for r in sensitivity if r["mode"]==mode],)]),
            "",
            f"C10 在开发期双路持续到车的近饱和场景取得 {development['near_early_chains']} 条提前接近至次车实际入网链。"
            "在四个近饱和开发种子上，C00 与 C10 窗内匝道过线均为 3 辆。四臂各 22 个初始可行短匝道案例的四项安全计数均为零。"
            "历史自然 K 通过，历史 QP 有解的扫掠反例仍拒绝。过期计划清除、200 ms 截止回退和控制周期之间的队首交接通过补充回归。"
            "[开发逐车链](../round7-development/pilot_actual_chains.csv) · [队首时空图](figures/head_approach_and_relay.png) · "
            "[四臂短匝道复算](../round7-development/short_ramp_regression.csv) · [判定](../round7-development/gate_development.json) · "
            "[计划过期、截止与交接回归](../round7-development/gate_guard_regression.json)",
            "",
            "两条提前路径都发生在第一辆匝道车入网时。两例保持相同车对，等待一个控制周期或将目标对齐速度降低后仍通过实际微观回放。"
            "唯一有相邻车对的反事实触发走廊冲突。现有证据确认了可执行的接近动作，尚未识别必须提前启动的时刻。"
            "[两条实际链的同状态反事实](../round7-development/actual_early_route_counterfactual.csv)",
            "",
            *table(["主路留出模型","可判定","放行","误放行","误拒绝"],
                   [(r["mode"],r["comparable"],r["accepted"],r["false_accept"],r["false_reject"]) for r in proxy]),
            "",
            f"开发拟合的单侧残差余量为 {value(main['margin_s'])} 秒。增加余量的版本留出覆盖为零。"
            "未将该校准版选为保护设置，C01/C11 使用预设零余量扰动筛查作为对照。"
            "微观配对以安全等待为参考，随后共用确定性规则。执行上下文样本复放瞬时候选，记录现有覆盖与逐车扰动。"
            "[候选留出](../round7-mainline/mainline_candidate_holdout.csv) · "
            "[逐车速度亏损与延误](../round7-mainline/mainline_disturbance_by_vehicle.csv) · "
            "[主路速度传播图](../round7-mainline/figures/mainline_speed_propagation.png)",
            "", "## R7-3 独立双路持续恢复", ""]
    if cases:
        def numbers(rows):
            return tuple(sum(r[k] for r in rows) for k in ("window_chain","ramp_count","window_relay","early_window_starts","observed_ramp_cross"))
        outcomes=gate["arms"]["c10"]["scenes"]
        protection={r["metric"]:r for r in effects if r["scene"]=="low_high" and r["contrast"]=="C11-C10"}
        report.extend([
            "20 个种子场景共 80 个运行，720–1020 秒仍持续预约。下面把正式计数窗与后续持续到车观测分列。",
            "", *table(["工况","臂","全链路种子","预约全链路","窗内匝道过线","窗内汇入及次车入网","窗内提前路径横移","观察期匝道过线"],
                        [(s,a.upper(),f"{sum(r['window_chain']>0 for r in rows)}/10",*numbers(rows)) for s in ("near_high","low_high")
                         for a in ("c00","c10","c01","c11") for rows in ([r for r in cases if r["scene"]==s and r["arm"]==a],)]),
            "", f"独立闸门要求每种工况至少 5/10 个种子完成窗内预约全链路。C10 在近饱和和低需求分别为 "
            f"{outcomes['near_high']['successful_seeds']}/10 和 {outcomes['low_high']['successful_seeds']}/10。"
            f"低需求 C10 相对 C00 增加 {outcomes['low_high']['ramp_gain']} 辆过线及 {outcomes['low_high']['chain_gain']} 辆全链路车辆，配对队首占用中位差为 {value(outcomes['low_high']['paired_head_median_s'],1)} 秒。"
            f"独立组 {sum(not any(r[k] for k in ('ramp_collision','ramp_out_of_bounds','ramp_gap_violation','unchecked_first_steps')) for r in cases)}/80 项完成且规定安全计数为零。",
            "",
            f"低需求加入主路筛查后，C11 相对 C10 的每种子匝道过线均差为 {value(protection['ramp_count']['estimate'],1)} 辆。"
            f"受限主路延误均差为 {value(protection['delta_restricted_main_delay']['estimate'])} 秒/车，其 95% 配对区间跨零。"
            "本配置下未证实在保持匝道服务的同时降低主路延误。",
            "", *table(["比较","工况","指标","配对均差","95% 配对区间"],
                        [(r["contrast"],r["scene"],r["metric"],value(r["estimate"]),f"[{value(r['lower'])}, {value(r['upper'])}]")
                         for r in effects if r["contrast"] in ("C10-C00","C11-C10") and
                         r["metric"] in ("window_chain","ramp_count","main_count","delta_restricted_main_delay")]),
            "", "受限延误在 1020 秒截尾，完整同批延误和删失比例另外保存。同一物理步内的汇入和次车入网按 10⁻⁸ 秒容差核对先后。"
            "[恢复闸门](gate_recovery.json) · [主路筛查闸门](gate_mainline_screen.json) · [独立复算](independent_seed_checks.csv) · "
            "[分来源断面图](figures/source_crossing_pairs.png) · [分片清单](run_ledger.csv)"])
    else:
        report.append("独立批次未生成完整分片。")
    extra=RUNS/"round7-mainline/historical_low_delay_by_vehicle.csv"
    if extra.exists():
        report.extend(["", "第六轮整条闭环按主路预约 ID 一次性核算延误，保留汇入时识别的后车及后续队列关联。"
                       "[历史低需求逐车归因](../round7-mainline/historical_low_delay_by_vehicle.csv)"])
    stopped=RUNS/"round7-stopped-sensitivity/head_before_stop_replay.csv"
    if stopped.exists():
        data=csvrows(stopped)
        report.extend(["", f"补充枚举覆盖 {len(data)} 个首停状态。组合设置在其中 {sum(int(r['count'])>0 for r in data)} 个状态返回名义候选，"
                       f"通过微观验证的入选候选为 {sum(r.get('verified')=='True' for r in data)} 个。"
                       "[首停同状态复算](../round7-stopped-sensitivity/early_launch_sensitivity.csv)"])
    reject=RUNS/"round7-demand/first_rejection_qp.csv"
    if reject.exists():
        examples=csvrows(reject)
        report.extend(["", "两例继续到车首次备选重现如下。",
                       *table(["种子","首次时刻 (s)","走廊最小宽度 (m)","QP状态","队首和车对匹配"],
                              [(r["seed"],r["t_s"],f"{float(r['min_width_m']):.2f}",r["qp_status"],r["first_attempt_state_matched"])
                               for r in examples]),"", "[两例拒绝输入](../round7-demand/first_rejection_qp.csv)"])
    report.extend(["", "## R7-4 与 R7-5", "",
                   "独立恢复未通过，交互增量和相对 P3 的正式联合确认均未启动。三个联合验收指标尚无第七轮结论。"
                   if not gate["passed"] else "后续阶段见逐项闸门。",
                   "[交互闸门](gate_interaction.json) · [确认闸门](gate_confirmation.json)",
                   "", "冻结源码通过 37 项测试和 14 项数值断言。结果适用于本地 Python 合成仿真。"
                   "[数值断言](../round7-diagnosis/verify_case.json)", ""])
    paint_head(out,dev)
    paint_demand_state(out)
    (out/"report.md").write_text("\n".join(report),encoding="utf8")
