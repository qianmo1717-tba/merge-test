"""Verify the independent service matrix and render Round 8 stage decisions."""

import argparse
from collections import Counter, defaultdict
from gzip import open as raw_gzip
import json
from math import isclose
from pathlib import Path
from statistics import mean

import numpy as np

from merge_exp.cli import open_shard, read_json, write_json
from merge_exp.metrics import compare_seed, interval, save_figure, write_csv
from merge_exp.round5_stop import SAFETY
from round7_review import episode_record
from round8_audit import RUNS, check_hash, digest
from round8_pilot import focal_outcomes

OUTPUT=RUNS/"round8-review"
FORMAL=RUNS/"round8-recovery"
CONTRASTS={"W01-W00":("w01","w00"),"W10-W00":("w10","w00"),
           "W11-W10":("w11","w10"),"W11-W00":("w11","w00")}


def actual_paths(task,raw):
    case,trips,_=episode_record(task,raw)
    paths=focal_outcomes(raw,1020)
    for r in paths:
        r["task"]=task
        r["both_relay_in_count_window"]=bool(r["proved_relay"] and 120<=r["merge_s"]<720 and 120<=r["next_actual_admission_s"]<720)
    fitted=[p for p in paths if 120<=p["actual_start_s"]<720]
    failures=Counter()
    for d in raw["decisions"]:
        if not 1200<=d["tick"]<7200:
            continue
        if d["reason"]=="round4_search":
            failures["search_attempts"]+=1
            failures["empty_searches"]+=not d["graph_candidates"]
            failures["real_pairs_considered"]+=d["graph_counts"].get("real_paths_checked",0)
            failures["real_budget_exhausted"]+=bool(d["graph_counts"].get("real_budget_exhausted"))
            failures["returned_moving_windows"]+=sum(":moving:" in i for i in d["graph_shortlist"])
        if d["reason"] in ("round4_shift_rejected","round4_prefix_rejected","round4_window_lost","round4_deadline"):
            failures[d.get("reject_reason") or d.get("guard_reason") or d["reason"]]+=1
    case.update(window_real_pair_starts=sum(p["source"]=="real_pair" for p in fitted),
                window_direct_starts=sum(p["source"]=="direct_backup" for p in fitted),
                true_queued_relay=sum(p["both_relay_in_count_window"] for p in paths),
                queued_release_opportunities=sum(p["next_waiting_before_launch"] for p in fitted),
                returned_moving_windows=failures["returned_moving_windows"],
                candidates_with_distinct_ego=len({d["ego_id"] for d in raw["decisions"] if d["reason"]=="round4_plan" and 1200<=d["tick"]<7200}))
    return case,trips,paths,[dict(task=task,scene=case["scene"],seed=case["seed"],arm=case["arm"],reason=k,events=n) for k,n in failures.items()]


def decide(cases,paths,main):
    matrix=defaultdict(dict)
    for row in cases:
        matrix[row["scene"],row["seed"]][row["arm"]]=row
    candidates={}
    for arm in ("w10","w11"):
        per_scene={}
        for scene in ("near_high","low_high"):
            values=[(v[arm],v["w00"]) for (s,_),v in sorted(matrix.items()) if s==scene]
            head=[a["head_median_s"]-b["head_median_s"] for a,b in values if a["head_median_s"] is not None and b["head_median_s"] is not None]
            n=sum(a["window_chain"]>0 for a,b in values)
            baseline=sum(b["window_chain"]>0 for a,b in values)
            full_gain=sum(a["window_chain"]-b["window_chain"] for a,b in values)
            ramp_gain=sum(a["ramp_count"]-b["ramp_count"] for a,b in values)
            head_diff=float(np.median(head)) if head else None
            violations=sum(any(a[k] for k in SAFETY) for a,b in values)
            gain_ok=full_gain>=0 and ramp_gain>=0 if scene=="low_high" and baseline>=5 else (
                full_gain>0 and ramp_gain>0 and len(head)==10 and head_diff<0)
            per_scene[scene]=dict(pairs=len(values),full_chain_seeds=n,baseline_full_chain_seeds=baseline,
                                 chain_gain=full_gain,ramp_gain=ramp_gain,paired_head_median_s=head_diff,unsafe=violations,
                                 requirements=dict(tens=len(values)==10,five_or_more=n>=5,service_gain=gain_ok,safety=violations==0))
        route=[r for r in paths if r["scene"]=="near_high" and r["arm"]==arm and r["both_relay_in_count_window"]]
        passed=bool(route and all(all(r["requirements"].values()) for r in per_scene.values()))
        candidates[arm]=dict(passed=passed,scenes=per_scene,verified_near_window_relays=len(route),
                             real_pair_near_relays=sum(r["source"]=="real_pair" for r in route))
    passing=[a for a in candidates if candidates[a]["passed"]]
    selected=passing[0] if passing else None
    if len(passing)==2:
        comparisons=[r for r in main if r["scenario"]=="near_high" and r["contrast"]=="W11-W10"]
        measurable=[r["delta_main_delay"] for r in comparisons if r["delta_main_delay"] is not None]
        if sum(r["delta_main_count"] for r in comparisons)>=0 and len(measurable)==10 and mean(measurable)<0:
            selected="w11"
    return dict(status="pass" if selected else "failed",passed=bool(selected),selected=selected,
                candidates=candidates,conditional_phases="allowed" if selected else "not_started")


def independent_two(out,reg,manifest,main):
    expected={(r["scenario"],r["seed"],r["contrast"]):r for r in main}
    rows=[]
    for scene,seed in (("near_high",91101),("low_high",91110)):
        arms={}
        for arm in ("w00","w01","w10","w11"):
            task=f"e3-{scene}-{seed}-{arm}"
            loc=FORMAL/manifest["tasks"][task]["path"]
            check_hash(loc,manifest["tasks"][task]["sha256"])
            with raw_gzip(loc,"rt",encoding="utf8") as stream:
                data=json.load(stream)
            ar=data["arrivals"]
            assert digest([r for r in ar if r["time"]<720]) == reg["prefixes"][f"{scene}-{seed}"]
            assert digest(ar)==reg["arrivals"][f"{scene}-{seed}"]
            vehicles={r["vehicle_id"]:r for r in data["vehicles"]}
            assert set(vehicles)=={a["id"] for a in ar}
            def counted(r):
                return r["crossing"] is not None and 120<=r["crossing"]<720
            cross=Counter(r["source"] for r in vehicles.values() if counted(r))
            assert cross["M"]==data["metrics"]["main_count"] and cross["R"]==data["metrics"]["ramp_count"]
            entries=[r for r in vehicles.values() if r["source"]=="M" and 120<=r["scheduled"]<720]
            def value(r):
                return (1020 if r["crossing"] is None else r["crossing"])-(1020 if r["admitted"] is None else r["admitted"])
            delays={r["vehicle_id"]:value(r) for r in entries}
            arms[arm]=delays
            delta=mean(v-arms["w00"][k] for k,v in delays.items())
            if arm!="w00":
                assert isclose(delta,expected[scene,seed,arm.upper()+"-W00"]["delta_restricted_main_delay"],abs_tol=1e-10)
            m,_,path,_=actual_paths(task,data)
            for r in path:
                if r["both_relay_in_count_window"]:
                    assert r["next_appointment_s"]<=r["actual_start_s"]+1e-8
                    assert r["next_actual_admission_s"]+1e-8>=r["merge_s"]
            rows.append(dict(task=task,scene=scene,seed=seed,arm=arm,main=cross["M"],ramp=cross["R"],
                             ramp_chain=m["window_chain"],observed_real_pair=m["window_real_pair_starts"],
                             tracked_waiting_successor=m["true_queued_relay"],main_delay_delta_s=delta,
                             **{k:m[k] for k in SAFETY}))
    write_csv(out/"independent_seed_checks.csv",rows)
    write_json(out/"gate_verification.json",dict(status="pass",passed=True,independent_scene_seeds=2,raw_shards=8,verified_tasks=80))


def formal(out):
    reg=read_json(RUNS/"round8-registration/manifest.json")
    manifest=read_json(FORMAL/"manifest.json")
    cfg=reg["configuration"]
    assert manifest["source_files"]==reg["source"] and set(reg["tasks"])==set(manifest["tasks"]) and len(reg["tasks"])==80
    check_hash(FORMAL/"frozen_config.yaml",manifest["config_sha256"])
    cases,trips,paths,failures,ledger=[],[],[],[],[]
    groups=defaultdict(dict)
    for name,entry in sorted(manifest["tasks"].items()):
        assert entry["status"]=="success"
        check_hash(FORMAL/entry["path"],entry["sha256"])
        raw=open_shard(FORMAL,entry)
        c,t,p,f=actual_paths(name,raw)
        scene,seed=c["scene"],c["seed"]
        assert digest(raw["arrivals"])==reg["arrivals"][f"{scene}-{seed}"]==entry["arrival_sha256"]
        assert {row["source"] for row in raw["arrivals"] if 720<=row["time"]<1020}=={"M","R"}
        groups[scene,seed][c["arm"]]=(raw,c)
        cases.append(c); trips.extend(t); paths.extend(p); failures.extend(f)
        ledger.append(dict(task=name,status="success",sha256=entry["sha256"],path=entry["path"],arrival_sha256=entry["arrival_sha256"]))
    pairs,main,pools=[],[],defaultdict(list)
    for (scene,seed),g in sorted(groups.items()):
        for label,(a,b) in CONTRASTS.items():
            r1,c1=g[a]; r0,c0=g[b]
            assert r1["arrivals"]==r0["arrivals"]
            effects=compare_seed(r1,r0,cfg)
            main.append(dict(contrast=label,**effects))
            keys=("window_chain","ramp_count","main_count","total_flow","head_median_s","true_queued_relay","observed_ramp_cross")
            measured={k:c1[k]-c0[k] if c1[k] is not None and c0[k] is not None else None for k in keys}
            measured.update({k:effects[k] for k in ("delta_main_delay","delta_restricted_main_delay","pair_censor_fraction")})
            for metric,delta in measured.items():
                pairs.append(dict(scene=scene,seed=seed,contrast=label,metric=metric,difference=delta))
                pools[scene,label,metric].append(delta)
    rng=np.random.default_rng(cfg["bootstrap_seed"])
    summary=[dict(scene=s,contrast=c,metric=m,**interval(v,rng,cfg["bootstrap_draws"])) for (s,c,m),v in sorted(pools.items())]
    gate=decide(cases,paths,main)
    for name,data in (("seed_metrics",cases),("ramp_funnel",trips),("relay_chains",paths),("recovery_failures",failures),
                      ("recovery_pairs",pairs),("paired_crossings",main),("recovery_effects",summary),("run_ledger",ledger)):
        write_csv(out/f"{name}.csv",data)
    independent_two(out,reg,manifest,main)
    write_json(out/"gate_recovery.json",gate)
    plot_crossings(out,pairs)
    return gate,cases,summary


def plot_crossings(out,pairs):
    import matplotlib.pyplot as plt

    fig,axes=plt.subplots(1,2,figsize=(9,4),sharey=True)
    for axis,scene in zip(axes,("near_high","low_high")):
        subset=[r for r in pairs if r["scene"]==scene and r["contrast"]=="W11-W00"]
        seeds=sorted({r["seed"] for r in subset}); i={s:k for k,s in enumerate(seeds)}
        for col,offset,name in (("main_count",-.18,"Mainline"),("ramp_count",.18,"Ramp")):
            series=[r for r in subset if r["metric"]==col]
            axis.bar([i[r["seed"]]+offset for r in series],[r["difference"] for r in series],width=.35,label=name)
        axis.axhline(0,color=".5",lw=.8)
        axis.set(title=scene,xticks=range(len(seeds)),xticklabels=seeds,xlabel="Paired seed")
        axis.tick_params(axis="x",rotation=45)
    axes[0].legend()
    axes[0].set_ylabel("W11 − W00 window crossings")
    save_figure(fig,out/"figures","source_crossings")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=OUTPUT)
    opt=p.parse_args()
    opt.out.mkdir(parents=True,exist_ok=True)
    if (FORMAL/"manifest.json").exists() and read_json(FORMAL/"manifest.json")["stages"]["e3"]["status"]=="success":
        gate,cases,effects=formal(opt.out)
    else:
        gate,cases,effects=dict(status="not_started",passed=False),[],[]
        write_json(opt.out/"gate_recovery.json",gate)
    for stem in ("interaction","confirmation","equal_service_continuous"):
        path=opt.out/f"gate_{stem}.json"
        if not path.exists():
            write_json(path,dict(status="ready" if gate["passed"] else "not_started",tested=False,recovery_passed=gate["passed"]))
    from round8_report import report

    report(opt.out,gate,cases,effects)
    print(f"R8-2 {gate['status']}: {len(cases)} verified independent tasks",flush=True)


if __name__=="__main__":
    main()
