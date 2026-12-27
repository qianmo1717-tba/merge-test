"""Verify expiry, whole-cycle fallback and causal queue handoff on the new arms."""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from merge_exp.cli import freeze, write_json
from merge_exp.driver import ObservableState, RAMP_D, Road, Vehicle
from merge_exp.game import Gap, Option
from merge_exp.metrics import write_csv
from merge_exp.round4_control import Active
from merge_exp.round5_recovery import recovery_pairs
from merge_exp.round7 import early_windows, settings_for_arm
from merge_exp.sim import Controller
from round6_validation import handoff_case
from round7_audit import ROOT, RUNS


def discontinuities(cfg):
    now=ObservableState(0, Road(), Vehicle("first","R",325,17,d=RAMP_D),
                       (Vehicle("a","M",495,21),Vehicle("b","M",275,16)))
    settings=settings_for_arm(cfg,"c10")
    controller=Controller(settings,None,"deterministic",1,"round7-guard")
    controller.reset_for(now.ego)
    runtime=controller.round4_runtime
    plans,_=early_windows(now,.1,.2,settings,recovery_pairs(now))
    old=replace(now,tick=400)
    runtime.active=Active(plans[0],0)
    assert runtime.command(controller,old,recovery_pairs(old)) is None
    expired=(runtime.active is None and controller.merge is None and controller.events[-1]["reason"]=="round4_window_lost")

    def deliberate_deadline(view):
        controller.reset_for(view.ego)
        controller.merge=Option(Gap(None,None,None),"merge",0.,3.)
        controller.merge_started=view.tick
        return 2.5

    controller.settings=dict(settings,deadline_ms=-1.)
    controller.calculate=deliberate_deadline
    applied=controller.timed_step(now)
    fallback=(controller.merge is None and applied!=2.5 and controller.counts["timeouts"]==1 and
              any(d["reason"]=="round4_deadline" for d in controller.events))
    controller.merge=Option(Gap(None,None,None),"merge",0.,3.)
    controller.merge_started=0
    next_view=replace(now,tick=3,ego=replace(now.ego,id="second"))
    controller.timed_step(next_view)
    handoff=controller.vehicle_id=="second" and controller.merge is None and controller.events[-1]["certified"]
    return dict(expired_plan_removed=expired,deadline_rollback=fallback,off_grid_handoff=handoff)


if __name__=="__main__":
    out=RUNS/"round7-development"
    cfg=freeze(ROOT/"configs/round7_development.yaml")
    checks=discontinuities(cfg)
    scene=next(r for r in cfg["scenarios"] if r["name"]=="low_high")
    short=dict(cfg,warmup=0,count_time=125,followup=0)
    jobs=[(short,scene,seed,arm) for seed in (85006,85009) for arm in ("c10","c11")]
    with ProcessPoolExecutor(max_workers=2) as pool:
        evidence=list(pool.map(handoff_case,jobs))
    passed=all(checks.values()) and all(r["passed"] for r in evidence)
    write_csv(out/"handoff_regression.csv",evidence)
    write_json(out/"gate_guard_regression.json",dict(status="pass" if passed else "failed",passed=passed,
               isolated_checks=checks,historical_handoff_replays=len(evidence)))
    raise SystemExit(0 if passed else 1)
