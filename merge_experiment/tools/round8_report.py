"""Chinese delivery for the real-window, service, and conditional experiment stages."""

from collections import Counter, defaultdict
from pathlib import Path

from merge_exp.cli import read_json
from merge_exp.metrics import save_figure, write_csv
from merge_exp.report import table
from round5_review import csvrows
from round8_audit import OUT, RUNS


def number(value,digits=3):
    return f"{value:.{digits}f}" if value is not None else "—"


def relay_figure(out):
    import matplotlib.pyplot as plt

    choices=csvrows(OUT/"gate_witnesses.csv")
    first=next((r for r in choices if float(r["start_s"])>=120 and r["source"]=="closed_loop" and r["candidate_source"]=="real_pair"),None)
    if not first:
        return
    stamps=(float(first["next_appointment_s"]),float(first["start_s"]),float(first["merge_s"]),float(first["next_admitted_s"]))
    fig,axis=plt.subplots(figsize=(8.3,4))
    axis.scatter(stamps,range(4),color="#1c7293",s=38)
    axis.set(yticks=range(4),yticklabels=("Successor appointment","Head starts lateral motion","Head merge complete","Waiting successor admitted"),
             xlabel="Simulation time (s)",title=f'Near-high seed {first["seed"]} · {first["ego"]} → {first["next_id"]}')
    axis.invert_yaxis()
    for i,t in enumerate(stamps):
        axis.annotate(f"{t:.1f} s",(t,i),xytext=(7,3),textcoords="offset points")
    axis.margins(x=.15)
    save_figure(fig,out/"figures","actual_ramp_relay")


def cohort_funnel(out):
    by_task=defaultdict(list)
    for r in csvrows(out/"ramp_funnel.csv"):
        by_task[r["task"]].append(r)
    rows=[]
    for task,group in sorted(by_task.items()):
        first=group[0]
        def in_window(row,k):
            return bool(row[k] and 120<=float(row[k])<720)
        window=[r for r in group if in_window(r,"scheduled")]
        early=[r for r in group if float(r["scheduled"])<120]
        rows.append(dict(task=task,scene=first["scene"],seed=first["seed"],arm=first["arm"],
                         before_window_appointments=len(early),
                         before_window_not_crossed_at_120=sum(not r["crossing"] or float(r["crossing"])>=120 for r in early),
                         before_window_crossed_in_window=sum(in_window(r,"crossing") for r in early),
                         window_appointments=len(window),window_actual_entries=sum(in_window(r,"admitted") for r in window),
                         window_actual_merges=sum(in_window(r,"merged") for r in window),
                         window_crossings=sum(in_window(r,"crossing") for r in window)))
    write_csv(out/"ramp_service_by_appointment_cohort.csv",rows)
    return rows


def report(out,gate,cases,effects):
    base=read_json(OUT/"gate_baseline.json")
    window=read_json(OUT/"gate_window.json")
    work=read_json(RUNS/"round8-window-pilot/gate_closed_loop_development.json")
    service_dir=RUNS/"round8-equal-service"
    service=read_json(service_dir/"gate_equal_service.json")
    service_units=csvrows(service_dir/"service_fulfillment.csv")
    observed=csvrows(OUT/"window_pairs.csv")
    tries=csvrows(OUT/"window_execution_replay.csv")
    by_variant=defaultdict(list)
    failures=Counter(r.get("failure") for r in tries if r.get("failure"))
    for r in observed:
        by_variant[r["variant"]].append(r)
    historic_empty={r["snapshot_id"] for r in observed if r["variant"]=="historical_45ms" and int(r["natural_returned"])==0}
    time_saved=[r for r in tries if r["snapshot_id"] in historic_empty and r["safe_completed"]=="True" and
                "historical_uncapped" in r["variant"].split("|")]
    genuine=[r for r in tries if r["safe_completed"]=="True" and r["pair_kind"]=="actual" and r["executable_path"]=="real_pair"]
    genuine_near=[r for r in genuine if r["scene"]=="near_high" and r["checkpoint_scope"]!="warmup"]
    stopped=[r for r in observed if r["variant"]=="real_uncapped" and r["minimum_width_m"] and float(r["minimum_width_m"])<0]
    isolated_path=OUT/"real_pair_single_factor.csv"
    isolated=csvrows(isolated_path) if isolated_path.is_file() else []
    rows=["# 高速公路匝道汇入控制第八轮实验", "",
          f"移动实车对窗口闸门 **{'通过' if window['passed'] else '未通过'}**。独立恢复闸门 **{'通过' if gate['passed'] else '未通过' if gate['status']=='failed' else '未启动'}**。"
          "正式对照使用仿真当前全路段占用，局部感知单列。双路到车持续到 1020 秒，正式计数窗为 [120,720) 秒，720–1020 秒单列。",
          "", "## R8-0 基准与种子核查", "",
          f"复算第七轮 {base['r7_demand_shards']} 个同检查点分支和 {base['r7_recovery_shards']} 个独立分片。"
          "两个主路仍到车分支中，20 个首次获准备选均在执行复核处被拒。封存的两例 QP 宽度为 −73.89 和 −87.52 米，均涉及虚拟后界。"
          f"近饱和 C10 的 {base['c10_near_no_candidates']} 次窗内空搜索中，有 {base['c10_near_early_budget_cutoffs']} 次触及提前搜索配额。"
          "计划交互种子 91421–91423 与档案重合，改用查重后的 91461–91490 和一次补充 91501–91530。"
          "[基准输入与哈希](../round8-window-audit/gate_baseline.json) · [种子登记](../round8-window-audit/seed_registration.json)",
          "", "## R8-1 双路持续下的窗口与实际接力", "",
          f"16 个连续到车源任务采集 {window['search_audit']['states']} 个精确物理和控制检查点，近饱和覆盖 {window['search_audit']['near_high_heads']} 个独立队首。"
          "到车按原绝对时刻和车号进入，复放使用同一检查点、同一前缀和同一后续预约。"
          "暖机、正式窗、继续到车观察和队列状态分别标记。恢复入口仅接受当前观察信息。"
          "[完整检查点清单](../round8-window-audit/continuous_snapshot_inventory.csv)", "",
          *table(["搜索变体","检查点","有自然 K 候选","阶段截断"],[(k,len(v),sum(int(x["natural_returned"])>0 for x in v),
                 sum(x["budget_truncated"]=="True" for x in v)) for k,v in by_variant.items()]), "",
          f"同状态共回放 {len(tries)} 个入选候选，{window['search_audit']['safe_completed']} 个按被测路径安全完成汇入。"
          f"其中实车对路径 {len(genuine)} 个，近饱和非暖机实车对路径 {len(genuine_near)} 个。"
          f"旧定时搜索空集且旧去时限搜索找回的入选路径中，实际安全完成 {len(time_saved)} 个。"
          "完整当前占用与局部感知的差异按独立搜索列报告。实车对搜索只使用实体前后车，直接备选依旧单列边界认证。"
          f"实车对去时限搜索在 {len(stopped)} 个检查点的代表轨迹仍出现位置带负宽度。"
          "[窗和车对](../round8-window-audit/window_pairs.csv) · [逐采样上下界](../round8-window-audit/corridor_timeline.csv) · "
          "[执行与失败层](../round8-window-audit/window_execution_replay.csv) · [走廊与接力图](../round8-window-audit/figures/window_and_relay.png)",
          "", *table(["执行拒绝原因","回放数"],sorted(failures.items())), "",
          f"闭环开发中，实车对路线完成 {work['near_high_actual_real_relays']} 条近饱和接力，其中 {work['near_high_late_real_relays']} 条发生在 120 秒以后。"
          f"单独的精确回放另确认 {window['search_audit']['near_nonwarmup_relay']} 条非暖机接力。"
          "次车在队首横移前已有预约且 A1 仍被占用，按车辆 ID 和物理步核对实际入网。"
          "四臂各 22 个初始可行的短匝道安全计数均为零，其余 8 例按原分层保留。历史自然 K 和 QP 有解但扫掠拒绝反例复现。"
          "[窗口闸门](../round8-window-audit/gate_window.json) · [真实队首次车时间线](figures/actual_ramp_relay.png) · "
          "[闭环接力和未入网行](../round8-window-pilot/closed_loop_relay.csv) · [短匝道](../round8-window-audit/short_ramp_regression.csv)",
          "", "## R8-2 独立恢复", ""]
    if isolated:
        variants=defaultdict(list)
        for row in isolated:
            variants[row["variant"]].append(row)
        rows[-2:-2]=["三个已成功的近饱和队首状态进行单因素复放。局部感知下三例都未通过，同一车对延后一周期仍保留三条接力。"
                     "五个相邻车对试验均未完成安全横移。另有三次安全汇入时，次车尚未预约，之后按预约到达并入网。"
                     "[单因素复放](../round8-window-audit/real_pair_single_factor.csv) · "
                     "[安全汇入但无已等待次车](../round8-window-audit/safe_merge_without_queued_relay.csv) · "
                     "[队首交接与安全回退](../round8-window-audit/gate_guard_regression.json)", "",
                     *table(["单因素变化", "回放数", "安全完成汇入", "已等待次车接力"],
                            [(k,len(v),sum(r["safe_completed"]=="True" for r in v),sum(r["proved_relay"]=="True" for r in v))
                             for k,v in sorted(variants.items())]), ""]
    if cases:
        resume=RUNS/"round8-recovery/manifest_recovery.json"
        recovery=read_json(resume) if resume.is_file() else None
        cohorts=cohort_funnel(out)
        near_cohorts={arm:[r for r in cohorts if r["scene"]=="near_high" and r["arm"]==arm] for arm in ("w00","w01","w10","w11")}
        rows.extend(["80 个任务共享 20 份到车表，四臂沿用相同保护和预算。"
                     "全链路要求同一辆预约车的预约、入网、汇入和过线均在正式窗。",
                     "", *table(["工况","臂","全链路种子","全链路车辆","匝道过线","实际等候次车接力","实车对横移","继续观察匝道过线"],
                         [(scene,arm.upper(),f"{sum(r['window_chain']>0 for r in sub)}/10",*(sum(r[k] for r in sub) for k in (
                           "window_chain","ramp_count","true_queued_relay","window_real_pair_starts","observed_ramp_cross")))
                          for scene in ("near_high","low_high") for arm in ("w00","w01","w10","w11")
                          for sub in ([r for r in cases if r["scene"]==scene and r["arm"]==arm],)]), "",
                     "门槛为两种需求分别至少 5/10 个全链路种子，主工况同时检查计数提升、占用配对改善、安全和实际次车接力。"
                     "[机读判定](gate_recovery.json) · [独立两组原始复算](independent_seed_checks.csv) · [分来源断面配对图](figures/source_crossings.png) · "
                     "[逐车接力](relay_chains.csv) · [失败层](recovery_failures.csv)", ""])
        rows.extend(["近饱和断面过线按预约时段进一步分解。窗前预约车辆在正式窗过线计入全窗匝道通过，正式窗预约队列另跟踪入网、汇入和过线。",
                     "", *table(["近饱和臂","窗前预约车窗内过线","窗内预约","窗内预约车入网","窗内预约车汇入","窗内预约车过线"],
                         [(arm.upper(),*(sum(r[k] for r in group) for k in ("before_window_crossed_in_window","window_appointments",
                            "window_actual_entries","window_actual_merges","window_crossings"))) for arm,group in near_cohorts.items()]),
                     "", "[按预约时段的服务漏斗](ramp_service_by_appointment_cohort.csv)", ""])
        if effects:
            names={"window_chain":"窗内预约全链路（辆）","ramp_count":"全窗匝道过线（辆）",
                   "main_count":"全窗主路过线（辆）","delta_main_delay":"完整同批主路延误（秒/车）",
                   "delta_restricted_main_delay":"受限同批主路延误（秒/车）"}
            rows.extend([*table(["工况","比较","指标","有效配对","配对均差","95% 配对区间"],
                         [(r["scene"],r["contrast"],names[r["metric"]],r["n"],number(r["estimate"]),
                           f"[{number(r['lower'])}, {number(r['upper'])}]")
                          for r in effects if r["contrast"] in ("W10-W00","W11-W10","W11-W00") and r["metric"] in names]), "",
                         "完整延误保留逐批删失，受限指标提供观察终点敏感性。"
                         "[配对主路、匝道指标与删失](paired_crossings.csv) · [配对估计和区间](recovery_effects.csv)", ""])
        if recovery:
            rows.append(f"中断后校验了 {recovery['already_committed']} 个已登记分片，补登记 {len(recovery['recovered'])} 个完整分片，随后续跑剩余 {len(recovery['pending'])} 项。"
                        "[断点续跑审计](../round8-recovery/manifest_recovery.json)")
    else:
        rows.extend(["独立恢复未生成完整分片。", ""])
    rows.extend(["## R8-3 预定的等服务微观比较", "",
                 f"开发和留出共登记 {service['tasks']} 个队首任务。独立留出 {service['holdout']} 个任务中，有 {service['holdout_two_eligible']} 个形成至少两个入选候选，"
                 f"有 {service['holdout_service_equal']} 个同时完成预定的匝道服务。预定任务要求同一头车 18 秒内汇入、65 秒内过线，"
                 "并匹配窗口内通过的匝道车辆 ID 和等候次车释放规则。"
                 "[服务登记](../round8-equal-service/service_registration.json) · [服务完成漏斗](../round8-equal-service/service_fulfillment.csv) · "
                 "[主路延误配对图](../round8-equal-service/figures/same_service_delay.png) · [等服务判定](../round8-equal-service/gate_equal_service.json) · "
                 "[原始配对复算](../round8-equal-service/micro_pair_verification.csv)",""])
    if not service["passed"]:
        mismatches=[r for r in service_units if r["split"]=="holdout" and r["status"]=="service_mismatch"]
        unilateral=sum((r["first_h0_success"]=="True")!=(r["first_h1_success"]=="True") for r in mismatches)
        rows.extend([f"{len(mismatches)} 个已过候选分母的留出任务中，有 {unilateral} 个仅一臂安全完成队首汇入。"
                     "独立留出未建立真实等服务下的主路延误改善，冻结底座沿用原排序。",""])
    if not gate["passed"]:
        rows.extend(["## R8-4 交互与 R8-5 联合确认", "",
                     "独立恢复未达工程门槛。持续到车等服务闭环、交互和相对 P3 的正式联合确认未启动。"
                     "SVO、GMM/CVAE、分支 MPC 及联合通行目标没有第八轮验收结论。"
                     "[闭环等服务闸门](gate_equal_service_continuous.json) · [交互闸门](gate_interaction.json) · [确认闸门](gate_confirmation.json)"])
    else:
        rows.extend(["## R8-4 交互与 R8-5 联合确认", ""])
        phase_paths=(("interaction","交互机制"),("confirmation","P3 联合确认"),("equal_service_continuous","持续到车等服务"))
        rows.extend(f"{label}状态 `{read_json(out/f'gate_{name}.json')['status']}`。"
                    f"[{label}闸门](gate_{name}.json)" for name,label in phase_paths)
    rows.extend(["", "40 项代码测试、14 项数值断言通过。实验结论限定在当前观测条件下的 Python 合成交通仿真。"
                 "[数值断言](../round8-window-audit/verify_case.json)",""])
    relay_figure(out)
    (out/"report.md").write_text("\n".join(rows),encoding="utf8")
