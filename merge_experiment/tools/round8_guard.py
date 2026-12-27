"""Keep deadline, expired-window and A1 handoff regression evidence."""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from merge_exp.cli import freeze, write_json
from merge_exp.driver import ObservableState, RAMP_D, Road, Vehicle
from merge_exp.metrics import write_csv
from merge_exp.round4_control import Active
from merge_exp.round8 import moving_pairs, real_windows, settings_for_arm
from merge_exp.sim import Controller
from round6_validation import handoff_case
from round7_guard_regression import discontinuities
from round8_audit import OUT, ROOT


def run():
    cfg=freeze(ROOT/"configs/round8_development.yaml")
    e=Vehicle("E","R",325,18,d=RAMP_D)
    view=ObservableState(0,Road(),e,(Vehicle("F","M",492,23),Vehicle("B","M",248,19)))
    profile=settings_for_arm(cfg,"w11")
    controller=Controller(profile,None,"deterministic",1,"round8-guard")
    controller.reset_for(e)
    runtime=controller.round4_runtime
    routes,_,_=real_windows(view,.1,.2,profile)
    runtime.active=Active(routes[0],0)
    expired=replace(view,tick=400)
    changed=runtime.command(controller,expired,moving_pairs(expired))
    flags=discontinuities(freeze(ROOT/"configs/round7_development.yaml"))
    flags["expired_real_pair_removed"]=changed is None and runtime.active is None and controller.events[-1]["reason"]=="round4_window_lost"
    scene=next(x for x in cfg["scenarios"] if x["name"]=="low_high")
    settings=dict(cfg,warmup=0,count_time=125,followup=0)
    jobs=[(settings,scene,n,arm) for n in (85006,85009) for arm in ("w10","w11")]
    with ProcessPoolExecutor(max_workers=2) as pool:
        checks=list(pool.map(handoff_case,jobs))
    passed=all(flags.values()) and all(r["passed"] for r in checks)
    write_csv(OUT/"handoff_regression.csv",checks)
    write_json(OUT/"gate_guard_regression.json",dict(status="pass" if passed else "failed",passed=passed,
               mechanisms=flags,handoff_replays=len(checks)))
    return 0 if passed else 1


if __name__=="__main__":
    raise SystemExit(run())
