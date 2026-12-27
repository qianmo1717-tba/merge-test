"""Verify recovery batches, decide the gate and generate the round-five report."""

import argparse
from collections import defaultdict
import csv
from pathlib import Path

import numpy as np

from merge_exp.cli import fingerprint, open_shard, read_json, write_json
from merge_exp.metrics import compare_seed, save_figure, write_csv
from merge_exp.report import table
from merge_exp.round5_stop import frozen_labels, SAFETY

ROOT=Path(__file__).resolve().parents[1]
RUNS=ROOT/"runs"
IDS=("round5-stop-smoke","round5-stop","round5-recovery-dev","round5-recovery-dev-v2",
     "round5-recovery-dev-v3","round5-recovery")


def csvrows(path):
    with path.open(encoding="utf8",newline="") as stream:
        return list(csv.DictReader(stream))


def actual_results(path, registered):
    data=read_json(path/"manifest.json")
    config=registered["configuration"]
    assert data["source_files"]==registered["code"]
    for m in ("model","cvae"):
        info=data["stages"]["calibrate"][m]
        assert fingerprint(path/info["path"])==info["sha256"]
    groups=defaultdict(dict)
    case_rows, safety_rows, lead, arrival_checks, primary_pairs=[],[],[],[],[]
    labels=frozen_labels(ROOT)
    for stage, matrix in registered["tasks"].items():
        if data["stages"][stage]["status"]!="success":
            raise ValueError(f"missing recovery stage {stage}")
        for task, seed, arm in matrix:
            record=data["tasks"][task]
            assert record["status"]=="success" and fingerprint(path/record["path"])==record["sha256"]
            out=open_shard(path,record)
            m=out["metrics"]
            assert (m["seed"],m["strategy"])==(seed,arm)
            scene=m["scenario"]
            groups[(stage,scene,seed)][arm]=out
            if stage=="e2":
                safety_rows.append(dict(task=task,seed=seed,arm=arm,initial_class=labels[seed],
                        **{k:m[k] for k in (*SAFETY,"guard_minimum_risk","guard_no_safe_action","timeouts","ramp_merged")}))
                continue
            count=[r for r in out["crossings"] if 120<=r["time"]<720]
            assert len({r["vehicle_id"] for r in count})==len(count)
            assert count==[r for r in out["crossings"] if r["counted"]]
            for lane,k in (("M","main_count"),("R","ramp_count")):
                assert sum(r["source"]==lane for r in count)==m[k]
            for k in SAFETY[:3]:
                assert sum(r["ramp_related"] and r["type"]==k[5:] for r in out["hazards"])==m[k]
            trips=sorted((r for r in out["vehicles"] if r["source"]=="R"),key=lambda r:r["scheduled"])
            cohort=[r for r in trips if 120<=r["scheduled"]<720]
            chain=sum(all(r[k] is not None and 120<=r[k]<720 for k in ("admitted","merged","crossing"))
                      for r in cohort)
            occupancy=[r["head_window_s"] for r in trips if r.get("head_window_s",0)>0]
            groups_by_ego=defaultdict(list)
            for d in out["decisions"]:
                groups_by_ego[d["ego_id"]].append(d)
            for ix,r in enumerate(trips):
                if r["admitted"] is None:
                    continue
                events=groups_by_ego[r["vehicle_id"]]
                low=[e for e in events if e["reason"]=="round5_restart_trigger" and e["ego_speed"]<=1.0]
                plans=[e for e in events if e["reason"]=="round4_plan" and e["executed"]]
                shifts={e.get("candidate"):e for e in events if e["reason"]=="round4_shift" and e["executed"]}
                record=[(e,p,shifts[p["candidate"]]) for p in plans for e in low
                        if 0<=p["tick"]-e["tick"]<=20 and p["candidate"] in shifts]
                next_entry=trips[ix+1]["admitted"] if ix+1<len(trips) else None
                merged=r["merged"]
                if record and merged is not None and next_entry is not None:
                    e,p,s=record[0]
                    if e["tick"]*.1<=p["tick"]*.1<=s["tick"]*.1<merged<=next_entry:
                        lead.append(dict(task=task,scene=scene,seed=seed,arm=arm,vehicle_id=r["vehicle_id"],
                                 low_speed_tick=e["tick"],plan_tick=p["tick"],shift_tick=s["tick"],merge_s=merged,
                                 next_id=trips[ix+1]["vehicle_id"],next_admitted=next_entry))
            case_rows.append(dict(task=task,scene=scene,seed=seed,arm=arm,appointments=len(cohort),
                                  window_chain=chain,ramp_count=m["ramp_count"],main_count=m["main_count"],
                                  head_median_s=float(np.median(occupancy)) if occupancy else None,
                                  head_window_s=m["head_window_s"],longest_head_s=m["head_longest_window_s"],
                                  graph_ms_p95=m["graph_p95_ms"],total_ms_p95=m["end_to_end_p95_ms"],
                                  **{k:m[k] for k in (*SAFETY,"guard_minimum_risk","timeouts")}))
    for (stage,scene,seed), variants in sorted(groups.items()):
        keys={r["arrival_sha256"] for r in variants.values()}
        baseline=variants["d00"]
        assert len(keys)==1 and all(o["arrivals"]==baseline["arrivals"] for o in variants.values())
        arrival_checks.append(dict(stage=stage,scene=scene,seed=seed,arms=len(variants),arrival_hash=keys.pop()))
        if stage=="e3":
            primary_pairs.append(compare_seed(variants["d11"],baseline,config))
    return case_rows,safety_rows,lead,arrival_checks,primary_pairs


def decide(cases, safety, restart, audit):
    groups=defaultdict(dict)
    for r in cases:
        groups[r["scene"],r["seed"]][r["arm"]]=r
    scene_checks={}
    paired=[]
    for scene in sorted({r["scene"] for r in cases}):
        subset=[g for (sc,_),g in sorted(groups.items()) if sc==scene]
        paired.extend(dict(scene=scene,seed=g["d11"]["seed"],**{
            f"delta_{k}":g["d11"][k]-g["d00"][k]
            if g["d11"][k] is not None and g["d00"][k] is not None else None
            for k in ("window_chain","ramp_count","main_count","head_median_s","head_window_s")}) for g in subset)
        current=[r for r in paired if r["scene"]==scene]
        head=[r["delta_head_median_s"] for r in current if r["delta_head_median_s"] is not None]
        facts=dict(pairs=len(subset),seed_chain=sum(g["d11"]["window_chain"]>0 for g in subset),
                   chain_delta=sum(r["delta_window_chain"] for r in current),
                   ramp_delta=sum(r["delta_ramp_count"] for r in current),
                   median_head_difference_s=float(np.median(head)) if head else None,
                   head_pairs=len(head),unsafe=sum(any(g["d11"][k] for k in SAFETY) for g in subset))
        checks={"ten_pairs":facts["pairs"]==10,"five_full_chain_seeds":facts["seed_chain"]>=5,
                "appointment_chain_improved":facts["chain_delta"]>0,"full_window_ramp_improved":facts["ramp_delta"]>0,
                "head_median_improved":len(head)==10 and facts["median_head_difference_s"]<0,
                "four_safety_counters_zero":facts["unsafe"]==0}
        scene_checks[scene]=dict(**facts,checks=checks)
    feasible=[r for r in safety if r["arm"]=="d11" and r["initial_class"]=="initially_feasible"]
    valid_short=len(feasible)==22 and all(not any(r[k] for k in SAFETY) for r in feasible)
    verified=int(audit["verified_natural_ks"])
    restart_count=sum(r["arm"]=="d11" for r in restart)
    passed=all(all(r["checks"].values()) for r in scene_checks.values()) and len(scene_checks)==2
    passed=bool(passed and verified and restart_count and valid_short)
    return dict(status="pass" if passed else "failed",passed=passed,scenes=scene_checks,
                verified_natural_ks=verified,restart_through_next_entry=restart_count,
                short_ramp_passed=valid_short,short_ramp_n=len(feasible),
                interaction_and_confirmation="allowed" if passed else "not_started"),paired


def plot(out,pairs):
    import matplotlib.pyplot as plt

    fig,axes=plt.subplots(1,2,figsize=(9,4.1),sharey=True)
    for ax,scene in zip(axes,("near_high","low_high")):
        q=[r for r in pairs if r["scene"]==scene]
        x=np.arange(len(q))
        ax.bar(x-0.19,[r["delta_main_count"] for r in q],width=.37,label="Mainline")
        ax.bar(x+0.19,[r["delta_ramp_count"] for r in q],width=.37,label="Ramp")
        ax.axhline(0,color=".35",linewidth=.7)
        ax.set(title=scene,xlabel="Paired seed",xticks=x,xticklabels=[str(r["seed"])[-2:] for r in q])
    axes[0].set_ylabel("D11 - D00 vehicles crossing the section")
    axes[0].legend()
    save_figure(fig,out/"figures","source_paired_crossings")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--registration",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    reg=read_json(a.registration/"manifest.json")
    candidate_run=reg["candidate_audit_run"]
    candidate=read_json(RUNS/candidate_run/"manifest.json")
    proxy=read_json(RUNS/"round5-proxy/manifest.json")
    assert fingerprint(RUNS/candidate_run/"manifest.json")==reg["candidate_audit_sha256"]
    assert fingerprint(RUNS/"round5-proxy/manifest.json")==reg["proxy_sha256"]
    path=RUNS/"round5-recovery"
    cases,safety,restarts,arrivals,main=actual_results(path,reg)
    gate,paired=decide(cases,safety,restarts,candidate)
    a.out.mkdir(parents=True,exist_ok=True)
    write_json(a.out/"gate_recovery.json",gate)
    write_json(path/"gate_recovery.json",gate)
    for name,rc in (("recovery_cases",cases),("recovery_safety",safety),("restart_chains",restarts),
                         ("paired_arrivals",arrivals),("paired_window_crossings",paired),("mainline_pairs",main)):
        write_csv(a.out/(name+".csv"),rc)
    plot(a.out,paired)
    ledger=[]
    for run in IDS:
        d=read_json(RUNS/run/"manifest.json")
        for name,record in sorted(d["tasks"].items()):
            if record.get("status")=="success":
                assert fingerprint(RUNS/run/record["path"])==record["sha256"]
            ledger.append(dict(run=run,task=name,status=record["status"],
                               purpose="superseded_development" if run in ("round5-recovery-dev","round5-recovery-dev-v2") else "active_or_reference",
                               shard=record.get("path"),
                               sha256=record.get("sha256"),arrivals=record.get("arrival_sha256")))
    for s in ("interaction","confirmation"):
        state="ready_after_recovery" if gate["passed"] else "not_started_recovery_gate_failed"
        write_json(a.out/f"gate_{s}.json",dict(status=state,tested=False,reason=gate["status"]))
        ledger.append(dict(run=s,task=f"r5_{s}",status=state))
    write_csv(a.out/"run_ledger.csv",ledger)
    stop=read_json(RUNS/"round5-stop/gate_stop.json")
    summary=csvrows(RUNS/candidate_run/"candidate_summary.csv")
    quality=[r for r in csvrows(RUNS/"round5-proxy/proxy_summary.csv") if r["split"]=="holdout" and r["scenario"]=="all"]
    text=["# 高速公路匝道汇入控制第五轮实验","",
          "沿用 A1、0.1 秒物理步、0.2 秒控制周期、[120,720) 秒计数窗口和 300 秒随访。",
          "", "## R5-0 基线", "",
          "180 个第四轮正式分片重新核对车辆 ID、过线、同批主路延误与安全计数。选定 3 个历史队首快照与 3 个短匝道反例。"
          "[基准复算](../round5-baseline/baseline_summary.csv)","",
          "## R5-1 停车闸门","",
          *table(["臂","初始可行","越界","碰撞","净距违规","最小风险步","汇入"],
          [(a,d["initially_feasible"],d["ramp_out_of_bounds"],d["ramp_collision"],d["ramp_gap_violation"],
            d["guard_minimum_risk"],d["ramp_merged"]) for a,d in stop["strata"].items()]),
          "", "使用实际持有的 jerk 和物理积分复算常规与紧急停车余量。按冻结标签单列 7 例初始不可行和 1 例未定。"
          "[停车闸门](../round5-stop/gate_stop.json)","",
          "## R5-2 候选漏失与代理","",
          f"开发审计共 {sum(candidate['snapshots'].values())} 个快照，覆盖 {candidate['distinct_heads']} 个队首。"
          f"离线有限候选实际复放 {candidate['replayed']} 次，其中 {candidate['verified_natural_ks']} 次同时完成安全横移并通过主路复核。",
          *table(["路径","有候选快照数","命中已验证候选","有命中的已验证快照"],
           [(r["variant"],r["with_candidates"],r["matched_verified"] if r["variant"]!="p1" else "—",
             r["matched_snapshots"] if r["variant"]!="p1" else "—") for r in summary]),
          "", "P1 行统计首选预瞄是否出现，候选覆盖列使用时空图逐车对和启动窗匹配协议。"
          "90 ms 与扩展离线设置均作为时延诊断。",
          "", f"[候选漏斗](../{candidate_run}/figures/candidate_funnel.png) · "
          f"[队首位置和速度](../{candidate_run}/figures/head_state.png) · "
          f"[逐项筛选](../{candidate_run}/candidate_audit.csv)","",
          "开发中修正了控制周期之间的队首交接，避免新车继承上一辆的横移阶段。"+
          "[两例交接反例复算](../round5-recovery-registration/admission_handoff_replay.csv)", "",
          "开发和代理留出使用分离种子。真实闭环主路约束仍逐车核对。",
          *table(["代理","留出快照","可判定","获准","误放行","弃权"],
           [(r["mode"],r["snapshots"],r["comparable"],r["accepted_comparable"],r["false_accept"],r["abstain_comparable"])
            for r in quality]),
          "", "## 独立恢复组","",
          f"恢复闸门 **{gate['status']}**。D11 相对 D00 使用登记前冻结的候选、重启和同一保守横移检查。"
          "队首时长先在各种子内按每车的正占用取中位数，再计算种子配对差。",
          "", *table(["工况","配对数","有当窗预约全链路的D11种子","全链路差","匝道过线差","占用配对中位差","有安全项的种子"],
             [(k,g["pairs"],g["seed_chain"],g["chain_delta"],g["ramp_delta"],g["median_head_difference_s"],g["unsafe"])
             for k,g in gate["scenes"].items()]),
          "", f"有可追踪从低速重搜到下一辆实际入网的 D11 链路 {gate['restart_through_next_entry']} 条。"
          "[恢复闸门](gate_recovery.json) · [分来源断面配对](figures/source_paired_crossings.png) · "
          "[恢复消融](../round5-recovery/recovery_effects.csv)","",
          "## R5-3 与 R5-4","",
          ("恢复闸门通过，允许进入后续阶段。" if gate["passed"] else
           "恢复闸门未通过，交互增量和最终独立确认未启动。此前的预测与偏好证据仍限于冻结的第四轮数据。"),
          "", "## 复跑","",
          "~~~powershell",
          ".\\run.ps1 -m pytest -q",
          ".\\run.ps1 -m merge_exp.cli verify-case",
          ".\\run.ps1 -m merge_exp.cli run --config configs/round5_recovery.yaml --stage e2 --resume --run-id round5-recovery",
          ".\\run.ps1 -m merge_exp.cli run --config configs/round5_recovery.yaml --stage e3 --resume --run-id round5-recovery",
          ".\\run.ps1 tools/round5_review.py --registration runs/round5-recovery-registration --out runs/round5-review",
          "~~~",""]
    detail=RUNS/"round5-candidate-mpc/candidate_replay.csv"
    if detail.is_file():
        diagnosed=csvrows(detail)
        from collections import Counter

        outcomes=Counter((x.get("qp_status") or "无 QP 记录",
                          x.get("physical_path_passed") or "未到扫掠复核") for x in diagnosed
                         if x["failure"])
        text.extend(["## 横移复核分解","",
                     *table(["QP","物理扫掠复核","拒绝数"],[(a,b,n) for (a,b),n in sorted(outcomes.items())]),
                     "","[逐候选求解状态和净距](../round5-candidate-mpc/candidate_replay.csv)",""])
    (a.out/"report.md").write_text("\n".join(text),encoding="utf8")
    write_json(a.out/"manifest.json",dict(status="complete_through_recovery",gate=gate["status"],
          registration_sha256=fingerprint(a.registration/"manifest.json"),
          completed=sum(r["status"]=="success" for r in ledger),
          artifacts={x.relative_to(a.out).as_posix():fingerprint(x)
                     for x in a.out.rglob("*") if x.is_file() and x.name!="manifest.json"}))
    print(f"[R5] recovery {gate['status']}; verified {sum(r['status']=='success' for r in ledger)} parking and recovery shards",flush=True)


if __name__=="__main__":
    main()
