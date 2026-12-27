"""Paired R5-2 snapshot audit with a bounded offline reference and guarded replay."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

import numpy as np

from merge_exp.cli import fingerprint, freeze, load_model, source_files, write_json
from merge_exp.driver import LENGTH, ObservableState, Road, Vehicle
from merge_exp.game import gaps, nominal_direct
from merge_exp.metrics import save_figure, write_csv
from merge_exp.planner import projected_ego, time_axis
from merge_exp.round4_control import Active, Runtime, all_gaps
from merge_exp.round4_graph import Window, windows
from merge_exp.round5_recovery import FRONT, REAR, recovery_pairs, recovery_wait, settings_for_arm
from merge_exp.safety import sampled_stop
from merge_exp.sim import Controller, simulate
from merge_exp.spacetime import Candidate
from merge_exp.upstream import search as legacy_search

ROOT=Path(__file__).resolve().parents[1]


def sample(job):
    cfg, scene, seed=job
    model=load_model(ROOT/"runs"/cfg["baseline_run"])
    labels=defaultdict(set)
    captured=0

    def selector(view, now, trip, controller):
        nonlocal captured
        if captured>=7:
            return None
        if controller.merge is not None or controller.observation is not None:
            return None
        ident=view.ego.id
        age=now-trip["admitted"]
        available=labels[ident]
        stages=(("admission",True),("early_motion",age>=3.0),("ten_seconds",age>=10.0),
                ("first_low",age>=3 and view.ego.v<=0.25),
                ("long_idle",age>=25 and view.ego.v<=0.25),
                ("late_hold",age>=70 and view.ego.v<=0.25))
        for name, eligible in stages:
            if eligible and name not in available:
                available.add(name)
                captured+=1
                return name
        return None

    profile=dict(cfg,round5_recovery=False,enforce_deadline=False, warmup=0,count_time=125,followup=0,
                 trace_continuous=False,parking_model="legacy")
    out=simulate(profile,scene,seed,"p1",model,snapshot_selector=selector)
    shots=out["snapshots"]
    for shot in shots:
        shot["snapshot_id"]=f'{scene["name"]}-{seed}-{shot["ego"]["id"]}-{shot["tick"]}'
    return shots


def reconstruct(shot, cfg):
    return ObservableState(0,Road(**cfg["road"]),Vehicle(**shot["ego"]),
           tuple(Vehicle(**car) for car in shot["main"]),shot["scenario"].get("supply"),
           shot["estimated_main_rate"],shot["outlet_wait"])


def direct_window(view, option, cfg):
    dt, control=cfg["dt_sim"],cfg["dt_control"]
    front,rear=option.gap.key
    key=(front or FRONT,rear or REAR)
    if key not in recovery_pairs(view):
        return None
    duration=option.duration
    t=time_axis(dt,round((duration+control)/control)*control)
    s,v,a,j=projected_ego(view.ego,option.accel,dt,len(t))
    info=Candidate("legacy-direct:"+":".join(key),*key,(0,0),(0,0),view.ego.s,view.ego.v,
                   duration,(),(),option.accel,"K",
                   (option.front_margin,option.rear_margin,view.road.ramp_end-LENGTH/2-s[round(duration/dt)-1]),control)
    return Window(info,tuple(j[::round(control/dt)]),tuple(s),tuple(v),tuple(a),0)


def guarded_trial(cfg, shot, focused, model, baseline):
    scene,seed=shot["scenario"],shot["seed"]
    profile=dict(cfg,warmup=0,count_time=60,followup=90,trace_continuous=False,
                 enforce_deadline=False,graph_budget_ms=0,round5_causal_handoff=True)
    if focused is None:
        return simulate(dict(profile,round5_recovery=False,parking_model="sampled_graph"),scene,seed,
                        "deterministic",model,snapshot=shot)
    from merge_exp import round4_control as ctl
    from merge_exp.planner import LongitudinalMPC

    original=Controller.calculate
    solver=LongitudinalMPC.solve
    original_safety=ctl.merge_safety
    callbacks={}
    current=None
    ident=shot["ego"]["id"]

    def solve(mpc,ego,ps,pv,lower,upper):
        out=solver(mpc,ego,ps,pv,lower,upper)
        overlap=(np.isfinite(lower)&np.isfinite(upper))
        callbacks[current]=dict(qp_status="solved" if out is not None else
                                "inconsistent_bounds" if np.any(lower>upper) else "infeasible_or_iteration_limit",
                                bound_width_m=float(np.min(upper[overlap]-lower[overlap])) if overlap.any() else None)
        return out

    def safety(*args,**kwargs):
        out=original_safety(*args,**kwargs)
        if current is not None and np.ndim(out[0])==0:
            callbacks.setdefault(current,{}).update(physical_path_passed=bool(out[0]),
                         actual_front_margin_m=float(out[1]),actual_rear_margin_m=float(out[2]))
        return out

    def pilot(controller, view):
        nonlocal current
        current = view.tick if view.ego.id==ident else None
        if view.ego.id != ident and controller.round4_runtime is not None:
            controller.round4_runtime=None
            controller.strategy="deterministic"
        elif view.tick==0 and controller.round4_runtime is not None:
            controller.reset_for(view.ego)
            runtime=controller.round4_runtime
            runtime.head=ident
            runtime.active=Active(focused,0)
        return original(controller,view)

    Controller.calculate=pilot
    LongitudinalMPC.solve=solve
    ctl.merge_safety=safety
    try:
        out=simulate(profile,scene,seed,"d11",model,snapshot=shot)
    finally:
        Controller.calculate=original
        LongitudinalMPC.solve=solver
        ctl.merge_safety=original_safety
    assert out["arrivals"]==baseline["arrivals"]
    a,b=out["metrics"],baseline["metrics"]
    base={v["vehicle_id"]:v["crossing"] for v in baseline["vehicles"]
          if v["source"]=="M" and v["scheduled"]<60 and v["crossing"]!=-1}
    cand={v["vehicle_id"]:v["crossing"] for v in out["vehicles"] if v["vehicle_id"] in base}
    paired=[cand[key]-val for key,val in base.items() if val is not None and cand[key] is not None]
    complete=bool(base and len(paired)==len(base))
    delay=float(np.mean(paired)) if complete else None
    merged=next(v["merged"] for v in out["vehicles"] if v["vehicle_id"]==ident)
    committed=any(d["reason"]=="round4_shift" and d["executed"] and d.get("candidate")==focused.info.candidate_id
                  for d in out["decisions"])
    related=[h for h in out["hazards"] if ident in h["vehicle_ids"].split("|")
             and h["type"] in ("collision","gap_violation","out_of_bounds")]
    unsafe_control=any(d["ego_id"]==ident and d["reason"]=="guard_no_safe_action" for d in out["decisions"])
    delta=a["main_count"]-b["main_count"]
    verified=bool(committed and merged is not None and not related and not unsafe_control and
                  complete and delta>=0 and delay<=1e-8)
    rejected = next((d for d in out["decisions"] if d.get("candidate")==focused.info.candidate_id
                     and d["reason"] in ("round4_shift_rejected","round4_prefix_rejected","round4_window_lost")),None)
    evidence=callbacks.get(rejected["tick"],{}) if rejected else {}
    return dict(**evidence,replay_reject=rejected["reason"] if rejected else None,
                replay_cause=(rejected.get("reject_reason") or rejected.get("guard_reason"))
                             if rejected else None,
                committed=committed,merged_s=merged,ego_safety_events=len(related),
                unsafe_control=unsafe_control, delta_main_count=delta,delta_main_delay=delay,
                compared_main=len(base),censored_main=len(base)-len(paired),verified=verified,
                failure="no_commit" if not committed else "safety" if related or unsafe_control else
                    "merge_incomplete" if merged is None else "censored" if not complete else
                    "mainline_guard" if not verified else None)


def audit(job):
    cfg,shot=job
    view=reconstruct(shot,cfg)
    dt,control=cfg["dt_sim"],cfg["dt_control"]
    model=load_model(ROOT/"runs"/cfg["baseline_run"])
    base=settings_for_arm(cfg,"d00")
    p1,_,direct,old=legacy_search(view,dt,cfg["upstream_preview_s"],cfg["upstream_spacing_s"],
                                  cfg["upstream_reserve_m"],cfg["upstream_hold_s"])
    variants={
        "online_d00":(base,45),
        "uncapped_only":(base,0),
        "d11_budget_90":(settings_for_arm(cfg,"d11"),90),
        "open_only":(dict(base,graph_open_bounds=True),45),
        "time_only":(dict(base,graph_stride=0.6),45),
        "speed_only":(dict(base,graph_refine_speed=True),45),
        "online_d11":(settings_for_arm(cfg,"d11"),45),
        "offline_expanded":(dict(settings_for_arm(cfg,"d11"),graph_width=18,
                           graph_horizon=12,graph_stride=0.4,graph_candidates=24),0),
    }
    found, audit_rows = {}, []
    for name,(settings,budget) in variants.items():
        start=perf_counter()
        possible,counts=windows(view,dt,control,settings,start+budget/1000 if budget else None)
        found[name]=possible
        def summary(ch):
            return (ch.info.front_id,ch.info.rear_id,ch.info.t_lateral_window[0])
        audit_rows.append(dict(snapshot_id=shot["snapshot_id"], variant=name,returned=len(possible),
                           K=sum(w.info.required_response=="K" for w in possible),
                           Y=sum(w.info.required_response=="Y" for w in possible),
                           candidates=[summary(w) for w in possible],wall_ms=(perf_counter()-start)*1000,
                           inner_cap_ms=budget or None,**counts))
    audit_rows.append(dict(snapshot_id=shot["snapshot_id"],variant="p1",returned=int(p1 is not None),
                          immediate=len(direct), candidates=[p1.gap.key] if p1 else [],
                          nominal_K=old["feasible"],**{k:old[k] for k in ("front","rear","tail")}))
    end=view.road.ramp_end-LENGTH/2
    e=view.ego
    stop=sampled_stop(e.s,e.v,e.a,dt,control,end)
    _,remaining,required=recovery_wait(view)
    info=dict(snapshot_id=shot["snapshot_id"],scene=shot["scenario"]["name"],seed=shot["seed"],
        time_s=shot["time"],vehicle_id=e.id,source="p1_continuous",selection=shot["selection"],
        position_m=e.s,speed_mps=e.v,acceleration_mps2=e.a,road_remaining_m=remaining,
        restart_space_m=required,space_surplus_m=remaining-required,stop_margin_m=stop.margin,
        stop_status=stop.status,visible_ids=[v.id for v in view.main],
        waited_s=shot["time"]-shot["admitted"][e.id])
    selected={}
    for name in ("online_d00","online_d11","offline_expanded"):
        pick=next((w for w in found[name] if w.info.required_response=="K"),None)
        if pick:
            key=(pick.info.front_id,pick.info.rear_id,pick.shift_step,pick.info.lateral_duration)
            selected.setdefault(key,(name,pick))
    for option in nominal_direct(view,dt,gaps(view))[:1]:
        window=direct_window(view,option,cfg)
        if window:
            key=(window.info.front_id,window.info.rear_id,0,window.info.lateral_duration)
            selected.setdefault(key,("p1_direct",window))
    reference=guarded_trial(cfg,shot,None,model,None) if selected else None
    trial=[]
    for origin,w in selected.values():
        result=guarded_trial(cfg,shot,w,model,reference)
        f,r=w.info.front_id,w.info.rear_id
        start=w.info.t_lateral_window[0]
        matched=[name for name,cands in found.items() if any(
            (c.info.front_id,c.info.rear_id)==(f,r) and
            abs(c.info.t_lateral_window[0]-start)<=control+1e-8 for c in cands)]
        trial.append(dict(snapshot_id=shot["snapshot_id"],origin=origin,candidate_id=w.info.candidate_id,
                   front=f,rear=r,start_s=start,duration_s=w.info.lateral_duration,
                   first_front_margin_m=w.info.margins[0],first_rear_margin_m=w.info.margins[1],
                   tail_margin_m=w.info.margins[2],aligned_speed_mps=w.info.v_align,
                   matched_variants="|".join(matched),**result))
    return info,audit_rows,trial


def plot(out, inventory, trials):
    import matplotlib.pyplot as plt

    counts=Counter(r["verified"] for r in trials)
    fig, axis=plt.subplots(figsize=(7,4))
    names=("Snapshots","Candidates replayed","Committed","Verified")
    axis.barh(names,(len(inventory),len(trials),sum(r["committed"] for r in trials),counts[True]),color="#2a6f97")
    axis.set(xlabel="Number",title="R5 candidate screening and guarded replay")
    save_figure(fig,out/"figures","candidate_funnel")
    fig,(a,b)=plt.subplots(2,1,sharex=True,figsize=(8,5.4))
    for scene,s in (("near_high",85001),("low_high",85001)):
        segment=[r for r in inventory if r["scene"]==scene and r["seed"]==s]
        ids=list(dict.fromkeys(r["vehicle_id"] for r in segment))
        if not ids:
            continue
        path=[r for r in segment if r["vehicle_id"]==ids[0]]
        a.plot([r["time_s"] for r in path],[r["position_m"] for r in path],".-",label=scene)
        b.plot([r["time_s"] for r in path],[r["speed_mps"] for r in path],".-")
    a.legend()
    a.set(ylabel="Ego position (m)")
    b.set(ylabel="Ego speed (m/s)",xlabel="Simulation time (s)")
    save_figure(fig,out/"figures","head_state")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--workers",type=int,default=2)
    parser.add_argument("--snapshots",type=Path)
    args=parser.parse_args()
    cfg=freeze(args.config)
    args.out.mkdir(parents=True,exist_ok=False)
    jobs=[(cfg,sc,seed) for sc in cfg["scenarios"] for seed in cfg["seeds"]]
    if args.snapshots:
        from merge_exp.cli import read_json

        snapshots=read_json(args.snapshots)
    else:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            snapshots=[r for group in pool.map(sample,jobs) for r in group]
    write_json(args.out/"snapshots.json",snapshots)
    print(f"[R5-2] collected {len(snapshots)} snapshots",flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results=[]
        for i,value in enumerate(pool.map(audit,((cfg,s) for s in snapshots)),1):
            results.append(value)
            if i%30==0:
                print(f"[R5-2] audited {i}/{len(snapshots)}",flush=True)
    inventory, counts, trials = zip(*results)
    counts=[r for group in counts for r in group]
    trials=[r for group in trials for r in group]
    write_csv(args.out/"snapshot_inventory.csv",inventory)
    write_csv(args.out/"candidate_audit.csv",counts)
    write_csv(args.out/"candidate_replay.csv",trials)
    positives=[r for r in trials if r["verified"]]
    summary=[]
    for arm in sorted({r["variant"] for r in counts}):
        rows=[r for r in counts if r["variant"]==arm]
        hits=[r for r in positives if arm in r["matched_variants"].split("|")]
        summary.append(dict(variant=arm,snapshots=len(rows),with_candidates=sum(r["returned"]>0 for r in rows),
                            timed_out=sum(r.get("budget_exhausted",False) for r in rows),
                            verified_reference=len(positives),matched_verified=len(hits),
                            reference_snapshots=len({r["snapshot_id"] for r in positives}),
                            matched_snapshots=len({r["snapshot_id"] for r in hits})))
    write_csv(args.out/"candidate_summary.csv",summary)
    plot(args.out,inventory,trials)
    stats=Counter(r["scene"] for r in inventory)
    write_json(args.out/"manifest.json",dict(status="complete",snapshots=dict(stats),
                distinct_heads=len({(r["scene"],r["seed"],r["vehicle_id"]) for r in inventory}),
                replayed=len(trials),verified_natural_ks=len(positives),source=source_files(),
                config_sha256=fingerprint(args.config),
                roster="up to seven causal snapshots from each development scene/seed; P1 trajectory",
                selection="one earliest natural plan per graph variant and one representable legacy direct",
                artifacts={p.name:fingerprint(p) for p in args.out.glob("*.csv")}))
    print(f"[R5-2] verified {len(positives)} of {len(trials)} microscopic replays",flush=True)


if __name__=="__main__":
    main()
