"""Regression checks for the fifth-round factorial and lateral guard."""

from merge_exp.cli import ROOT, freeze, load_model, task_id, task_matrix
from merge_exp.driver import RAMP_D, ObservableState, Road, Vehicle
from merge_exp.round5_recovery import FRONT, REAR, recovery_pairs, recovery_wait, settings_for_arm
from merge_exp.round4_graph import windows
from merge_exp.sim import simulate


def test_recovery_factors_and_distinct_seed_matrix():
    cfg=freeze(ROOT/"configs/round5_recovery.yaml")
    for stage,expected in (("e2",60),("e3",80)):
        tasks=[task_id(stage,x) for x in task_matrix(stage,cfg)]
        assert len(tasks)==len(set(tasks))==expected
    assert {seed for _,seed,_,_ in task_matrix("e3",cfg)}==set(range(85101,85111))
    arms={arm:settings_for_arm(cfg,arm) for arm in ("d00","d10","d01","d11")}
    assert {name for name,sub in arms.items() if sub["improved_candidates"]}=={"d10","d11"}
    assert {name for name,sub in arms.items() if sub["restart_control"]}=={"d01","d11"}
    assert all(sub["parking_model"]=="sampled_graph" and not sub["round5_direct_backup"] for sub in arms.values())


def test_visibility_bound_candidate_and_recovery_space():
    cfg=freeze(ROOT/"configs/round5_recovery_dev.yaml")
    e=Vehicle("E","R",374,18.0,0.0,RAMP_D)
    p=Vehicle("P","M",290,20.0)
    view=ObservableState(0,Road(),e,(p,))
    assert set(recovery_pairs(view))=={(FRONT,"P"),("P",REAR)}
    old=windows(view,.1,.2,settings_for_arm(cfg,"d00"))[0]
    new=windows(view,.1,.2,settings_for_arm(cfg,"d10"))[0]
    assert not old and new
    assert all(w.info.required_response=="K" for w in new)
    _,remaining,need=recovery_wait(view)
    assert remaining>need
    trouble=ObservableState(0,Road(),Vehicle("E","R",510,0,0,RAMP_D),(p,))
    target,available,minimum=recovery_wait(trouble)
    assert available<minimum and target==0


def test_old_short_ramp_collision_rejected_by_shared_lateral_envelope():
    cfg=freeze(ROOT/"configs/round5_recovery_dev.yaml")
    cfg.update(enforce_deadline=False,graph_budget_ms=0)
    model=load_model(ROOT/"runs"/cfg["baseline_run"])
    result=simulate(cfg,dict(name="short_ramp",main_rate=0,ramp_rate=0),21315,"d11",model,"short_ramp")
    data=result["metrics"]
    assert data["initially_feasible"]==1
    assert all(not data[k] for k in ("ramp_collision","ramp_out_of_bounds","ramp_gap_violation","unchecked_first_steps"))
    assert any(d["reason"]=="round4_shift_rejected" for d in result["decisions"])


def test_admission_between_control_ticks_clears_previous_lateral_phase():
    from merge_exp.game import Gap, Option
    from merge_exp.sim import Controller

    cfg=settings_for_arm(freeze(ROOT/"configs/round5_recovery_dev.yaml"),"d11")
    e=Vehicle("R2","R",300,19,0,RAMP_D)
    controller=Controller(cfg,None,"d11",85001,"handoff")
    controller.reset_for(Vehicle("R1","R",450,18,0,RAMP_D))
    controller.merge=Option(Gap(None,None,None),"merge",0.0,3.0)
    controller.merge_started=10
    controller.jerk=1.8
    view=ObservableState(41,Road(),e,())
    assert controller.timed_step(view)==0
    assert controller.vehicle_id=="R2"
    assert controller.merge is None and controller.merge_started is None
    assert controller.events[-1]["reason"]=="round5_admission_handoff"
    assert controller.events[-1]["certified"]
