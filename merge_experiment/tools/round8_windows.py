"""Same-checkpoint search, execution-stage diagnosis and actual queued relay audit."""

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from time import perf_counter

import numpy as np

from merge_exp import round4_control as ctl
from merge_exp.cli import fingerprint, freeze, load_model, read_json, source_files, write_json
from merge_exp.corridor import adverse_corridor
from merge_exp.driver import LENGTH
from merge_exp.metrics import save_figure, write_csv
from merge_exp.planner import mpc
from merge_exp.round4_graph import windows
from merge_exp.round5_recovery import recovery_pairs
from merge_exp.round7 import early_windows
from merge_exp.round8 import moving_pairs, real_windows, settings_for_arm
from merge_exp.sim import Controller, arrivals, simulate
from round5_review import csvrows
from round6_replay import offline_feasible
from round8_audit import ROOT, RUNS, digest
from round8_capture import open_checkpoint


@lru_cache(maxsize=1)
def model():
    return load_model(RUNS/"round7-recovery")


def prior_search(view,cfg,cutoff):
    settings=settings_for_arm(cfg,"w01")
    started=perf_counter()
    deadline=started+.045 if cutoff else None
    e,early=early_windows(view,.1,.2,settings,recovery_pairs(view),started+.018 if cutoff else None)
    found,counts=windows(view,.1,.2,settings,deadline)
    return e+found,dict(**counts,**early),None


def value(x):
    return float(x) if np.isfinite(x) else None


def corridor_rows(snapshot,plan,view,pair,search,*,forecast_launch=0., stage="predicted"):
    band=adverse_corridor(view,plan,pair,.1,.2,forecast_launch=forecast_launch)[0]
    rows=[]
    for i,t in enumerate(band.times):
        up,lo=band.upper[i],band.lower[i]
        width=up-lo
        front_pos,front_v=(r[i] for r in band.front) if band.front is not None else (None,None)
        rear_pos,rear_v=(r[i] for r in band.rear) if band.rear is not None else (None,None)
        rows.append(dict(snapshot_id=snapshot,candidate=plan.info.candidate_id,variant=search,stage=stage,
                         observation_s=view.tick*.1,launch_s=view.tick*.1+forecast_launch,sample_s=t,
                         overlap=bool(band.overlap[i]),lower_m=value(lo),upper_m=value(up),width_m=value(width),
                         upper_source="open" if not np.isfinite(up) else "ramp_front_edge" if band.road_upper[i]<=band.front_upper[i] else "front_vehicle",
                         lower_source="rear_vehicle" if np.isfinite(lo) else "open",front_id=pair.key[0],rear_id=pair.key[1],
                         front_kind=pair.front.source if pair.front else "open",rear_kind=pair.rear.source if pair.rear else "open",
                         front_s=front_pos,rear_s=rear_pos,front_v=front_v,rear_v=rear_v,e_reference_s=band.position[i],
                         e_reference_v=band.speed[i],remaining_at_observation_m=view.road.ramp_end-LENGTH/2-view.ego.s))
    return band,rows


def trial(cfg,scene,seed,cp,view,plan,snapshot,variant,*,limit_s=90.,bounded_pairs=False):
    """Force only the registered candidate; keep the actual trajectory and timer guards."""
    table=arrivals(scene,seed,1020)
    original,shift=Controller.calculate,ctl.recovery_shift
    target=cp["tick"]
    ego=view.ego.id
    driven=[]
    solve_info={}
    executions=[]
    sampled=[]
    # Resume the exact traffic history. Only route the focal decision through the candidate under audit.
    from copy import copy

    state=dict(cp,controller=copy(cp["controller"]))
    state["controller"].settings=dict(state["controller"].settings,round8_moving=True,round8_local_only=bounded_pairs,
                                      round7_local_coverage=bounded_pairs)
    stage_end=min(10200, target+round(limit_s/.1))
    path_id=plan.info.candidate_id

    def execute(controller,observed):
        if observed.tick==target:
            if observed==view:
                controller.reset_for(observed.ego)
                runtime=controller.round4_runtime
                runtime.head=ego
                runtime.active=ctl.Active(plan,target)
                driven.append(True)
            else:
                driven.append(False)
        return original(controller,observed)

    def solve(controller,observed,w,pair,elapsed=0.):
        evidence=w.info.candidate_id==path_id and elapsed==0 and not solve_info
        if evidence:
            band,rows=corridor_rows(snapshot,w,observed,pair,variant,stage="at_execution")
            executions.extend(rows)
        result=shift(controller,observed,w,pair,elapsed)
        if evidence:
            opt=mpc(.2,len(band.times)*.2)
            status=opt.last_info
            solve_info.update(attempt_s=observed.tick*.1,raw_qp_status=status.status if status else "inconsistent_bounds",
                              qp_iterations=status.iter if status else None,
                              returned_command=result is not None)
            if status is None:
                failure=next((r for r in rows if r["width_m"] is not None and r["width_m"]<0),None)
                solve_info.update(failure="position_band_empty",first_negative_sample_s=failure["sample_s"] if failure else None,
                                  first_negative_lower_m=failure["lower_m"] if failure else None,
                                  first_negative_upper_m=failure["upper_m"] if failure else None)
            elif status.status_val not in (1,2):
                solve_info["failure"]="qp_stopped"
                # This offline check is outside the simulated cycle timing.
                sampled.append((observed.ego,band))
            elif result is None:
                solve_info["failure"]="physical_sweep"
        return result

    Controller.calculate,ctl.recovery_shift=execute,solve
    try:
        run=simulate(cfg,scene,seed,"w00",model(),arrival_table=table,resume_state=state,stop_at_tick=stage_end)
    finally:
        Controller.calculate,ctl.recovery_shift=original,shift
    if sampled:
        initial,band=sampled[0]
        code,_=offline_feasible(mpc(.2,len(band.times)*.2),initial,band.lower,band.upper)
        solve_info["offline_feasibility_status"]=code
        if code==2:
            solve_info["failure"]="dynamic_infeasible"
    ramp=sorted((v for v in run["vehicles"] if v["source"]=="R"),key=lambda r:(r["scheduled"],r["vehicle_id"]))
    idx=next(i for i,v in enumerate(ramp) if v["vehicle_id"]==ego)
    first=ramp[idx]
    nxt=ramp[idx+1] if idx+1<len(ramp) else {}
    relevant=[d for d in run["decisions"] if d["tick"]>=target and d["ego_id"]==ego and d.get("candidate")==path_id]
    started=first["merge_start"]
    commanded=any(d["reason"]=="round4_shift" and d["executed"] and started is not None and
                  abs(d["tick"]*.1-started)<=1e-8 for d in relevant)
    if not commanded and "failure" not in solve_info:
        failed=next((d for d in relevant if d["reason"] in ("round4_prefix_rejected","round4_window_lost","round4_shift_rejected")
                     or d.get("deadline_rejected")),{})
        solve_info["failure"]=("snapshot_diverged" if not all(driven) or not driven else
                               "controller_deadline" if failed.get("deadline_rejected") else
                               failed.get("reject_reason") or failed.get("guard_reason") or failed.get("reason") or "candidate_not_executed")
    harms=[h for h in run["hazards"] if h["time"]+1e-8>=target*.1 and ego in h["vehicle_ids"].split("|") and
           h["type"] in ("out_of_bounds","collision","gap_violation")]
    merged=commanded and first["merged"] is not None and not harms
    pending=bool(nxt and started is not None and nxt["scheduled"]<=started+1e-8 and
                 (nxt["admitted"] is None or nxt["admitted"]>started+1e-8))
    relay=bool(merged and pending and nxt["admitted"] is not None and nxt["admitted"]+1e-8>=first["merged"])
    if not merged:
        relay_status="focal_candidate_did_not_merge"
    elif not pending:
        relay_status="successor_not_yet_appointed_at_launch"
    elif not relay:
        relay_status="waiting_successor_not_admitted_by_end"
    else:
        relay_status="queued_successor_admitted"
    result=dict(snapshot_id=snapshot,scene=scene["name"],seed=seed,ego_id=ego,variant=variant,candidate=path_id,
                executable_path="real_pair" if ":moving:" in path_id else "historical_window",pair_kind="actual" if not any(
                    ident.startswith("@") for ident in (plan.info.front_id,plan.info.rear_id)) else "has_boundary",
                front=plan.info.front_id,rear=plan.info.rear_id,same_observation=bool(driven and all(driven)),
                planned_start_s=target*.1+plan.shift_step*.2,actual_start_s=started if commanded else None,
                actual_merge_s=first["merged"] if merged else None,focal_merged_s_any_path=first["merged"],
                focal_crossing_s=first["crossing"] if merged else None,safe_completed=bool(merged),
                safety_events=len(harms),next_id=nxt.get("vehicle_id"),next_appointment_s=nxt.get("scheduled"),
                next_actual_admission_s=nxt.get("admitted"),next_actual_crossing_s=nxt.get("crossing"),
                next_waiting_before_launch=pending,proved_relay=relay,relay_status=relay_status,end_observed_s=stage_end*.1,
                **solve_info)
    return result,executions,run


def search_job(job):
    out,row,cfg=job
    checkpoint,view=open_checkpoint(out,row)
    snap=row["snapshot_id"]
    scene=next(s for s in cfg["scenarios"] if s["name"]==row["scene"])
    local=moving_pairs(view,local=True)
    actual=moving_pairs(view)
    standard=recovery_pairs(view)
    variants=("historical_45ms","historical_uncapped","real_45ms","real_uncapped","real_expanded","real_local")
    pairs_rows,timeline,trials=[],[],[]
    chosen={}
    for variant in variants:
        tick=perf_counter()
        if variant.startswith("historical"):
            plans,counts,nearest=prior_search(view,cfg,variant.endswith("45ms"))
            observed=standard
        else:
            observed=local if variant=="real_local" else actual
            plans,counts,nearest=real_windows(view,.1,.2,cfg,observed,tick+.045 if variant=="real_45ms" else None,
                                               expanded=variant=="real_expanded")
        natural=[w for w in plans if w.info.required_response=="K"]
        pick=natural[0] if natural else nearest
        summary=dict(snapshot_id=snap,scene=scene["name"],seed=int(row["seed"]),ego_id=view.ego.id,variant=variant,
                     returned=len(plans),natural_returned=len(natural),wall_ms=(perf_counter()-tick)*1000,
                     budget_truncated=bool(counts.get("real_budget_exhausted") or counts.get("budget_exhausted") or counts.get("early_expired")),
                     phase=row["window_phase"],queued_n=int(row["queued_n"]),**counts)
        if pick:
            pair=observed[pick.info.front_id,pick.info.rear_id]
            band,times=corridor_rows(snap,pick,view,pair,variant,forecast_launch=pick.shift_step*.2)
            timeline.extend(times)
            bad=next((r for r in times if r["width_m"] is not None and r["width_m"]<0),{})
            summary.update(focus_candidate=pick.info.candidate_id,front=pair.key[0],rear=pair.key[1],
                           launch_s=pick.shift_step*.2,alignment_s=pick.info.s_align,alignment_v=pick.info.v_align,
                           alignment_speed_interval=getattr(pick,"alignment_interval",None),
                           minimum_width_m=value(np.min(band.width)),first_negative_s=bad.get("sample_s"),
                           end_margin_m=pick.info.margins[2],focal_eligible=bool(natural))
        pairs_rows.append(summary)
        if natural:
            # A matching prefix and pair is one task with several originating searches.
            for w in natural[:2] if variant=="real_45ms" else natural[:1]:
                key=(w.info.front_id,w.info.rear_id,w.shift_step,w.info.lateral_duration,
                     tuple(round(float(t),6) for t in w.jerk))
                if key not in chosen:
                    chosen[key]=(w,[])
                chosen[key][1].append(variant)
    for w,origins in chosen.values():
        result,experienced,_=trial(cfg,scene,int(row["seed"]),checkpoint,view,w,snap,"|".join(origins))
        result["checkpoint_scope"]=row["window_phase"]
        result["planned_queue_at_checkpoint"]=int(row["queued_n"])
        trials.append(result)
        timeline.extend(experienced)
    return pairs_rows,timeline,trials


def plot_window(out,rows,trials):
    import matplotlib.pyplot as plt

    high=[r for r in rows if r["stage"]=="predicted" and r["variant"]=="real_uncapped" and r["width_m"] is not None]
    candidates={r["snapshot_id"] for r in high if r["snapshot_id"].startswith("near_high")}
    if not candidates:
        return
    snap=min(candidates,key=lambda s:min(r["width_m"] for r in high if r["snapshot_id"]==s))
    negative=[r for r in high if r["snapshot_id"]==snap]
    picked=next((r for r in trials if r["proved_relay"]),None)
    fig,axes=plt.subplots(1,2,figsize=(10,4.1))
    for name,label in (("upper_m","Upper bound"),("lower_m","Lower bound"),("e_reference_s","Ego reference")):
        axes[0].plot([r["sample_s"] for r in negative],[r[name] for r in negative],marker=".",label=label)
    axes[0].set(title=snap,xlabel="Seconds after proposed lateral start",ylabel="Position (m)")
    axes[0].legend()
    if picked:
        keys=("actual_start_s","actual_merge_s","next_actual_admission_s","focal_crossing_s")
        labels=("Lateral start","Merge complete","Waiting successor enters","Focal crossing")
        for i,k in enumerate(keys):
            if picked[k] is not None:
                axes[1].scatter(picked[k],i)
        axes[1].set(yticks=range(4),yticklabels=labels,xlabel="Simulation time (s)",title=picked["snapshot_id"])
    else:
        axes[1].barh(("Safe candidate merges","Queued successors enter"),
                    (sum(r["safe_completed"] for r in trials),sum(r["proved_relay"] for r in trials)),color="#316a91")
        axes[1].set(xlabel="Observed cases",title="Checkpoint execution replay")
    save_figure(fig,out/"figures","window_and_relay")


def evaluate(out,workers):
    cfg=freeze(ROOT/"configs/round8_development.yaml")
    roster=csvrows(out/"continuous_snapshot_inventory.csv")
    write_json(out/"search_registration.json",dict(source=source_files(),inputs={p.name:fingerprint(p) for p in (
               out/"continuous_snapshot_inventory.csv",ROOT/"configs/round8_development.yaml",Path(__file__))},
               primary="current full-road observations, real adjacent pairs only",numerical_dt_s=.1,control_s=.2,
               search_comparison_ms=45,broadened_actions_separate=True,max_replays_per_state=7,continuation_s=90,
               seeds_used=sorted({int(r["seed"]) for r in roster})))
    p,t,x=[],[],[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs=[pool.submit(search_job,(out,r,cfg)) for r in roster]
        for i,job in enumerate(as_completed(jobs),1):
            a,b,c=job.result()
            p.extend(a); t.extend(b); x.extend(c)
            if i%20==0 or i==len(jobs):
                print(f"R8-1 compared {i}/{len(jobs)} states; {len(x)} execution replays",flush=True)
    for stem,data in (("window_pairs",p),("corridor_timeline",t),("window_execution_replay",x),("relay_trace",x)):
        write_csv(out/f"{stem}.csv",sorted(data,key=lambda r:(r["snapshot_id"],r.get("variant",""),r.get("candidate",""))))
    high=[r for r in x if r["scene"]=="near_high" and r["proved_relay"]]
    later=[r for r in high if r["checkpoint_scope"]!="warmup"]
    unique={(r["seed"],r["ego_id"]) for r in high}
    high_heads={(r["seed"],r["ego_id"]) for r in roster if r["scene"]=="near_high"}
    stats=dict(status="evidence_ready" if len(unique)>=2 and later else "insufficient_window_evidence",passed=False,
               states=len(roster),near_high_heads=len(high_heads),searches=len(p),replays=len(x),
               safe_completed=sum(r["safe_completed"] for r in x),near_relay_witnesses=len(high),near_relay_heads=len(unique),
               near_nonwarmup_relay=len(later),window_entry_evidence=bool(len(unique)>=2 and later and len(high_heads)>=10),
               short_ramp_safety_pending=True)
    write_json(out/"window_replay_summary.json",stats)
    plot_window(out,t,x)
