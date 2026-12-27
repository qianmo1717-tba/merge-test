"""Recompute the registered seventh-round study and report each dependency gate."""

import argparse
from collections import Counter, defaultdict
from gzip import open as open_gzip
import json
from math import isclose
from pathlib import Path
from statistics import mean

import numpy as np

from merge_exp.cli import fingerprint, open_shard, read_json, write_json
from merge_exp.metrics import compare_seed, interval, save_figure, write_csv
from merge_exp.report import table
from merge_exp.round5_stop import SAFETY
from round5_review import csvrows
from round7_audit import ROOT, RUNS, check_hash, digest

OUT=RUNS/"round7-review"
FORMAL=RUNS/"round7-recovery"
CONTRASTS={"C10-C00":("c10","c00"),"C01-C00":("c01","c00"),
           "C11-C00":("c11","c00"),"C11-C10":("c11","c10")}


def phase(t):
    return None if t is None else "warmup" if t<120 else "window" if t<720 else "continued_observation"


def episode_record(task, run):
    m=run["metrics"]
    key=dict(task=task,scene=m["scenario"],seed=m["seed"],arm=m["strategy"])
    veh={v["vehicle_id"]:v for v in run["vehicles"]}
    assert len(veh)==len(run["vehicles"])==len(run["arrivals"])
    for r in run["arrivals"]:
        assert (veh[r["id"]]["source"],veh[r["id"]]["scheduled"])==(r["source"],r["time"])
    assert all((r["source"],r["time"])==(veh[r["vehicle_id"]]["source"],veh[r["vehicle_id"]]["crossing"]) for r in run["crossings"])
    assert len({r["vehicle_id"] for r in run["crossings"]})==len(run["crossings"])
    crosses=Counter((r["source"],phase(r["time"])) for r in run["crossings"])
    assert (crosses["M","window"],crosses["R","window"])==(m["main_count"],m["ramp_count"])
    for k in SAFETY[:3]:
        assert m[k]==sum(h["ramp_related"] and h["type"]==k[5:] for h in run["hazards"])
    events=defaultdict(list)
    for e in run["decisions"]:
        events[e["ego_id"]].append(e)
    ramps=sorted((v for v in veh.values() if v["source"]=="R"),key=lambda v:(v["scheduled"],v["vehicle_id"]))
    trips, chains=[],[]
    for i,v in enumerate(ramps):
        nxt=ramps[i+1] if i+1<len(ramps) else {}
        enters=nxt.get("admitted")
        tick=round(v["merge_start"]/.1) if v["merge_start"] is not None else None
        controls=events[v["vehicle_id"]]
        d=next((e for e in controls if e["tick"]==tick and e["reason"]=="round4_shift" and e["executed"]),None)
        candidate=d["candidate"] if d else ""
        route="early" if ":early:" in candidate else "direct" if candidate.endswith(":direct_backup") else "graph" if d else None
        full=all(phase(v[k])=="window" for k in ("scheduled","admitted","merged","crossing"))
        trips.append(dict(**key,**v,path=route,candidate=candidate,path_verified=d is not None,
                          next_id=nxt.get("vehicle_id"),next_entry=enters,window_chain=full,
                          shift_phase=phase(v["merge_start"]),cross_phase=phase(v["crossing"])))
        if d and v["merged"] is not None and enters is not None and v["merge_start"]<v["merged"]<=enters+1e-8:
            prefix=next((e for e in controls if e.get("candidate")==candidate and e["reason"]=="round4_plan" and e["executed"]),None)
            low=next((e for e in reversed(controls) if e["tick"]<tick and e["reason"]=="round5_restart_trigger" and e["ego_speed"]<=1.0),None)
            chains.append(dict(**key,vehicle=v["vehicle_id"],route=route,admitted=v["admitted"],low_search=low["tick"]*.1 if low else None,
                               approach=prefix["tick"]*.1 if prefix else None,witnessed_start=v["merge_start"],merge=v["merged"],
                               next_vehicle=nxt["vehicle_id"],next_admission=enters,cross=v["crossing"],
                               next_window_chain=phase(v["merged"])==phase(enters)=="window",window_chain=full))
    head=[r["head_window_s"] for r in ramps if r.get("head_window_s",0)>0]
    flags=[e for e in run["decisions"] if e["reason"]=="round7_mainline_screen"]
    facts=dict(**key,window_chain=sum(r["window_chain"] for r in trips),ramp_count=m["ramp_count"],main_count=m["main_count"],
               total_flow=m["total_flow"],head_median_s=float(np.median(head)) if head else None,
               warmup_ramp_cross=crosses["R","warmup"],observed_ramp_cross=crosses["R","continued_observation"],
               observed_main_cross=crosses["M","continued_observation"],window_merges=sum(phase(r["merged"])=="window" for r in ramps),
               window_starts=sum(r["shift_phase"]=="window" for r in trips),window_relay=sum(r["next_window_chain"] for r in chains),
               early_window_starts=sum(r["path"]=="early" and r["shift_phase"]=="window" for r in trips),
               observed_relay=sum(phase(r["merge"])=="continued_observation" for r in chains),
               before_120_relay=sum(phase(r["merge"])=="warmup" for r in chains),
               mainline_screen_attempts=len(flags),mainline_screen_passes=sum(r["mainline_passed"] for r in flags),
               **{k:m[k] for k in (*SAFETY,"main_censored","guard_minimum_risk","timeouts")})
    return facts,trips,chains


def assess(cases, chains, main, development):
    groups=defaultdict(dict)
    for c in cases:
        groups[c["scene"],c["seed"]][c["arm"]]=c
    candidates={}
    for arm in ("c10","c11"):
        scenes={}
        for scene in ("near_high","low_high"):
            pairs=[(r[arm],r["c00"]) for (s,_),r in sorted(groups.items()) if s==scene]
            head=[a["head_median_s"]-b["head_median_s"] for a,b in pairs if a["head_median_s"] is not None and b["head_median_s"] is not None]
            facts=dict(pairs=len(pairs),successful_seeds=sum(a["window_chain"]>0 for a,b in pairs),
                       base_successful_seeds=sum(b["window_chain"]>0 for a,b in pairs),
                       chain_gain=sum(a["window_chain"]-b["window_chain"] for a,b in pairs),
                       ramp_gain=sum(a["ramp_count"]-b["ramp_count"] for a,b in pairs),
                       main_gain=sum(a["main_count"]-b["main_count"] for a,b in pairs),
                       paired_head_median_s=float(np.median(head)) if head else None, unsafe=sum(any(a[k] for k in SAFETY) for a,b in pairs))
            gains=(facts["chain_gain"]>=0 and facts["ramp_gain"]>=0) if scene=="low_high" and facts["base_successful_seeds"]>=5 else (
                facts["chain_gain"]>0 and facts["ramp_gain"]>0 and len(head)==10 and facts["paired_head_median_s"]<0)
            scenes[scene]=dict(**facts,checks=dict(pairs=len(pairs)==10,five=facts["successful_seeds"]>=5,gains=gains,safety=facts["unsafe"]==0))
        actual=sum(r["arm"]==arm and r["next_window_chain"] for r in chains)
        verified=bool(development["exemplar_checks"]["natural_k_positive"])
        eligible=actual>0 and verified and all(all(r["checks"].values()) for r in scenes.values())
        candidates[arm]=dict(passed=eligible,scenes=scenes,actual_window_relay=actual,natural_k=verified)
    eligible=[a for a,r in candidates.items() if r["passed"]]
    def cost(arm):
        rows=[r for r in main if r["contrast"]==arm.upper()+"-C00" and r["scenario"]=="near_high"]
        full=[r["delta_main_delay"] for r in rows if r["delta_main_delay"] is not None]
        return (sum(r["delta_main_count"] for r in rows)<0,len(full)<len(rows),mean(full) if full else float("inf"),arm)
    choice=min(eligible,key=cost) if eligible else None
    return dict(status="pass" if choice else "failed",passed=bool(choice),selected_arm=choice,
                arms=candidates,interaction_and_confirmation="allowed" if choice else "not_started")


def verify_two(out, manifest, reg, main):
    expected={(r["scenario"],r["seed"],r["contrast"]):r for r in main}
    rows=[]
    for scene,seed in (("near_high",89101),("low_high",89110)):
        data={}
        for arm in ("c00","c10","c01","c11"):
            key=f"e3-{scene}-{seed}-{arm}"
            task=manifest["tasks"][key]
            with open_gzip(FORMAL/task["path"],"rt",encoding="utf8") as stream:
                raw=json.load(stream)
            arrivals=raw["arrivals"]
            check_hash(FORMAL/task["path"],task["sha256"])
            assert digest([a for a in arrivals if a["time"]<720]) == reg["prefixes"][f"{scene}-{seed}"]
            dataset={r["vehicle_id"]:r for r in raw["vehicles"]}
            assert set(dataset)=={a["id"] for a in arrivals}
            main_cohort={a["id"] for a in arrivals if a["source"]=="M" and 120<=a["time"]<720}
            delay=lambda r:(1020 if r["crossing"] is None else r["crossing"])-(1020 if r["admitted"] is None else r["admitted"])
            m=raw["metrics"]
            nmain=sum(r["source"]=="M" and phase(r["crossing"])=="window" for r in dataset.values())
            nramp=sum(r["source"]=="R" and phase(r["crossing"])=="window" for r in dataset.values())
            assert (m["main_count"],m["ramp_count"])==(nmain,nramp)
            info=episode_record(key,raw)[0]
            data[arm]={i:delay(dataset[i]) for i in main_cohort}
            if arm!="c00":
                diff=mean(t-data["c00"][i] for i,t in data[arm].items())
                assert isclose(diff,expected[scene,seed,arm.upper()+"-C00"]["delta_restricted_main_delay"],abs_tol=1e-10)
            else:
                diff=0.
            rows.append(dict(scene=scene,seed=seed,arm=arm,arrivals=len(arrivals),ramp=nramp,main=nmain,
                             full_chain=info["window_chain"],next_window_relay=info["window_relay"],
                             counted_early_starts=info["early_window_starts"],delay_restricted_delta_s=diff,
                             **{k:info[k] for k in SAFETY}))
    write_csv(out/"independent_seed_checks.csv",rows)
    write_json(out/"gate_verification.json",dict(status="pass",passed=True,seeds=2,shards=8,expected_tasks=80))


def review_formal(out):
    reg=read_json(RUNS/"round7-registration/manifest.json")
    manifest=read_json(FORMAL/"manifest.json")
    assert set(reg["tasks"])==set(manifest["tasks"]) and len(reg["tasks"])==80
    assert manifest["source_files"]==reg["code"] and manifest["stages"]["e3"]["status"]=="success"
    check_hash(FORMAL/"frozen_config.yaml",manifest["config_sha256"])
    cfg=reg["configuration"]
    cases,trips,chains,ledger=[],[],[],[]
    groups=defaultdict(dict)
    for task,entry in sorted(manifest["tasks"].items()):
        assert entry["status"]=="success"
        check_hash(FORMAL/entry["path"],entry["sha256"])
        run=open_shard(FORMAL,entry)
        case,ramp,restart=episode_record(task,run)
        key=f'{case["scene"]}-{case["seed"]}'
        assert digest(run["arrivals"])==reg["arrivals"][key]==entry["arrival_sha256"]
        assert min(a["time"] for a in run["arrivals"] if a["time"]>=720)<1020
        groups[case["scene"],case["seed"]][case["arm"]]=(run,case)
        cases.append(case); trips.extend(ramp); chains.extend(restart)
        ledger.append(dict(task=task,status=entry["status"],sha256=entry["sha256"],path=entry["path"],arrival_sha256=entry["arrival_sha256"]))
    main,paired,pools=[],[],defaultdict(list)
    metrics=("window_chain","ramp_count","main_count","total_flow","head_median_s","window_relay","observed_ramp_cross", "window_starts")
    for (scene,seed), cell in sorted(groups.items()):
        for label,(a,b) in CONTRASTS.items():
            ra,x=cell[a]; rb,y=cell[b]
            assert ra["arrivals"]==rb["arrivals"]
            row=dict(contrast=label,**compare_seed(ra,rb,cfg))
            main.append(row)
            for k in metrics:
                delta=x[k]-y[k] if x[k] is not None and y[k] is not None else None
                paired.append(dict(scene=scene,seed=seed,contrast=label,metric=k,difference=delta))
                pools[scene,label,k].append(delta)
            for k in ("delta_main_delay","delta_restricted_main_delay","pair_censor_fraction","delta_main_entrance_wait"):
                pools[scene,label,k].append(row[k])
    rng=np.random.default_rng(cfg["bootstrap_seed"])
    effects=[dict(scene=s,contrast=c,metric=m,**interval(vals,rng,cfg["bootstrap_draws"])) for (s,c,m),vals in sorted(pools.items())]
    gate=assess(cases,chains,main,read_json(RUNS/"round7-development/gate_development.json"))
    main_flags={}
    for scene in ("near_high","low_high"):
        subset={r["metric"]:r for r in effects if r["scene"]==scene and r["contrast"]=="C11-C10"}
        main_flags[scene]=dict(count=subset["main_count"],delay=subset["delta_main_delay"],restricted_delay=subset["delta_restricted_main_delay"],
                               censor=subset["pair_censor_fraction"],service=subset["window_chain"])
    write_json(out/"gate_recovery.json",gate)
    main_pass=all(v["count"]["lower_one_sided"]>=0 and v["delay"]["n"]==10 and v["delay"]["upper_one_sided"]<=0
                  and v["service"]["estimate"]>=0 for v in main_flags.values())
    write_json(out/"gate_mainline_screen.json",dict(status="pass" if main_pass and gate["passed"] else "not_established",
               passed=bool(main_pass and gate["passed"]),comparison="C11-C10",scenes=main_flags,
               experimental_joint_acceptance=False))
    for name, rows in (("seed_metrics",cases),("ramp_service_pairs",paired),("restart_chains",chains),("mainline_pairs",main),
                       ("recovery_factorial",effects),("ramp_funnel",trips),("run_ledger",ledger)):
        write_csv(out/f"{name}.csv",rows)
    verify_two(out,manifest,reg,main)
    plot_formal(out,cases)
    return gate,cases,effects


def plot_formal(out,cases):
    import matplotlib.pyplot as plt

    grouped={(r["scene"],r["seed"],r["arm"]):r for r in cases}
    fig,axes=plt.subplots(1,2,figsize=(9.7,4),sharey=True)
    for axis,scene in zip(axes,("near_high","low_high")):
        seeds=sorted({r["seed"] for r in cases if r["scene"]==scene})
        for offset,k,title in ((-.18,"main_count","Mainline"),(.18,"ramp_count","Ramp")):
            y=[grouped[scene,s,"c10"][k]-grouped[scene,s,"c00"][k] for s in seeds]
            axis.bar(np.arange(len(seeds))+offset,y,width=.35,label=title)
        axis.set(xticks=range(len(seeds)),xticklabels=seeds,title=scene,xlabel="Paired seed")
        axis.tick_params(axis="x",rotation=45)
        axis.axhline(0,color=".4",lw=.65)
    axes[0].legend()
    axes[0].set_ylabel("Window crossings, C10 − C00")
    save_figure(fig,out/"figures","source_crossing_pairs")


def render(out, gate, cases, effects):
    from round7_report import render_report
    render_report(out,gate,cases,effects)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    opt=parser.parse_args()
    opt.out.mkdir(parents=True,exist_ok=True)
    if (FORMAL/"manifest.json").exists() and read_json(FORMAL/"manifest.json")["stages"]["e3"]["status"]=="success":
        gate,cases,effects=review_formal(opt.out)
    else:
        gate,cases,effects=dict(status="not_started",passed=False),[],[]
        write_json(opt.out/"gate_recovery.json",gate)
    for name in ("interaction","confirmation"):
        write_json(opt.out/f"gate_{name}.json",dict(status="ready" if gate["passed"] else "not_started",tested=False,
                   dependency="independent_recovery",recovery_passed=gate["passed"]))
    render(opt.out,gate,cases,effects)
    print(f"R7 review: {gate['status']} · {len(cases)} independent cases",flush=True)


if __name__=="__main__":
    main()
