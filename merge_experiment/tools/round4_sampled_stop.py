"""Paired short-ramp diagnostic for stopping reserve at the sampled control rate."""

import argparse
from pathlib import Path

from merge_exp.cli import fingerprint, freeze, load_model, source_files, write_json
from merge_exp.driver import LENGTH
from merge_exp.planner import bounded_jerk, integrate
from merge_exp.safety import Check, EMERGENCY_A, EMERGENCY_J
from merge_exp.metrics import write_csv
from merge_exp import sim, round4_control


def stop_sampled(s, v, a, dt, control):
    for _ in range(80):
        if v <= 1e-8 and a <= 0:
            return s
        jerk = max(-EMERGENCY_J,min(2.5,(EMERGENCY_A-a)/control))
        for _ in range(round(control/dt)):
            s,v,a=integrate(s,v,a,jerk,dt)
    return float("inf")


def trial(settings, scene, seed, model, sampled):
    original_sim=sim.check_first_step
    original_runtime=round4_control.check_first_step

    def check(view, jerk, dt, control, merge=None, elapsed=0, emergency=False,
              hold_accel=None, wait=0, require_stop=True):
        ordinary=original_sim(view,jerk,dt,control,merge,elapsed,emergency,
                              hold_accel,wait,require_stop=False)
        if not ordinary.safe or merge is not None or not require_stop:
            return ordinary
        ego=view.ego
        s,v,a=ego.s,ego.v,ego.a
        for _ in range(round(control/dt)):
            s,v,a=integrate(s,v,a,jerk,dt)
        for _ in range(round(max(0,wait)/dt)):
            s,v,a=integrate(s,v,a,bounded_jerk(a,hold_accel,dt),dt)
        clearance=view.road.ramp_end-LENGTH/2-stop_sampled(s,v,a,dt,control)
        if clearance < -1e-7:
            return Check(False,"lost_sampled_stopping_reserve",round(control/dt),
                         ordinary.front,ordinary.rear,min(ordinary.tail,clearance))
        return Check(True,front=ordinary.front,rear=ordinary.rear,
                     tail=min(ordinary.tail,clearance))

    if sampled:
        sim.check_first_step=round4_control.check_first_step=check
    try:
        return sim.simulate(settings,scene,seed,"m2_g_o",model,"short_ramp")
    finally:
        sim.check_first_step,round4_control.check_first_step=original_sim,original_runtime


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    s=freeze(args.config)
    source=args.config.resolve().parents[1]/"runs"/s["baseline_run"]
    model=load_model(source)
    s["enforce_deadline"]=False
    s["graph_budget_ms"]=0
    scene=dict(name="short_ramp",main_rate=0,ramp_rate=0)
    outcomes=[]
    for seed in range(21301,21331):
        for sampled in (False,True):
            out=trial(s,scene,seed,model,sampled)
            m=out["metrics"]
            outcomes.append(dict(seed=seed,sampled=sampled,
                 **{key:m[key] for key in ("initially_feasible","initially_infeasible","unresolved","ramp_merged",
                                          "ramp_collision","ramp_out_of_bounds","ramp_gap_violation","guard_minimum_risk")}))
    args.out.mkdir(parents=True,exist_ok=False)
    file=args.out/"sampled_stop_comparison.csv"
    write_csv(file,outcomes)
    write_json(args.out/"manifest.json",dict(status="complete",pairs=30,
         source=source_files(),own_code_sha256=fingerprint(Path(__file__)),config_sha256=fingerprint(args.config),
         outputs={file.name:fingerprint(file)},scope="nonformal short-ramp, stop guard only, deadline and graph wall cap disabled"))
    for sampled in (False,True):
        few=[r for r in outcomes if r["sampled"]==sampled and r["initially_feasible"]]
        print(f"Sampled={sampled}: {len(few)} initially feasible, "
              f"{sum(r['ramp_out_of_bounds']>0 for r in few)} with boundary events.",flush=True)


if __name__=="__main__":
    main()
