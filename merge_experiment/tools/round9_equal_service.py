"""Pre-register micro service tasks, replay every frozen candidate, and match actual service."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import yaml

from merge_exp import round4_control as ctl
from merge_exp.cli import fingerprint, read_json, source_files, write_json
from merge_exp.metrics import interval, write_csv
from merge_exp.round4_proxy import compare, disturbance
from merge_exp.round8 import real_windows
from round5_review import csvrows
from round7_develop import save_gzip
from round8_audit import RUNS, digest
from round8_capture import open_checkpoint
from round8_equal_service import compare_mainline, plot, sample
from round8_windows import prior_search, trial
from round9_audit import BASE, OUT as DIAG

OUT = RUNS / "round9-equal-service"
CANDIDATE_LIMIT = 4


def proposals(cfg, view):
    original = prior_search(view,cfg,False)[0]
    real_default = real_windows(view,.1,.2,cfg)[0]
    real_expanded = real_windows(view,.1,.2,cfg,expanded=True)[0]
    unique={}
    base=ctl.baseline_path(view,.1)
    for w in (*original,*real_default,*real_expanded):
        k=w.info.front_id,w.info.rear_id,w.shift_step,tuple(round(float(j),6) for j in w.jerk)
        if k in unique or w.info.required_response!="K":
            continue
        path=ctl.trajectory(w,.1)
        t_cross=path[0][-1]+max(0.,view.road.section-path[1][-1])/max(2.,path[2][-1])
        if w.shift_step*.2+w.info.lateral_duration>18 or t_cross>65:
            continue
        change,total,delay=compare(view,path,{},base,cfg["round4_proxy"])
        if change<0 or delay>1e-8:
            continue
        est=disturbance(view,path)
        unique[k]=dict(plan=w, h0=(-total,w.shift_step,w.info.candidate_id),
                       h1=(est["delay_s"],est["speed_loss_m"],w.info.candidate_id),
                       projected_cross_s=t_cross)
    vals=list(unique.values())
    in_roster=[]
    for v in sorted(vals,key=lambda r:r["h0"])[:2]+sorted(vals,key=lambda r:r["h1"])[:2]:
        if v not in in_roster:
            in_roster.append(v)
    return in_roster[:CANDIDATE_LIMIT]


def service(raw, facts, t0, expected_successor):
    cross=sorted(r["vehicle_id"] for r in raw["crossings"] if
                 r["source"]=="R" and t0<=r["time"]<=t0+65)
    relay=(facts["next_id"]==expected_successor and facts["next_actual_admission_s"] is not None and
           facts["actual_merge_s"] is not None and facts["actual_merge_s"]-1e-8<=facts["next_actual_admission_s"]<=t0+25)
    goal=bool(facts["safe_completed"] and facts["actual_merge_s"]<=t0+18 and
              facts["focal_crossing_s"] is not None and facts["focal_crossing_s"]<=t0+65 and
              (not expected_successor or relay))
    return dict(eligible=goal,completed_ids=cross,expected_successor=expected_successor,successor_rule_met=bool(relay))


def task(job):
    out, diag, cfg, reg=job
    scene=next(c for c in cfg["scenarios"] if c["name"]==reg["scene"])
    state=open_checkpoint(diag,reg["checkpoint"]) if reg.get("checkpoint") else sample(cfg,scene,reg["seed"],reg["stratum"])
    base={k:v for k,v in reg.items() if k!="checkpoint"}
    if state is None:
        return dict(**base,status="no_registered_state",candidates=0,executed=0,goals=0,equal=False,rank_changed=False),[],[],[]
    cp,view=state
    t0=view.tick*.1
    expected=next((a.id for a in cp["waiting"]["R"] if a.id!=view.ego.id),None)
    base.update(ego_id=view.ego.id,observation_s=t0,waiting_successor=expected)
    roster=proposals(cfg,view)
    if not roster:
        return dict(**base,status="no_frozen_candidate",candidates=0,executed=0,goals=0,equal=False,rank_changed=False),[],[],[]
    ids=set()
    for c in roster:
        rear=c["plan"].info.rear_id
        for i,v in enumerate(sorted(view.main,key=lambda v:-v.s)):
            if v.id==rear:
                ids.update(x.id for x in sorted(view.main,key=lambda v:-v.s)[i:i+3])
    cfg=dict(cfg,trace_ids=sorted(ids))
    results=[]
    for n,c in enumerate(roster):
        model=c["plan"]
        facts,_,raw=trial(cfg,scene,reg["seed"],cp,view,model,reg["unit"],f"candidate_{n}",limit_s=90)
        result=service(raw,facts,t0,expected)
        results.append(dict(number=n, candidate=model.info.candidate_id, h0=c["h0"],h1=c["h1"],facts=facts,service=result,run=raw))
    assert len({digest(r["run"]["arrivals"]) for r in results})==1
    path=out/"candidate_shards"/f'{reg["unit"]}.json.gz'
    save_gzip(path,dict(unit=reg["unit"],results=results))
    ledger=[dict(unit=reg["unit"],file=path.relative_to(out).as_posix(),sha256=fingerprint(path),
                 paired_arrivals_sha256=digest(results[0]["run"]["arrivals"]))]
    h0=min(results,key=lambda r:r["h0"])
    h1=min(results,key=lambda r:r["h1"])
    online=dict(online_h0=h0["number"],online_h1=h1["number"],online_h0_goal=h0["service"]["eligible"],
                online_h1_goal=h1["service"]["eligible"],online_rank_changed=h0 is not h1,
                online_equal=bool(h0 is not h1 and h0["service"]["eligible"] and h0["service"]==h1["service"]))
    details=[dict(unit=reg["unit"],candidate=r["candidate"],slot=r["number"],safe_executed=r["facts"]["safe_completed"],
                  actual_start_s=r["facts"]["actual_start_s"],actual_merge_s=r["facts"]["actual_merge_s"],
                  actual_cross_s=r["facts"]["focal_crossing_s"],**r["service"]) for r in results]
    matching=defaultdict(list)
    for r in results:
        if r["service"]["eligible"]:
            matching[tuple(r["service"]["completed_ids"])].append(r)
    valid_groups=[g for g in matching.values() if len(g)>=2]
    row=dict(**base,**online,status="equal_service" if valid_groups else "no_dual_executed_service",
             candidates=len(results),executed=sum(r["facts"]["safe_completed"] for r in results),
             goals=sum(r["service"]["eligible"] for r in results),equal=bool(valid_groups),rank_changed=False)
    if valid_groups:
        group=min(valid_groups,key=lambda g:min(r["h0"] for r in g))
        a=min(group,key=lambda r:r["h0"])
        b=min(group,key=lambda r:r["h1"])
        facts=compare_mainline(b["run"],a["run"],t0,t0+90)
        row.update(rank_changed=a is not b,h0=a["candidate"],h1=b["candidate"],
                   independent_pair_for_delay=a is not b,matched_ids=a["service"]["completed_ids"],
                   h0_merge_s=a["facts"]["actual_merge_s"],h1_merge_s=b["facts"]["actual_merge_s"],
                   h0_cross_s=a["facts"]["focal_crossing_s"],h1_cross_s=b["facts"]["focal_crossing_s"],
                   h0_relay_s=a["facts"]["next_actual_admission_s"],h1_relay_s=b["facts"]["next_actual_admission_s"],**facts)
        if "paired_delay_s" in facts:
            row["h0_delay_proxy_s"]=a["h1"][0]
            row["h1_delay_proxy_s"]=b["h1"][0]
    return row,details,ledger,[]


def register(out,diag,cfg):
    cfg_scenes=[r["name"] for r in cfg["scenarios"]]
    seeds=read_json(diag/"seed_registration.json")["reserved"]
    inv=csvrows(diag/"successor_snapshot_inventory.csv")
    cases=[]
    for name in ("near_high","low_high"):
        choices=[r for r in inv if r["scene"]==name and r["selection"]=="first_control"]
        ranks=sorted(choices,key=lambda r:(r["phase"]=="warmup",float(r["time_s"])))
        seen=set()
        for r in ranks:
            if r["seed"] in seen:
                continue
            seen.add(r["seed"])
            cases.append(dict(unit=f'development-{r["snapshot_id"]}',split="development",scene=name,seed=int(r["seed"]),
                              stratum="real_successor",checkpoint=r))
            if len(seen)==3:
                break
    for i,n in enumerate(seeds["micro_development"][:4]):
        scene=cfg_scenes[i%len(cfg_scenes)]
        cases.append(dict(unit=f"development-fixed-{scene}-{n}",split="development",scene=scene,seed=n,stratum="fixed_150s"))
    for i,n in enumerate(seeds["micro_holdout"]):
        scene=cfg_scenes[i%len(cfg_scenes)]
        stratum="fixed_150s" if (i//len(cfg_scenes))%2 else "first_moving"
        cases.append(dict(unit=f"holdout-{scene}-{n}",split="holdout",scene=scene,seed=n,stratum=stratum))
    definition=dict(roster=cases, source=source_files(), runner_sha256=fingerprint(Path(__file__)),
         cutoff_s=dict(merge=18,waiting_successor_entry=25,crossing=65,observe=90),
         max_replayed_candidates=CANDIDATE_LIMIT, metric="matched actual ramp IDs; same booked successor if waiting; same mainline cohort",
         sampling="development actual handoffs + fixed times; holdout fixed time and moving, no post hoc selection",
         estimand="mechanism within groups with at least two successful paths; all online ranking failures preserved")
    path=out/"service_registration.json"
    if path.exists():
        assert read_json(path)==definition
    else:
        write_json(path,definition)
    return cases


def run(out,diag,workers):
    out.mkdir(parents=True,exist_ok=True)
    cfg=yaml.safe_load((BASE/"frozen_config.yaml").read_text(encoding="utf8"))
    roster=register(out,diag,cfg)
    rows,details,ledger=[],[],[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i,f in enumerate(as_completed([pool.submit(task,(out,diag,cfg,r)) for r in roster]),1):
            a,b,c,_=f.result()
            rows.append(a); details.extend(b); ledger.extend(c)
            if i%10==0 or i==len(roster):
                print(f"R9-3 micro {i}/{len(roster)} registered tasks replayed",flush=True)
    rows.sort(key=lambda r:r["unit"])
    hold=[r for r in rows if r["split"]=="holdout"]
    matched=[r for r in rows if r["equal"]]
    selected=[r for r in matched if r["split"]=="holdout" and r["rank_changed"]]
    effect=interval([r["paired_delay_s"] for r in selected if r["paired_delay_s"] is not None],
                    np.random.default_rng(cfg["bootstrap_seed"]),cfg["bootstrap_draws"])
    for name, data in (("service_eligibility_funnel",rows),("candidate_replay",details),("same_service_pairs",matched),
                       ("mainline_delay_pairs",[r for r in matched if r["rank_changed"]]),("run_ledger",ledger)):
        write_csv(out/f"{name}.csv",data)
    gate=dict(status="micro_complete",passed=False,registered=len(roster),holdout=len(hold),
              holdout_two_nominated=sum(r["candidates"]>=2 for r in hold),
              holdout_two_safely_executed=sum(r["executed"]>=2 for r in hold),
              holdout_two_goals=sum(r["goals"]>=2 for r in hold),
              holdout_equal=sum(r["equal"] for r in hold),holdout_ranking_changed=len(selected),
              holdout_online_equal=sum(r.get("online_equal",False) for r in hold), paired_delay=effect,
              continuous_started=False, development_equal=sum(r["equal"] for r in rows if r["split"]=="development"))
    write_json(out/"gate_equal_service.json",gate)
    plot(out,selected)
    print(gate,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=OUT)
    p.add_argument("--diagnosis",type=Path,default=DIAG)
    p.add_argument("--workers",type=int,default=3)
    args=p.parse_args()
    run(args.out.resolve(),args.diagnosis.resolve(),args.workers)

