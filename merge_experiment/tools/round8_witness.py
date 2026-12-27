"""Hold the successful real-pair replay fixed while varying one mechanism at a time."""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

import numpy as np

from merge_exp.cli import freeze, write_json
from merge_exp.driver import LENGTH
from merge_exp.metrics import write_csv
from merge_exp.round4_graph import roll_states
from merge_exp.round8 import MovingWindow, moving_pairs, real_windows
from merge_exp.safety import sampled_stop
from round5_review import csvrows
from round8_audit import OUT, ROOT
from round8_capture import open_checkpoint
from round8_windows import corridor_rows, trial


def alternative(cfg,view,prior,pair,name,start,accel):
    e=view.ego
    first=np.asarray([[e.s,e.v,e.a]])
    if start:
        prefix,js=roll_states(first,np.array([accel]),start,.1,.2)
        p=prefix[0]
        j=js[0]
        align=p[-1:]
    else:
        p=np.empty((0,3)); j=np.empty(0); align=first
    road_limit=view.road.ramp_end-LENGTH/2
    exit=sampled_stop(*align[0],.1,.2,road_limit,mode="comfort",keep_commands=True)
    n=round((prior.info.lateral_duration+.2)/.2)
    points,lateral=roll_states(align,np.array([prior.info.target_accel]),n,.1,.2)
    trajectory=np.vstack((p,points[0]))
    meta=replace(prior.info,candidate_id=f"{prior.info.candidate_id}:{name}:{pair.key[0]}:{pair.key[1]}",
                 front_id=pair.key[0],rear_id=pair.key[1],t_lateral_window=(start*.2,start*.2),
                 expires_at=view.tick*.1+(start+1)*.2,s_align=float(align[0,0]),v_align=float(align[0,1]),
                 prefix=tuple(j),fallback=exit.jerks)
    return MovingWindow(meta,tuple(np.r_[j,lateral[0]]),*map(tuple,trajectory.T),start,exit.margin,exit.status,
                        float(accel),(float(align[0,1]),float(align[0,1])),prior.nominal_min_margin)


def run_one(job):
    cfg,row,record=job
    state,view=open_checkpoint(OUT,record)
    scene=next(s for s in cfg["scenarios"] if s["name"]==row["scene"])
    name=row["snapshot_id"]
    primary=row["variant"].split("|")
    expanded="real_expanded" in primary and not any(v in primary for v in ("real_uncapped","real_45ms"))
    options=real_windows(view,.1,.2,cfg,expanded=expanded)[0]
    original=next(w for w in options if w.info.candidate_id==row["candidate"])
    pairs=moving_pairs(view)
    key=original.info.front_id,original.info.rear_id
    pair=pairs[key]
    index=list(pairs).index(key)
    variants=[("original",original,pair,False),("local_only",original,pair,True)]
    candidates=[("leave_one_tick_later",original.shift_step+1,original.approach_target,pair),
                ("lower_approach_target",original.shift_step,max(-3.,original.approach_target-1.),pair),
                ("higher_approach_target",original.shift_step,min(2.5,original.approach_target+1.),pair)]
    if original.shift_step:
        candidates.append(("leave_one_tick_earlier",original.shift_step-1,original.approach_target,pair))
    for near in (index-1,index+1):
        if 0<=near<len(pairs):
            candidates.append(("adjacent_real_pair",original.shift_step,original.approach_target,list(pairs.values())[near]))
    variants.extend((label,alternative(cfg,view,original,g,label,start,accel),g,False) for label,start,accel,g in candidates)
    results,all_t=[],[]
    for label,plan,g,local in variants:
        band,times=corridor_rows(name,plan,view,g,label,forecast_launch=plan.shift_step*.2)
        all_t.extend(times)
        r=dict(snapshot_id=name,scene=row["scene"],seed=int(row["seed"]),ego_id=view.ego.id,variant=label,
               candidate=plan.info.candidate_id,front=g.key[0],rear=g.key[1],comfort_exit=plan.comfort_stop_status,
               launch_s=plan.shift_step*.2,align_v=plan.info.v_align,minimum_width_m=float(np.min(band.width)),
               initial_pair_locally_visible=g.key in moving_pairs(view,local=True))
        if plan.comfort_stop_status=="safe":
            measured,new_rows,_=trial(cfg,scene,int(row["seed"]),state,view,plan,name,label,bounded_pairs=local)
            r.update(measured)
            all_t.extend(new_rows)
        else:
            r.update(safe_completed=False,proved_relay=False,failure="no_certified_comfort_exit")
        results.append(r)
    return results,all_t


def main():
    cfg=freeze(ROOT/"configs/round8_development.yaml")
    inventory={r["snapshot_id"]:r for r in csvrows(OUT/"continuous_snapshot_inventory.csv")}
    evidence=csvrows(OUT/"window_execution_replay.csv")
    group=[r for r in evidence if r["scene"]=="near_high" and r["checkpoint_scope"]!="warmup" and
           r["executable_path"]=="real_pair" and r["proved_relay"]=="True"]
    distinct={r["seed"]:r for r in group}
    chosen=[r for _,r in sorted(distinct.items())][:3]
    jobs=[(cfg,r,inventory[r["snapshot_id"]]) for r in chosen]
    comparisons,timeline=[],[]
    with ProcessPoolExecutor(max_workers=3) as pool:
        for p,t in pool.map(run_one,jobs):
            comparisons.extend(p); timeline.extend(t)
    write_csv(OUT/"real_pair_single_factor.csv",comparisons)
    write_csv(OUT/"real_pair_single_factor_timeline.csv",timeline)
    no_next=[r for r in evidence if r["safe_completed"]=="True" and r["proved_relay"]!="True"]
    write_csv(OUT/"safe_merge_without_queued_relay.csv",no_next)
    write_json(OUT/"gate_witness_isolation.json",dict(status="complete",successful_head_states=len(chosen),
               contrast_replays=len(comparisons),actual_queue_releases=sum(bool(r.get("proved_relay")) for r in comparisons),
               safe_merge_without_queued_relay=len(no_next)))


if __name__=="__main__":
    main()
