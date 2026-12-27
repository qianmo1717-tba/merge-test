"""Prespecified same-head service tasks and complete paired mainline delay."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from statistics import mean

import numpy as np

from merge_exp import round4_control as ctl
from merge_exp.cli import fingerprint, freeze, read_json, source_files, write_json
from merge_exp.metrics import interval, save_figure, write_csv
from merge_exp.round4_proxy import compare, disturbance
from merge_exp.round7 import settings_for_arm as old_arm
from merge_exp.round8 import real_windows
from merge_exp.sim import arrivals, simulate
from round7_develop import save_gzip
from round8_audit import ROOT, RUNS, digest
from round8_windows import model, prior_search, trial


def sample(cfg,scene,seed,stratum):
    observed={}
    selected={}
    table=arrivals(scene,seed,1020)

    def choose(tick,ego,waiting,controller):
        if selected or ego is None or tick%2 or controller.merge or abs(ego.d+3.5)>1e-8:
            return None
        wanted=(ego.v>=8 and 304<=ego.s<=380 and tick<1200) if stratum=="first_moving" else tick==1500
        if wanted:
            selected[tick]=True
            return stratum
        return None

    def inspect(view,controller,low):
        if view.tick in selected:
            observed[view.tick]=view

    cap=1202 if stratum=="first_moving" else 1502
    r=simulate(cfg,scene,seed,"w00",model(),arrival_table=table,checkpoint_selector=choose,observe_step=inspect,stop_at_tick=cap)
    if not r["checkpoints"]:
        return None
    _,checkpoint=r["checkpoints"][0]
    return checkpoint,observed[checkpoint["tick"]]


def h0_h1(cfg,view):
    prior=prior_search(view,cfg,False)[0]
    alternatives=real_windows(view,.1,.2,cfg,expanded=True)[0]
    contenders={}
    target=ctl.baseline_path(view,.1)
    for w in (*prior,*alternatives):
        key=(w.info.front_id,w.info.rear_id,w.shift_step,w.info.lateral_duration,tuple(round(float(j),6) for j in w.jerk))
        if w.info.required_response!="K" or key in contenders:
            continue
        # The service deadline is fixed before inspecting the replay, and the same safety filter applies to both ranks.
        path=ctl.trajectory(w,.1)
        cross_projection=path[0][-1]+max(0.,view.road.section-path[1][-1])/max(2.,path[2][-1])
        if w.shift_step*.2+w.info.lateral_duration>18 or cross_projection>65:
            continue
        delta,tot,delay=compare(view,path,{},target,cfg["round4_proxy"])
        if delta<0 or delay>1e-8:
            continue
        pred=disturbance(view,path)
        contenders[key]=(w,(-tot,w.info.t_lateral_window[0]+w.info.lateral_duration,w.info.candidate_id),pred)
    if not contenders:
        return None,None,0
    h0=min(contenders.values(),key=lambda a:a[1])
    h1=min(contenders.values(),key=lambda a:(a[2]["delay_s"],a[2]["speed_loss_m"],a[1]))
    return h0,h1,len(contenders)


def compare_mainline(run_a,run_b,start,end):
    left,right=({r["vehicle_id"]:r for r in out["vehicles"] if r["source"]=="M"} for out in (run_a,run_b))
    assert left.keys()==right.keys()
    cohort=[k for k,v in left.items() if start<=v["scheduled"]<start+30 or
            (v["admitted"] is not None and v["admitted"]<start and (v["crossing"] is None or v["crossing"]>=start))]
    def span(r):
        return (r["crossing"] if r["crossing"] is not None else end)-(r["admitted"] if r["admitted"] is not None else end)
    complete=[k for k in cohort if left[k]["crossing"] is not None and right[k]["crossing"] is not None]
    full=mean(span(left[k])-span(right[k]) for k in complete) if complete and len(complete)==len(cohort) else None
    sec=lambda out:sum(r["source"]=="M" and start<=r["time"]<end for r in out["crossings"])
    return dict(main_cohort=len(cohort),censored=len(cohort)-len(complete),difference_main_crossings=sec(run_a)-sec(run_b),
                paired_delay_s=full,paired_restricted_delay_s=mean(span(left[k])-span(right[k]) for k in cohort) if cohort else None,
                paired_end_to_end_s=mean(left[k]["crossing"]-right[k]["crossing"] for k in complete) if full is not None else None)


def unit(job):
    out,cfg,row=job
    scene=next(s for s in cfg["scenarios"] if s["name"]==row["scene"])
    ident=row["unit"]
    state=sample(cfg,scene,row["seed"],row["stratum"])
    if state is None:
        return dict(**row,status="no_prespecified_state",comparable=False,candidate_count=0),[],[]
    cp,view=state
    t0=view.tick*.1
    label=dict(**row,ego_id=view.ego.id,observation_s=t0,evidence_phase="warmup" if t0<120 else "maintained_arrivals")
    h0,h1,n=h0_h1(cfg,view)
    if n<2:
        return dict(**label,status="fewer_than_two_eligible_candidates",candidate_count=n,comparable=False),[],[]
    ids={p[0].info.rear_id for p in (h0,h1)}
    roots=frozenset(ids)
    order=sorted(view.main,key=lambda v:-v.s)
    for i,c in enumerate(order):
        if c.id in roots:
            ids.update(v.id for v in order[i+1:i+3])
    annotated=dict(cfg,trace_ids=sorted(x for x in ids if x and not x.startswith("@")))
    first,_,ref=trial(annotated,scene,row["seed"],cp,view,h0[0],ident,"H0",limit_s=90)
    if h1[0] is h0[0]:
        other,changed=dict(first),ref
    else:
        other,_,changed=trial(annotated,scene,row["seed"],cp,view,h1[0],ident,"H1",limit_s=90)
    assert ref["arrivals"]==changed["arrivals"]
    def service(out,info):
        ramp_ids=sorted(r["vehicle_id"] for r in out["crossings"] if r["source"]=="R" and t0<=r["time"]<=t0+65)
        return dict(ego_goal=bool(info["safe_completed"] and info["actual_merge_s"]<=t0+18 and
                                 info["focal_crossing_s"] is not None and info["focal_crossing_s"]<=t0+65),
                    completed_ids=ramp_ids,successor_relay=bool(info["proved_relay"] and info["next_actual_admission_s"]<=t0+25),
                    successor_id=info["next_id"])
    a,b=service(ref,first),service(changed,other)
    comparable=a["ego_goal"] and b["ego_goal"] and a==b
    facts=compare_mainline(changed,ref,t0,t0+90)
    result=dict(**label,status="same_service" if comparable else "service_mismatch",comparable=comparable,candidate_count=n,
                different_ranking=h1[0] is not h0[0],h0_id=h0[0].info.candidate_id,h1_id=h1[0].info.candidate_id,
                h0_predicted_delay_s=h0[2]["delay_s"],h1_predicted_delay_s=h1[2]["delay_s"],
                h0_service=a,h1_service=b,h0_focal_release_s=first["actual_merge_s"],h1_focal_release_s=other["actual_merge_s"],
                first_h0_success=first["safe_completed"],first_h1_success=other["safe_completed"],**facts)
    if a["ego_goal"] and b["ego_goal"]:
        result["shift_time_delta_s"]=other["actual_start_s"]-first["actual_start_s"]
    if facts["paired_delay_s"] is not None:
        result["higher_rank_reduces_actual_delay"]=facts["paired_delay_s"]<-1e-8
    speed_tracks=defaultdict(dict)
    for family,outcome in (("h0",ref),("h1",changed)):
        for r in outcome["trace"]:
            if r["vehicle_id"] in ids and t0<=r["time"]<t0+12:
                speed_tracks[r["vehicle_id"],family][r["tick"]]=r
    disturbance_rows=[]
    for vid in sorted(ids):
        left,right=(speed_tracks[vid,f] for f in ("h1","h0"))
        ks=sorted(left.keys()&right.keys())
        if not ks:
            continue
        disturbance_rows.append(dict(unit=ident,id=vid,samples=len(ks),loss_integral_m=sum(max(0.,right[k]["speed"]-left[k]["speed"]) for k in ks)*.2,
                                     max_extra_braking=max(max(0.,right[k]["acceleration"]-left[k]["acceleration"]) for k in ks)))
    rawpath=out/"paired_shards"/(ident+".json.gz")
    save_gzip(rawpath,dict(h0=ref,h1=changed,registration=row,h0_result=first,h1_result=other))
    ledger=[dict(unit=ident,file=rawpath.relative_to(out).as_posix(),sha256=fingerprint(rawpath),arrival_sha256=digest(ref["arrivals"]))]
    return result,disturbance_rows,ledger


def run(out,workers):
    out.mkdir(parents=True,exist_ok=True)
    cfg=freeze(ROOT/"configs/round8_development.yaml")
    reserv=read_json(RUNS/"round8-window-audit/seed_registration.json")["reserved"]
    roster=[dict(unit=f'{split}-{scene["name"]}-{s}',split=split,scene=scene["name"],seed=s,
                 stratum="first_moving" if i%2==0 else "fixed_150s")
            for split in ("development","holdout") for scene in cfg["scenarios"] for i,s in enumerate(reserv[f"equal_service_{split}"])]
    definition=dict(roster=roster,source=source_files(),focal_merge_within_s=18,focal_crossing_within_s=65,
                    same_successor_id_and_waiting_relay_by_s=25,mainline_cohort_reservations_s=30,observation_end_s=90,
                    matching="same actual ramp crossing ID set, same focal head and waiting-successor rule; all roster outcomes published",
                    selection="H0 legacy score; H1 predicted mainline delay and short chain speed debt; same eligibility before seeing replay",
                    no_continuous_comparison_without_recovery=True)
    registry=out/"service_registration.json"
    if registry.exists():
        assert read_json(registry)==definition
    else:
        write_json(registry,definition)
    all_rows,by_vehicle,ledger=[],[],[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i,f in enumerate(as_completed([pool.submit(unit,(out,cfg,row)) for row in roster]),1):
            case,dist,meta=f.result()
            all_rows.append(case); by_vehicle.extend(dist); ledger.extend(meta)
            if i%10==0 or i==len(roster):
                print(f"R8-3 micro {i}/{len(roster)} service tasks",flush=True)
    all_rows.sort(key=lambda r:r["unit"])
    for stem,rows in (("same_service_candidate_pairs",all_rows),("service_fulfillment",all_rows),
                      ("mainline_delay_pairs",[r for r in all_rows if r["comparable"]]),("disturbance_by_vehicle",by_vehicle),("run_ledger",ledger)):
        write_csv(out/f"{stem}.csv",rows)
    hold=[r for r in all_rows if r["split"]=="holdout"]
    matched=[r for r in hold if r["comparable"]]
    sample=[r["paired_delay_s"] for r in matched if r["paired_delay_s"] is not None]
    effect=interval(sample,np.random.default_rng(cfg["bootstrap_seed"]),cfg["bootstrap_draws"])
    changed=sum(bool(r["different_ranking"]) for r in matched)
    passes=len(sample)>=5 and changed>=2 and effect["upper"] is not None and effect["upper"]<0
    write_json(out/"gate_equal_service.json",dict(status="micro_mechanism_pass" if passes else "evidence_insufficient",passed=passes,
               tasks=len(all_rows),holdout=len(hold),holdout_two_eligible=sum(r["candidate_count"]>=2 for r in hold),
               holdout_service_equal=len(matched),holdout_changed_rank=changed,holdout_paired_delay=effect,
               holdout_nonwarmup_equal=sum(r["evidence_phase"]!="warmup" for r in matched),continuous_tested=False))
    plot(out,matched)


def plot(out,matched):
    import matplotlib.pyplot as plt

    fig,axis=plt.subplots(figsize=(8,4.1))
    rows=[r for r in matched if r["paired_delay_s"] is not None]
    if rows:
        y=[r["paired_delay_s"] for r in rows]
        axis.bar(range(len(rows)),y,color="#2a718f")
        axis.set(xticks=range(len(rows)),xticklabels=[str(r["seed"]) for r in rows],xlabel="Holdout seed")
        axis.tick_params(axis="x",rotation=35)
    else:
        axis.text(.5,.5,"No same-service pair with complete delay",ha="center",transform=axis.transAxes)
    axis.axhline(0,color=".4",lw=.7)
    axis.set(ylabel="H1 − H0 mainline delay (s/vehicle)",title="Prespecified same-service holdout")
    save_figure(fig,out/"figures","same_service_delay")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=RUNS/"round8-equal-service")
    p.add_argument("--workers",type=int,default=3)
    opt=p.parse_args()
    run(opt.out,opt.workers)
