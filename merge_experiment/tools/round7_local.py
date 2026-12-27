"""Isolate the use of outer occupancy evidence at the stop-demand checkpoint."""

from concurrent.futures import ProcessPoolExecutor
from copy import copy

from merge_exp.cli import load_model, read_json, write_json
from merge_exp.metrics import write_csv
from merge_exp.sim import arrivals, simulate
from round7_audit import HIST, RUNS
from round7_demand import observed_outcomes, observe_trace, schedule_for


def replay(seed):
    cfg=read_json(RUNS/"round6-registration/manifest.json")["configuration"]
    cfg["followup"]=75
    scene=next(s for s in cfg["scenarios"] if s["name"]=="near_high")
    model=load_model(HIST)
    master=arrivals(scene,seed,795)
    table=schedule_for(master,(False,False))
    observe,trace,band=observe_trace(.1,.2)
    base=simulate(cfg,scene,seed,"b11",model,arrival_table=table,checkpoint_at=7200,observe_step=observe)
    cp=base.pop("checkpoint")
    altered=dict(cp,controller=copy(cp["controller"]))
    altered["controller"].settings=dict(cp["controller"].settings,round7_local_coverage=True)
    local_observe,local_trace,local_band=observe_trace(.1,.2)
    branch=simulate(cfg,scene,seed,"b11",model,arrival_table=table,resume_state=altered,observe_step=local_observe)
    rows=[]
    for scope,run,kinematics,envelope in (("full_occupancy",base,trace,band),("local_boundary",branch,local_trace,local_band)):
        result=observed_outcomes(run,cp,kinematics,envelope,"b11",scene["name"],seed,"s00")
        rows.append(dict(**result,scope=scope,right_censor_limit_s=795))
    return rows


if __name__=="__main__":
    out=RUNS/"round7-demand"
    with ProcessPoolExecutor(max_workers=2) as pool:
        rows=[r for group in pool.map(replay,(87101,87106)) for r in group]
    write_csv(out/"local_boundary_sensitivity.csv",rows)
    write_json(out/"gate_local_boundary.json",dict(status="complete",cases=len(rows),early_observation_only=True,
               note="Limits only open-boundary certification; simulator still checks actual surrounding vehicles."))
