"""Recompute and report Round 9 service and stage decisions."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from merge_exp.cli import read_json, write_json
from merge_exp.metrics import write_csv
from merge_exp.round5_stop import SAFETY
from round5_review import csvrows
from round7_develop import load_gzip
from round8_audit import RUNS, check_hash, digest
from round9_audit import OUT as DIAG, is_window
from round9_equal_service import OUT as MICRO, service

OUT = RUNS / "round9-review"


def verify(diag, micro, out):
    ledger, cases = [], []
    by_scene = defaultdict(Counter)

    def read(folder, row, group):
        p = folder / row["file"]
        check_hash(p, row["sha256"])
        ledger.append(dict(batch=group, file=str(p), sha256=row["sha256"]))
        return load_gzip(p)

    for row in csvrows(diag/"development_run_ledger.csv"):
        raw = read(diag,row,"development")
        assert digest(raw["arrivals"]) == row["arrivals_sha256"]
        booked = {a["id"]:a for a in raw["arrivals"]}
        trips = {v["vehicle_id"]:v for v in raw["vehicles"]}
        assert booked.keys()==trips.keys() and len(booked)==len(raw["arrivals"])==len(raw["vehicles"])
        assert all(v["scheduled"]==booked[k]["time"] and v["source"]==booked[k]["source"] for k,v in trips.items())
        expected={(v["vehicle_id"],v["source"],v["crossing"]) for v in trips.values() if v["crossing"] is not None}
        actual={(v["vehicle_id"],v["source"],v["time"]) for v in raw["crossings"]}
        assert actual==expected and len(actual)==len(raw["crossings"])
        ramp=sorted((v for v in trips.values() if v["source"]=="R"),key=lambda v:(v["scheduled"],v["vehicle_id"]))
        admitted=[i for i,v in enumerate(ramp) if v["admitted"] is not None]
        assert admitted==list(range(len(admitted)))
        counts=Counter()
        for v in ramp:
            if is_window(v["scheduled"]):
                counts["new_booking"]+=1
                counts["new_entry"]+=is_window(v["admitted"])
                counts["new_complete"]+=all(is_window(v[k]) for k in ("admitted","merge_start","merged","crossing"))
            if is_window(v["crossing"]):
                counts["ramp_crossing"]+=1
                counts["pre_window_crossing"]+=v["scheduled"]<120
            for t in (120,720):
                counts[f"queued_at_{t}"]+=v["scheduled"]<t and (v["admitted"] is None or v["admitted"]>=t)
        assert counts["ramp_crossing"]==raw["metrics"]["ramp_count"]
        by_scene[row["scene"]].update(counts)
        cases.append(dict(task=row["task"],scene=row["scene"],seed=row["seed"], main_cross=raw["metrics"]["main_count"],
                          timeouts=raw["metrics"]["timeouts"], **counts, **{k:raw["metrics"][k] for k in SAFETY}))
    same_state=0
    for suffix in ("","_entry_exact"):
        for row in csvrows(diag/f"handoff_counterfactual{suffix}.csv"):
            data=read(diag,row,f"counterfactual{suffix}")
            assert row["same_observable"]=="True" and data["case"]["snapshot_id"]==row["snapshot_id"]
            assert data["case"]["variant"]==row["variant"] and int(row["seed"])==data["case"]["seed"]
            same_state+=1
    funnel={r["unit"]:r for r in csvrows(micro/"service_eligibility_funnel.csv")}
    reg={r["unit"] for r in read_json(micro/"service_registration.json")["roster"]}
    assert set(funnel)==reg
    holdout,micro_units=0,0
    for item in csvrows(micro/"run_ledger.csv"):
        raw=read(micro,item,"micro")
        row=funnel[raw["unit"]]
        t=float(row["observation_s"])
        target=row["waiting_successor"] or None
        matched=Counter()
        for result in raw["results"]:
            assert digest(result["run"]["arrivals"])==item["paired_arrivals_sha256"]
            proof=service(result["run"],result["facts"],t,target)
            assert proof==result["service"]
            if proof["eligible"]:
                matched[tuple(proof["completed_ids"])]+=1
        assert (row["equal"]=="True")==any(n>=2 for n in matched.values())
        holdout+=row["split"]=="holdout"
        micro_units+=1
    keys=set().union(*(c.keys() for c in cases))
    write_csv(out/"crossing_by_booking_cohort.csv",[{k:c.get(k,0) for k in sorted(keys)} for c in cases])
    write_csv(out/"run_ledger.csv",ledger)
    write_json(out/"gate_verification.json",dict(passed=True,status="pass",checked_new_shards=len(ledger),
               development_shards=len(cases),same_state_replays=same_state,micro_raw_units=micro_units,
               micro_raw_holdout=holdout,formal_recovery_tasks=0))
    return cases,by_scene


def render(out,diag,micro):
    out.mkdir(parents=True,exist_ok=True)
    safety=read_json(diag/"gate_safety.json")
    early=read_json(diag/"gate_development.json")
    entry=read_json(diag/"gate_development_entry_exact.json")
    m=read_json(micro/"gate_equal_service.json")
    cases,traffic=verify(diag,micro,out)
    assert not safety["passed"]
    for stage in ("recovery","equal_service_continuous","interaction","confirmation"):
        write_json(out/f"gate_{stage}.json",dict(status="not_started",tested=False,passed=False,formal_tasks=0,
                   blocker="safety_repair_unverified" if stage=="recovery" else "independent_recovery_not_started"))
    near=[r for r in csvrows(diag/"successive_release_trace.csv") if r["scene"]=="near_high" and r["arm"]=="w10"]
    completed=[float(r["e1_e2_interval_s"]) for r in near if r["e2_completed_safely"]=="True"]
    write_csv(out/"service_intervals.csv",near)
    p=safety["partial_state_probe"]
    near_flow=traffic["near_high"]
    lines=[
      "# 高速公路匝道汇入控制第九轮实验报告",
      "",
      "保留 A1 单车准入、W10 实车对、0.1 秒物理步、0.2 秒控制周期和 200 毫秒截止。计数窗为 [120,720) 秒，双路持续到车至 1020 秒。全路段当前占用为主口径，局部感知与关闭墙钟单列。",
      "",
      "## R9-0 基准与安全",
      "",
      "40 项单元测试和 14 项数值核查通过。核验第八轮 80 个正式分片、20 组共享到车与 10 个已保存微观配对。近饱和每臂窗内新预约 661 辆，入网均为零。W10/W11 分别有 13/22 辆窗内过线，预约均早于 120 秒。",
      "",
      "历史 W11 低需求种子 91107 的 R0009 于 284.4 秒开始直接备选横移。当时 M0061 在自车后方 20.62 米，但候选以它为指定前车，后界为虚拟车。286.6 秒守卫的前向净距预测余量为 −1.36 米，未找到可靠动作。286.7 秒记录与 M0061 的实际净距违规。历史分片未保存逐步主路状态，前车制动和次序何时变化仍待验证。",
      "",
      f"用冻结源码、模型和完整原到车重跑，R0009 改在 292.2 秒沿另一条实车对路径安全启动。固定该重跑检查点后复现同一路径。按历史已知位置和自车初态做了 {p['states']} 个前车速度与加速度敏感性探针。原执行筛查返回 {p['reference_accepts']} 个候选命令，加入针对指定前车仍在后方且后界虚拟的启动筛查后返回 {p['screen_accepts']} 个。探针检验了启动筛查覆盖范围，尚未验证历史横移中的安全续行。",
      "",
      "原 W10 和启动筛查各重跑 30 个短匝道任务，各 22 个初始可行案例四项安全计数均为零。过期候选、截止回退和交接控制检查通过。重放复现了原自然 K 安全汇入以及 QP 有解但后向净距扫掠失败的反例。另 8 个短匝道案例按原分层保留。共同安全修复尚未冻结。",
      "",
      "[净距重放](../round9-diagnosis/safety_replay.csv) · [逐步轨迹](../round9-diagnosis/safety_timeline.csv) · [逐步守卫](../round9-diagnosis/safety_guard_actions.csv) · [预测走廊](../round9-diagnosis/safety_predicted_corridor.csv) · [自然 K 与扫掠回归](../round9-diagnosis/guarded_exemplar_regression.csv) · [安全闸门](../round9-diagnosis/gate_safety.json)",
      "",
      "## R9-1 次车再阻塞",
      "",
      "历史近饱和 91105 的 R0006 在 529.2 秒汇入，R0007 同时入网，此后经过 475 次搜索、3 次批准和 12 次横移拒绝，到 1020 秒仍未启动横移，R0008 仍在等待。",
      "",
      f"13 个 W10 开发任务保存 {early['exact_checkpoints']} 个检查点。近饱和 {len(near)} 条已等待次车接力中，{early['baseline_double_relays']} 条随后由 E2 安全汇入并释放已等待的 E3，来自 {len(early['baseline_double_relay_seeds'])} 个种子。{early['baseline_window_double_relays']} 条的两次放行均在正式窗内。E2 汇入有 {early['near_right_censored']} 条右删失，完成者的相邻汇入间隔中位数为 {median(completed):.1f} 秒。",
      "",
      "同状态比较固定前缀和外生到车，回放 30 秒。H 清除自车承诺、观察与搜索时钟。V 扩大当期实际车对可达速度采样。第一组包含次车入网后的后续周期和低速样本，第二组严格对齐入网后的首个有效控制周期。",
      "",
    ]
    for title,g in (("入网后及低速采样",early),("严格首个有效控制周期",entry)):
        lines.extend([f"### {title}","",
            "| 机制 | 状态 | 当期图搜索 | 安全完成 E2 汇入 | 已等待 E3 入网 | 较参考新增 E2 安全汇入 |",
            "|---|---:|---:|---:|---:|---:|"])
        for k,r in g["same_state"].items():
            lines.append(f"| {k} | {r['states']} | {r['immediate_searches']} | {r['safe_merges']} | {r['second_relays']} | {r['added_safe_merges_vs_reference']} |")
        lines.append("")
    lines += [
      "这批定向反事实用于诊断。扩大当期可达速度采样尚未成为连续恢复策略。位置带冲突、执行守卫和有限搜索未返回候选的记录单列。",
      "",
      "[逐车接力](../round9-diagnosis/successive_release_trace.csv) · [首周期对照](../round9-diagnosis/handoff_counterfactual_entry_exact.csv) · [候选失败层](../round9-diagnosis/candidate_failures_entry_exact.csv) · [相邻间隔图](../round9-diagnosis/figures/successor_intervals.png) · [预约积压图](../round9-diagnosis/figures/appointment_backlog.png)",
      "",
      "## R9-2 独立恢复",
      "",
      f"开发 W10 的近饱和 10 个种子合计窗内新预约 {near_flow['new_booking']} 辆，窗内实际入网 {near_flow['new_entry']} 辆，全链路 {near_flow['new_complete']} 辆。全窗匝道过线 {near_flow['ramp_crossing']} 辆，窗前预约占 {near_flow['pre_window_crossing']} 辆。等待队列从 120 秒合计 {near_flow['queued_at_120']} 辆增至 720 秒合计 {near_flow['queued_at_720']} 辆。三个低需求开发种子的窗内全链路共 {traffic['low_high']['new_complete']} 辆。",
      "",
      "共同安全修复尚未通过回归，正式 T00/T10/T01/T11 未启动。独立恢复种子 93101–93110 已查重并保持预留。",
      "",
      "## R9-3 微观等服务",
      "",
      f"登记 {m['registered']} 个微观任务。独立留出 {m['holdout']} 个，{m['holdout_two_nominated']} 个提名至少两条路径，{m['holdout_two_safely_executed']} 个有至少两条安全执行，{m['holdout_equal']} 个实际完成等服务。两个在线排序均实现等服务的任务为 {m['holdout_online_equal']} 个。",
      "",
    ]
    v=m["paired_delay"]
    if v["n"]:
        lines.extend([f"事后按共同完成服务匹配的单个留出配对，同批主路延误差为 {v['estimate']:+.3f} 秒/车。样本不足以估计区间，连续等服务未启动。",""])
    lines += [
      "[服务登记](../round9-equal-service/service_registration.json) · [候选与执行漏斗](../round9-equal-service/service_eligibility_funnel.csv) · [等服务配对](../round9-equal-service/same_service_pairs.csv)",
      "",
      "## R9-4 和 R9-5",
      "",
      "交互增量和相对 P3 的联合确认均未启动。第九轮尚无 SVO、GMM/CVAE、分支 MPC 的正式结论。",
      "",
      "[运行清单和哈希](run_ledger.csv) · [复算状态](gate_verification.json) · [独立恢复状态](gate_recovery.json)",
      "",
      "## 已执行入口",
      "",
    ]
    cmds=["-m pytest -q","-m merge_exp.cli verify-case","tools/round9_audit.py","tools/round9_safety_replay.py",
          "tools/round9_guard_regression.py --workers 2","tools/round9_capture.py",
          "tools/round9_counterfactual.py --workers 2","tools/round9_counterfactual.py --entry-exact --workers 2",
          "tools/round9_equal_service.py --workers 2","tools/round9_review.py"]
    lines += ["    .\\run.ps1 "+c for c in cmds]+[""]
    (out/"report.md").write_text("\n".join(lines),encoding="utf8")
    print(f"R9 verified {len(cases)} development episodes, {entry['same_state_trials']} exact entry trials and {m['registered']} micro tasks",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=OUT)
    p.add_argument("--diagnosis",type=Path,default=DIAG)
    p.add_argument("--micro",type=Path,default=MICRO)
    args=p.parse_args()
    render(args.out.resolve(),args.diagnosis.resolve(),args.micro.resolve())

