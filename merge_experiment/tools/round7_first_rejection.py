"""Locate the first executable-interface rejection under continued mainline demand."""

from concurrent.futures import ProcessPoolExecutor

import numpy as np

from merge_exp import round4_control as ctl
from merge_exp.cli import load_model, read_json, write_json
from merge_exp.corridor import adverse_corridor
from merge_exp.metrics import write_csv
from merge_exp.planner import mpc
from merge_exp.sim import arrivals, simulate
from round5_review import csvrows
from round7_audit import HIST, RUNS
from round7_demand import schedule_for


def inspect(seed):
    cfg=read_json(RUNS/"round6-registration/manifest.json")["configuration"]
    cfg["followup"]=150
    scene=next(s for s in cfg["scenarios"] if s["name"]=="near_high")
    model=load_model(HIST)
    master=arrivals(scene,seed,870)
    first=next(r for r in csvrows(RUNS/"round7-demand/continuing_first_approval_details.csv")
               if int(r["seed"])==seed and r["demand"]=="s11")
    ordinary=simulate(cfg,scene,seed,"b11",model,arrival_table=schedule_for(master,(False,False)),checkpoint_at=7200)
    cp=ordinary.pop("checkpoint")
    old=ctl.recovery_shift
    captured=[]

    def solve(controller,view,plan,pair,elapsed=0.):
        result=old(controller,view,plan,pair,elapsed)
        if captured or view.tick<7200 or elapsed or not plan.info.candidate_id.endswith(":direct_backup"):
            return result
        band=adverse_corridor(view,plan,pair,.1,.2)[0]
        raw=mpc(.2,len(band.times)*.2).last_info
        width=band.width
        blocked=np.flatnonzero(width<0)
        i=blocked[0] if len(blocked) else None
        capture=dict(seed=seed,head=view.ego.id,t_s=view.tick*.1,front=pair.key[0],rear=pair.key[1],
                     ego_s=view.ego.s,ego_v=view.ego.v,lower_first_conflict_m=float(band.lower[i]) if i is not None else None,
                     upper_first_conflict_m=float(band.upper[i]) if i is not None else None,
                     from_launch_to_conflict_s=float(band.times[i]) if i is not None else None,
                     min_width_m=float(width.min()),qp_status=raw.status if raw else "inconsistent_bounds",
                     returned_command=result is not None,
                     first_attempt_state_matched=view.ego.id==first["head"] and abs(view.tick*.1-float(first["time_s"]))<1e-8
                         and abs(view.ego.s-float(first["ego_position_m"]))<1e-8 and pair.key==(first["front_id"],first["rear_id"]))
        captured.append(capture)
        return result

    ctl.recovery_shift=solve
    try:
        simulate(cfg,scene,seed,"b11",model,arrival_table=master,resume_state=cp)
    finally:
        ctl.recovery_shift=old
    return captured


if __name__=="__main__":
    out=RUNS/"round7-demand"
    with ProcessPoolExecutor(max_workers=2) as pool:
        rows=[r for rs in pool.map(inspect,(87101,87106)) for r in rs]
    write_csv(out/"first_rejection_qp.csv",rows)
    write_json(out/"first_rejection_qp.json",dict(status="complete",tested=len(rows),same_first_state=sum(r["first_attempt_state_matched"] for r in rows)))
