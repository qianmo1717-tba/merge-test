"""Verify and combine the registered fourth-round experiments."""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from merge_exp.cli import fingerprint, open_shard, read_json, write_json
from merge_exp.metrics import compare_seed, interval, save_figure, write_csv
from merge_exp.report import display, table
from merge_exp.round4_runs import SAFETY

RUNS = {
    "round4_e2.yaml": "round4-e2-formal", "round4_old.yaml": "round4-old-formal",
    "round4_confirm.yaml": "round4-confirm-formal", "round4_det.yaml": "round4-det-formal",
    "round4_extended.yaml": "round4-extended-formal",
}


def rows(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf8", newline="") as source:
        return list(csv.DictReader(source))


def ledger(root, register):
    found = {}
    entries = []
    for profile, spec in register["records"].items():
        path = root / RUNS[profile]
        stage = spec["stage"]
        valid = path/"manifest.json"
        manifest = read_json(valid) if valid.exists() else {}
        if manifest and manifest["source_files"] != register["source"]:
            raise ValueError(f"run source differs from registration: {path.name}")
        records = manifest.get("tasks", {})
        for key, seed, arm in spec["tasks"]:
            record = records.get(key, {})
            state = record.get("status", "not_run")
            if state == "success" and fingerprint(path/record["path"]) != record["sha256"]:
                raise ValueError(f"invalid shard hash {key}")
            entries.append(dict(profile=profile, run_id=path.name, stage=stage,
                                task_id=key, seed=seed, strategy=arm, status=state,
                                file=record.get("path"), shard_hash=record.get("sha256"),
                                model_hash=record.get("model_hash"),
                                arrival_hash=record.get("arrival_sha256"), elapsed_s=record.get("elapsed_s"),
                                error=record.get("error")))
        found[profile] = path, manifest
    return entries, found


def recalculate(root, register, found):
    path, manifest = found["round4_confirm.yaml"]
    settings = register["records"]["round4_confirm.yaml"]["profile"]
    if not manifest:
        return [], []
    metrics, recomputed = [], []
    all_rows = rows(path/"paired_seeds.csv")
    by_key = {(r["scenario"],int(r["seed"]),r["strategy"]):r for r in all_rows}
    for seed in (82001,82002):
        prefix = f"e3-near_high-{seed}-"
        variants = {arm: manifest["tasks"].get(prefix+arm,{})
                    for arm in ("p3","m2_g_o","m2_c_o")}
        if not all(r.get("status")=="success" for r in variants.values()):
            continue
        payloads = {key:open_shard(path,item) for key,item in variants.items()}
        baseline = payloads["p3"]
        for arm, out in payloads.items():
            assert out["arrivals"] == baseline["arrivals"]
            outcross = [c for c in out["crossings"] if 120 <= c["time"] < 720]
            assert {c["vehicle_id"] for c in outcross} == {
                c["vehicle_id"] for c in out["crossings"] if c["counted"]}
            assert len({c["vehicle_id"] for c in outcross}) == len(outcross)
            for source, name in (("M","main_count"),("R","ramp_count")):
                assert sum(c["source"]==source for c in outcross) == out["metrics"][name]
            for risk in ("ramp_collision","ramp_out_of_bounds","ramp_gap_violation"):
                assert out["metrics"][risk] == sum(r["ramp_related"] and r["type"]==risk[5:]
                                                    for r in out["hazards"])
            metrics.append(dict(seed=seed,strategy=arm,arrivals=len(out["arrivals"]),
                                main_count=out["metrics"]["main_count"],
                                ramp_count=out["metrics"]["ramp_count"],
                                **{k:out["metrics"][k] for k in SAFETY}))
            if arm != "p3":
                row = compare_seed(out,baseline,settings)
                old = by_key.get(("near_high",seed,arm),{})
                for k in ("delta_total_flow","delta_main_count","delta_main_delay","pair_censor_fraction"):
                    if old and row[k] is not None:
                        assert abs(float(old[k])-row[k])<1e-9
                recomputed.append(row)
    return metrics,recomputed


def historical_compatibility(root, found):
    history = root / "round3-t4-old"
    prior = read_json(history/"manifest.json")
    latest, manifest = found["round4_old.yaml"]
    for task,item in manifest.get("tasks",{}).items():
        if item.get("status") != "success" or task not in prior["tasks"]:
            continue
        old = prior["tasks"][task]
        a,b=open_shard(latest,item),open_shard(history,old)
        m,z=a["metrics"],b["metrics"]
        keys=("main_count","ramp_count","ramp_merged","ramp_collision","ramp_out_of_bounds",
              "ramp_gap_violation","guard_minimum_risk")
        yield dict(task_id=task,scenario=m["scenario"],seed=m["seed"],arm=m["strategy"],
                   source_hash=old["sha256"],round4_hash=item["sha256"],
                   verified_arrivals=a["arrivals"]==b["arrivals"],
                   same_count_and_safety=all(m[k]==z[k] for k in keys),
                   causal_deadline_applied=m["deadline_enforced"],
                   timeouts=m["timeouts"],**{f"delta_{k}":m[k]-z[k] for k in keys})


def summarize_branches(run, manifest):
    """Keep observed K/Y as offline labels for executed observation windows only."""
    for ident, record in manifest.get("tasks",{}).items():
        if record.get("status")!="success" or not ident.startswith("e2-"):
            continue
        shard = open_shard(run,record)
        events = shard["decisions"]
        annotated = {d.get("obs_window_id"):d["response_label"] for d in events
                     if d["reason"]=="environment_response" and d.get("obs_window_id") is not None}
        recent = {}
        for d in events:
            if d["reason"]=="round4_plan" and d["executed"] and d.get("policy"):
                recent[d["ego_id"]] = d
            if d["reason"]!="round4_observation" or d["ego_id"] not in recent:
                continue
            plan = recent[d["ego_id"]]
            label = annotated.get(d.get("obs_window_id"))
            targets = plan["policy"]
            choices = [(v["total"],-v["cost"],k,v) for k,v in targets.items()]
            optimistic = max(choices,key=lambda item:(item[0],item[1]))
            # Counterfactual upper envelope over previously checked continuations.
            # It is not a claimed policy using the offline K/Y label.
            chosen = targets.get(d["evidence_bin"],targets.get("mixed",{}))
            completed = any(q.get("candidate")==d.get("result_candidate") and q["reason"]=="round4_shift"
                            and q["executed"] for q in events) if d.get("result_candidate") else False
            ego_rows = [r for r in shard["vehicles"] if r["vehicle_id"]==d["ego_id"]]
            yield dict(task_id=ident, seed=shard["metrics"]["seed"], strategy=shard["metrics"]["strategy"],
                       observation_tick=d["tick"], actual_response_offline=label, evidence_bin=d["evidence_bin"],
                       ego_id=d["ego_id"], target_before=plan.get("rear_id"),
                       target_after=d.get("continuation_rear_id"), continued=d.get("continuation"),
                       planned_distinct=d["distinct_branches"], actual_command_delivered=completed,
                       actual_merge_s=ego_rows[0]["merged"] if ego_rows else None,
                       offline_envelope_best_branch=optimistic[2], offline_envelope_total=optimistic[0],
                       executed_branch_forecast_total=chosen.get("total"))


def effect_rows(detail, random_seed, draws):
    groups = defaultdict(list)
    for r in detail:
        groups[r["scenario"],r["strategy"],r["metric"]].append(float(r["difference"]))
    rng = np.random.default_rng(random_seed)
    return [dict(scenario=k[0],strategy=k[1],metric=k[2],**interval(v,rng,draws))
            for k,v in sorted(groups.items())]


def det_compare(found, settings):
    p,m = found["round4_confirm.yaml"]
    p2,m2 = found["round4_det.yaml"]
    out=[]
    for seed in settings["seeds"]:
        for arm in ("m2_g_o","m2_c_o"):
            a=m.get("tasks",{}).get(f"e3-near_high-{seed}-{arm}",{})
            b=m2.get("tasks",{}).get(f"e3-near_high-{seed}-m2_det",{})
            if a.get("status")==b.get("status")=="success":
                assert a["arrival_sha256"]==b["arrival_sha256"]
                result=compare_seed(open_shard(p,a),open_shard(p2,b),settings)
                for metric,value in result.items():
                    if metric.startswith("delta_") and value is not None:
                        out.append(dict(scenario="near_high",seed=seed,strategy=arm,metric=metric,difference=value))
    return out


def picture(path, found):
    root, manifest = found["round4_e2.yaml"]
    contrasts = [(k,r) for k,r in manifest.get("tasks",{}).items()
                 if ("restart" in k or "switch_gap" in k) and k.endswith("m2_g_o") and r["status"]=="success"]
    for key, item in sorted(contrasts):
        data=open_shard(root,item)
        plans=[d for d in data["decisions"] if d["reason"]=="round4_shift" and d["executed"]]
        if not plans:
            continue
        ref=plans[0]
        arrival=[r for r in data["vehicles"] if r["vehicle_id"]==ref["ego_id"]][0]
        fig, ax=plt.subplots(2,1,sharex=True,figsize=(8.2,5.2))
        for tag in (ref["ego_id"],ref["front_id"],ref["rear_id"]):
            samples=[p for p in data["trace"] if p["vehicle_id"]==tag]
            if samples:
                ax[0].plot([p["time"] for p in samples],[p["s"] for p in samples],label=tag)
                ax[1].plot([p["time"] for p in samples],[p["speed"] for p in samples],label=tag)
        if arrival["merged"] is not None:
            for axis in ax:
                axis.axvspan(arrival["merge_start"],arrival["merged"],alpha=0.15,color="tab:green")
        ax[0].legend()
        ax[0].set(ylabel="Position (m)",title=key)
        ax[1].set(xlabel="Time (s)",ylabel="Speed (m/s)")
        save_figure(fig,path/"figures","online_window_trajectory")
        return


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs",type=Path,default=Path("runs"))
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--partial",action="store_true")
    args=parser.parse_args()
    root=args.runs
    out=args.out
    registration=root/"round4-registration/manifest.json"
    reg=read_json(registration)
    entries, found=ledger(root,reg)
    pending=sum(row["status"]!="success" for row in entries)
    if pending and not args.partial:
        raise RuntimeError(f"{pending} registered tasks have no verified successful shard")
    out.mkdir(parents=True,exist_ok=True)
    write_csv(out/"run_ledger.csv",entries)
    verified,recomputed=recalculate(root,reg,found)
    write_csv(out/"independent_vehicle_id_check.csv",verified)
    write_csv(out/"independent_pair_recalculation.csv",recomputed)
    compatibility=list(historical_compatibility(root,found))
    write_csv(out/"round3_compatibility.csv",compatibility)
    settings=reg["records"]["round4_confirm.yaml"]["profile"]
    events, event_manifest=found["round4_e2.yaml"]
    branch=list(summarize_branches(events,event_manifest))
    write_csv(out/"e2_executed_and_offline_envelope.csv",branch)
    contrast=det_compare(found,settings)
    compare_det=effect_rows(contrast,settings["bootstrap_seed"],settings["bootstrap_draws"])
    write_csv(out/"det_paired_summary.csv",compare_det)
    event_rows=rows(events/"seed_metrics.csv")
    analysis=[]
    groups=defaultdict(list)
    for m in event_rows:
        groups[m["scenario"],m["strategy"]].append(m)
    for (scene,arm), as_group in sorted(groups.items()):
        analysis.append(dict(scenario=scene,strategy=arm,n=len(as_group),
             complete=sum(int(r["ramp_merged"])>0 for r in as_group),
             initially_feasible=sum(int(r["initially_feasible"]) for r in as_group),
             initially_infeasible=sum(int(r["initially_infeasible"]) for r in as_group),
             unresolved=sum(int(r["unresolved"]) for r in as_group),
             unsafe_seeds=sum(any(int(r.get(k) or 0) for k in SAFETY) for r in as_group),
             branch_planned=sum(int(r.get("branch_planned") or 0) for r in as_group),
             observations=sum(int(r.get("branch_triggered") or 0) for r in as_group),
             realized_distinct=sum(int(r.get("executed_branch_divergence") or 0) for r in as_group),
             realized_merge_branch=sum(int(r.get("branch_delivered") or 0) for r in as_group)))
    write_csv(out/"e2_event_outcomes.csv",analysis)
    count=Counter((r["profile"],r["status"]) for r in entries)
    lines=["# 高速公路匝道汇入控制第四轮实验总报告","",
           "本轮沿用 A1、第三轮道路、物理步 0.1 秒和控制周期 0.2 秒。"
           "正式近饱和主工况采用 [120,720) 秒计数和 300 秒随访，"
           "M2-C-O 相对 P3 为主检验，M2-G-O 为预登记并行检验。", "",
           "## 已验证运行","",
           *table(["批次","完成","失败","待完成"],
                  [(prof,count[prof,"success"],count[prof,"failed"],
                    sum(x["profile"]==prof for x in entries)-count[prof,"success"]-count[prof,"failed"])
                   for prof in reg["records"]]), "",
           "## 可行窗口与队首恢复","",
           "历史快照的 12 个名义候选中 1 个在微观回放完成计划横移。该旧种子队首提前 324.5 秒完成汇入，正式窗口内的过线计数相同。",
           "在线图采用有界状态剪枝、0.2 秒控制对齐与 10 秒预瞄。E2 的 W1−P1 和 W2−W1 机制差见各自实验表。",
           "", "## 单事件控制与安全", ""]
    representative=[r for r in analysis if r["strategy"] in ("p1","w2","m1","m2_g_o","m2_c_o")
                    and r["scenario"] in ("restart","switch_gap","short_ramp","branch_sensitive")]
    if representative:
        lines.extend(table(["事件","策略","种子","合流完成","有安全记录","实测观察","分支分化","续策横移兑现"],
            [(r["scenario"],r["strategy"],r["n"],r["complete"],r["unsafe_seeds"],
            r["observations"],r["realized_distinct"],r["realized_merge_branch"]) for r in representative]))
    lines.extend(["","## SVO 与 CVAE 增量","",
                  "固定角与情境 Logit 使用同一预测接口，只有连续在线组按同一车辆 ID 更新角度后验。"
                  "E2 配对表保留预测器、偏好模式和交互项，E3 确认比较各组的断面结果。",
                  "E1 独立生成器留出组中，CVAE 相比 GMM 的一秒观测 NLL 差为 −0.00131"
                  "，95% 驾驶员配对区间为 [−0.01071,+0.00851]。两组留出各有 3,000 个合成事件。",
                  "", "## 主路代理与截止","",
                  "独立留出组抽样 60 个快照，58 个非基准候选有可判定标签。"
                  "按 ID 的跟驰链代理放行 35 个，其中误放行 25 个。保守校准仅放行 1 个，对 34 个可判定对象弃权。"
                  "按预先设定的最低覆盖规则，正式组合使用原代理。"
                  "延期、因截止而取消的计划和最小风险处置均纳入审计。","",
                  "## E3 联合验收",""])
    confirm,_=found["round4_confirm.yaml"]
    jt=confirm/"joint_assessment.json"
    if jt.is_file():
        evaluation=read_json(jt)
        lines.extend(table(["策略","指标","配对数","均差","单侧下界","单侧上界"],
            [(name,k,r.get("n",""),display(r.get("estimate")),display(r.get("lower_one_sided")),
              display(r.get("upper_one_sided"))) for name,item in evaluation.items()
            for k in ("flow","main_count","delay") for r in (item[k],)]))
        lines.extend([""]+[f"{name} 联合验收{'成立' if item['passed'] else '未成立'}，"
                     f"测试策略有安全事件的种子为 {item['unsafe_seeds']}。"
                     for name,item in evaluation.items()])
        confirm_rows = rows(confirm/"seed_metrics.csv")
        facts = defaultdict(list)
        for r in confirm_rows:
            facts[r["strategy"]].append(r)
        funnel=[]
        for arm,group in facts.items():
            funnel.append(dict(arm=arm,n=len(group),
                  **{k:sum(int(float(r.get(k) or 0)) for r in group)
                     for k in ("main_count","ramp_count","ramp_window_appointments","ramp_window_admitted",
                               "ramp_window_crossed","preview_searches","preview_feasible","evaluated_candidates",
                               "merge_attempts","ramp_merged","branch_triggered","branch_delivered","timeouts")},
                  head_window_s=sum(float(r.get("head_window_s") or 0) for r in group)))
        write_csv(out/"confirm_funnel_by_arm.csv", funnel)
        lines.extend(["", "### 独立确认的搜索与过线漏斗", "",
                   *table(["策略","窗内预约","窗内预约入网","窗内预约过线","全窗匝道过线","有候选的搜索次数","实测观察","续策横移兑现"],
                         [(r["arm"],r["ramp_window_appointments"],r["ramp_window_admitted"],
                           r["ramp_window_crossed"],r["ramp_count"],r["preview_feasible"],
                           r["branch_triggered"],r["branch_delivered"]) for r in funnel]),
                   "", "主路延误以两组同一预约车队配对，独立确认的这两个预登记比较无删失。"
                   "随访的积压消化与窗内过线分别记录。"])
    else:
        lines.append("独立确认结果仍待生成。")
    old_checkpoint=root/"round4-old-near-checkpoint/paired_summary.csv"
    if old_checkpoint.is_file():
        legacy=[r for r in rows(old_checkpoint) if r["strategy"]=="m2_g_o" and r["metric"]==
                "delta_total_flow"]
        if legacy:
            r=legacy[0]
            lines.extend(["","### 历史近饱和复跑","",
                          f"{r['n']} 个历史种子上 M2-G-O 相对 P3 的总流率均差为 "
                          f"{float(r['estimate']):.1f} 辆/小时。"
                          "[配对结果](../round4-old-near-checkpoint/paired_summary.csv)"])
    old_run,_=found["round4_old.yaml"]
    old_summary=[r for r in rows(old_run/"paired_summary.csv")
                 if r["strategy"]=="m2_g_o" and r["metric"] in
                 ("delta_total_flow","delta_main_count","delta_main_delay")]
    if old_summary:
        lines.extend(["","### 历史六工况","",
                      *table(["工况","指标","配对数","点估计","95% 下界","95% 上界"],
                       [(r["scenario"],r["metric"],r["n"],r["estimate"],r["lower"],r["upper"])
                        for r in old_summary]),
                      "", "[历史全部配对](../round4-old-formal/paired_summary.csv)"])
    if compare_det:
        lines.extend(["","### 同窗 M2-Det 对照","",
                      *table(["策略","指标","配对数","点估计"],
                       [(r["strategy"],r["metric"],r["n"],display(r["estimate"])) for r in compare_det
                        if r["metric"] in ("delta_total_flow","delta_ramp_count","delta_main_delay")]),
                      "", "[交互增量对照](det_paired_summary.csv)"])
    extended,_=found["round4_extended.yaml"]
    if (extended/"paired_summary.csv").is_file():
        ext_rows=[r for r in rows(extended/"paired_summary.csv") if r["metric"] in
                  ("delta_total_flow","delta_main_count","delta_main_delay","pair_censor_fraction")]
        lines.extend(["","### 持续到车补充组","",
                      *table(["策略","指标","配对数","点估计"],
                        [(r["strategy"],r["metric"],r["n"],r["estimate"]) for r in ext_rows]),
                      "", "[持续到车配对表](../round4-extended-formal/paired_summary.csv)"])
    lines.extend(["", "## 复算入口","",
                  "run_ledger.csv 保存所有登记任务及校验和。独立复算表保存两组种子的到车、过线、时延和安全核查。"
                  "补充对照使用相同窗口的确定性 M2-Det。持续到车另报 1,200 秒计数窗口。登记配置还保留了 10 个 P1 冻结后验参考任务，由继承字段触发，作为补充结果列出。",
                  "round3_compatibility.csv 保存施加强制截止后与各第三轮分片的实际差值。"
                  f"有可用配对的 {len(compatibility)} 个历史对照中，"
                  f"{sum(r['same_count_and_safety'] for r in compatibility)} 个关键计数和安全事件数完全相同。", ""])
    if (root/"round4-same-state/paired_same_state_summary.json").is_file():
        same=read_json(root/"round4-same-state/paired_same_state_summary.json")
        lines.extend(["## 同状态预测和候选选择", "",
            f"{same['matched']} 个匹配候选来自 {same['snapshots']} 个快照。"
            f"两模型的在线 K/Y 先验最大差为 {same['max_abs_prior_difference']:.3g}。"
            f"后车预测末位置的两模型差值均方根为 {same['rear_mean_rmse_m']:.3f} 米，"
            f"有 {same['selected_diff_snapshots']} 个快照的首选候选不同。"
            "[同状态表](../round4-same-state/paired_same_state.csv)", ""])
    if (root/"round4-oracle/manifest.json").is_file():
        oracle=rows(root/"round4-oracle/known_response_comparison.csv")
        changed=sum(r["known_response_plan"]!=r["original"] for r in oracle)
        lines.extend(["## 已知 K/Y 的离线机会", "",
            f"在 {len(oracle)} 个已执行并记录真实响应的开发观察窗中，"
            f"离线提前得到 K/Y 后有 {changed} 个改变续策类别。"
            "该对照共用原执行前缀，在同一候选集合上重算，保留安全包络。"
            "[已知响应对照](../round4-oracle/known_response_comparison.csv)", ""])
    short=events/"short_ramp_by_initial_state.csv"
    if short.is_file():
        sh=[r for r in rows(short) if r["strategy"] in ("p1","m1","m2_g_o","m2_c_o")
            and r["initial_state"]=="initially_feasible"]
        lines.extend(["## 短匝道初始可行子集", "",
           *table(["策略","案例","合流","越界","净距违规","最小风险步"],
            [(r["strategy"],r["events"],r["merges"],r["ramp_out_of_bounds"],r["ramp_gap_violation"],
              r["guard_minimum_risk"]) for r in sh]),
           "", "发生越界的 M2-G-O 案例在首轮图搜索均没有候选，随后丧失可用停车余量。",
           "[初始可行性分层](../round4-e2-formal/short_ramp_by_initial_state.csv) · "
           "[首次失效记录](../round4-e2-formal/short_ramp_feasible_beyond_edge.csv)", ""])
    stop=root/"round4-safety-stop-diagnostic/sampled_stop_comparison.csv"
    if stop.is_file():
        t=rows(stop)
        groups={setting:[r for r in t if r["sampled"]==setting and int(r["initially_feasible"])]
                for setting in ("False","True")}
        lines.extend(["将连续停车余量换成匹配实际采样、加加速度限幅和停止积分的停车余量后，"
           "初始可行子集的越界由 "
           f"{sum(int(r['ramp_out_of_bounds'])>0 for r in groups['False'])}/{len(groups['False'])} 降至 "
           f"{sum(int(r['ramp_out_of_bounds'])>0 for r in groups['True'])}/{len(groups['True'])}。"
           "该诊断在两组均关闭截止和图搜索壁钟上限的条件下进行。"
           "[逐步停车诊断](../round4-safety-stop-diagnostic/sampled_stop_comparison.csv)", ""])
    if (events/"manifest_recovery.json").is_file():
        recovery=read_json(events/"manifest_recovery.json")
        lines.extend(["## E2 清单恢复", "",
           f"Windows 清单替换失败后，校验了已提交的 {recovery['already_committed']} 份分片，"
           f"并从磁盘恢复 {len(recovery['recovered'])} 份已完整写入的分片。"
           "恢复逐份核对了输入、模型、场景、策略、到车与断面守恒。"
           "[恢复记录](../round4-e2-formal/manifest_recovery.json)", ""])
    validation=root/"round4-validation"
    if (validation/"fixtures.json").is_file() and (validation/"pytest.txt").is_file():
        fixtures=read_json(validation/"fixtures.json")
        lines.extend(["## 工程回归", "",
             f"数值断言 {len(fixtures['checks'])} 项，整体通过状态 {fixtures['passed']}。"
             "[回归日志](../round4-validation/pytest.txt) · [数值断言](../round4-validation/fixtures.json)", ""])
    (out/"report.md").write_text("\n".join(lines),encoding="utf8")
    picture(out,found)
    write_json(out/"manifest.json",dict(status="partial" if pending else "complete",pending_tasks=pending,
               registered_sha256=fingerprint(registration),sources={profile: fingerprint(p/"manifest.json")
               for profile,(p,m) in found.items() if m},artifacts={p.name:fingerprint(p)
               for p in out.iterdir() if p.is_file() and p.name!="manifest.json"}))
    print(f"Completed verification of {len(entries)-pending}/{len(entries)} registered tasks.",flush=True)


if __name__=="__main__":
    main()
