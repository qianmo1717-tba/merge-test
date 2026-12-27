"""Evaluate a narrowly scoped direct-launch screen without changing any formal arm."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import yaml

from merge_exp import round4_control as ctl
from merge_exp.cli import fingerprint, freeze, load_model, read_json, write_json
from merge_exp.driver import Driver, ObservableState, RAMP_D, Road, Vehicle
from merge_exp.game import Gap
from merge_exp.metrics import write_csv
from merge_exp.round4_graph import Window
from merge_exp.round5_recovery import REAR
from merge_exp.round5_stop import SAFETY, frozen_labels
from merge_exp.round8 import settings_for_arm
from merge_exp.sim import Controller, simulate
from merge_exp.spacetime import Candidate
from round5_review import csvrows
from round6_validation import handoff_case
from round7_guard_regression import discontinuities
from round8_audit import ROOT, RUNS
from round6_audit import POSITIVE, SWEEP_FAILURE
from round6_replay import replay_candidate
from round9_audit import BASE, OUT


def misordered_direct(window, view, pair, elapsed):
    return (elapsed == 0. and window.info.candidate_id.endswith(":direct_backup")
            and pair.front is not None and pair.front.source != "boundary"
            and pair.front.s < view.ego.s and pair.rear is not None and pair.rear.id == REAR)


@contextmanager
def screen(active):
    orig = ctl.recovery_shift

    def checked(controller, view, w, pair, elapsed=0.):
        if misordered_direct(w,view,pair,elapsed):
            controller.counts["round9_diagnostic_screen_reject"] += 1
            return None
        return orig(controller,view,w,pair,elapsed)
    if active:
        ctl.recovery_shift=checked
    try:
        yield
    finally:
        ctl.recovery_shift=orig


def short(job):
    cfg, seed, label, mode = job
    scene=dict(name="short_ramp",main_rate=0,ramp_rate=0)
    with screen(mode == "screen"):
        raw=simulate(cfg,scene,seed,"w10",load_model(BASE),"short_ramp")
    m=raw["metrics"]
    return dict(seed=seed,stratum=label,mode=mode,arm="w10",ramp_cross=m["ramp_count"],
                guard_no_safe_action=m.get("guard_no_safe_action",0),minimum_risk=m["guard_minimum_risk"],
                timeouts=m["timeouts"], **{k:m[k] for k in SAFETY})


def shell_probe(out,cfg):
    event=read_json(out/"historical_safety_event.json")
    shift=next(r for r in event["decisions"] if r["reason"]=="round4_shift")
    seed=91107
    road=Road(**cfg.get("road",{}))
    ego=Vehicle("R0009","R",shift["ego_s"],shift["ego_speed"],shift["ego_accel"],RAMP_D)
    cfg_variant=settings_for_arm(cfg,"w11")
    schedule_done=[]
    for v in (22.,24.,26.,28.,30.):
        for a in (-2.5,0.,.5):
            front=Vehicle("M0061","M",shift["front_s"],v,a)
            rear=Vehicle(REAR,"boundary",0,31.)
            view=ObservableState(shift["tick"],road,ego,(front,))
            pair=Gap(front,rear,None)
            info=Candidate("2844:direct_backup",*pair.key,(0.,0.),(0.,0.),ego.s,ego.v,shift["lateral_duration_s"],
                           (),(),-1.5,"K",(None,None,None),shift["tick"]*.1)
            w=Window(info,(),(ego.s,),(ego.v,),(ego.a,),0)
            ctrl=Controller(cfg_variant,None,"deterministic",seed,"round9-safety-probe")
            ref=ctl.recovery_shift(ctrl,view,w,pair)
            with screen(True):
                gated=ctl.recovery_shift(ctrl,view,w,pair)
            schedule_done.append(dict(front_speed=v,front_accel=a,source="partial_logged_launch_plus_sensitivity_grid",
                 historical_match_claim=False, result_before=ref is not None,result_after=gated is not None,
                 observed_front_behind=front.s<ego.s, ego_s=ego.s,front_s=front.s, ego_v=ego.v,
                 initial_command=ref[0] if ref is not None else None,
                 historical_command=shift["jerk_executed"]))
    return schedule_done


def reg(out, workers):
    cfg=yaml.safe_load((BASE/"frozen_config.yaml").read_text(encoding="utf8"))
    base_dir=RUNS/"round8-window-audit"
    labels=frozen_labels(ROOT)
    jobs=[(cfg,n,label,mode) for n,label in sorted(labels.items()) for mode in ("reference","screen")]
    short_rows=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i, f in enumerate(as_completed([pool.submit(short,j) for j in jobs]),1):
            short_rows.append(f.result())
            if i%20==0:
                print(f"R9-0 guard regression {i}/{len(jobs)} short ramp tasks",flush=True)
    val=discontinuities(freeze(ROOT/"configs/round7_development.yaml"))
    scene=next(s for s in cfg["scenarios"] if s["name"]=="low_high")
    settings=dict(cfg,warmup=0,count_time=125,followup=0)
    with screen(True):
        transfer=[handoff_case((settings,scene,s,"w10")) for s in (85006,85009)]
    probe=shell_probe(out,cfg)
    for stem, data in (("short_ramp_regression",sorted(short_rows,key=lambda r:(r["seed"],r["mode"]))),
                       ("handoff_regression",transfer),("safety_partial_state_probe",probe)):
        write_csv(out/f"{stem}.csv",data)
    initial=[r for r in short_rows if r["stratum"]=="initially_feasible"]
    by_mode={mode:dict(n=sum(r["mode"]==mode for r in initial),
                      **{k:sum(r[k] for r in initial if r["mode"]==mode) for k in SAFETY})
             for mode in ("reference","screen")}
    prior = read_json(out/"gate_safety.json")
    historic=read_json(base_dir/"gate_guard_regression.json")
    historic_files={p.name:fingerprint(p) for p in (base_dir/"gate_guard_regression.json",base_dir/"window_execution_replay.csv")}
    regression=dict(short_ramp_counts=by_mode, other_strata_tasks=len(short_rows)-len(initial),
                    handoff=val,handoff_replays=sum(r["passed"] for r in transfer),
                    historical_regression_artifacts=historic_files,historical_guard_pass=historic["passed"],
                    partial_state_probe=dict(states=len(probe),reference_accepts=sum(r["result_before"] for r in probe),
                                             screen_accepts=sum(r["result_after"] for r in probe)),
                    regression_passed=False,common_repair_frozen=False,status="blocked_unverified_historical_repair",
                    passed=False,missing=["exact historical prelaunch full state and same-path replay",
                                          "validated common repair during continuing lateral transition"],
                    gate_source_sha256=fingerprint(Path(__file__)))
    write_json(out/"gate_safety.json",dict(prior,**regression))
    print(regression,flush=True)


def examples(out):
    source = RUNS / "round5-candidate-mpc"
    cfg = freeze(ROOT/"configs/round5_recovery_dev.yaml")
    shots = {r["snapshot_id"]:r for r in read_json(source/"snapshots.json")}
    rows = csvrows(source/"candidate_replay.csv")
    natural = next(r for r in rows if r["snapshot_id"]==POSITIVE and r["verified"]=="True")
    sweep = next(r for r in rows if r["snapshot_id"]==SWEEP_FAILURE and r["qp_status"]=="solved")
    evidence=[]
    for label,r in (("natural_k_positive",natural),("solved_sweep_rejection",sweep)):
        with screen(True):
            _, result, _ = replay_candidate((cfg,shots[r["snapshot_id"]],r))
        if label=="natural_k_positive":
            passed=bool(result.get("sweep_passed") and result.get("micro_verified"))
        else:
            passed=bool(result.get("qp_solution") and result.get("sweep_passed") is False
                        and result.get("sweep_first_failure_rear_m",0.)<0.)
        evidence.append(dict(kind=label,passed=passed,**result))
    write_csv(out/"guarded_exemplar_regression.csv",evidence)
    gate=read_json(out/"gate_safety.json")
    gate["exemplar_replays"]={r["kind"]:r["passed"] for r in evidence}
    write_json(out/"gate_safety.json",gate)
    print(gate["exemplar_replays"],flush=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    parser.add_argument("--workers",type=int,default=2)
    parser.add_argument("--examples-only",action="store_true")
    args=parser.parse_args()
    if not args.examples_only:
        reg(args.out.resolve(),args.workers)
    examples(args.out.resolve())

