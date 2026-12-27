"""The batched search must match the scalar execution envelope and exact replay."""

import numpy as np

from merge_exp.cli import ROOT, freeze, task_id, task_matrix
from merge_exp.corridor import advance, adverse_corridor, adverse_path
from merge_exp.driver import Driver, ObservableState, RAMP_D, Road, Vehicle
from merge_exp.planner import integrate, time_axis
from merge_exp.round8 import ARMS, moving_pairs, opposing_predictions, real_windows, settings_for_arm
from merge_exp.sim import Arrival, arrivals, simulate


def test_actual_pair_envelope_matches_scalar_predicted_execution():
    e=Vehicle("E","R",326,18,0,RAMP_D)
    view=ObservableState(0,Road(),e,(Vehicle("F","M",490,22,-.5),Vehicle("B","M",250,19,.2),Vehicle("C","M",112,25)))
    pairs=list(moving_pairs(view).values())
    launch=np.array([0.,.6,2.4,8.4])
    times=time_axis(.1,3.2)
    for front in (True,False):
        s,v=opposing_predictions(pairs,launch,times,front)
        for i,t in enumerate(launch):
            for j,pair in enumerate(pairs):
                car=pair.front if front else pair.rear
                actual=adverse_path(advance(car,t),times,front)
                assert np.allclose(np.vstack((s[i,0,j],v[i,0,j])),actual,atol=1e-10,rtol=0)
    assert len(moving_pairs(view,local=True))<len(pairs)
    cfg=freeze(ROOT/"configs/round8_development.yaml")
    options,counts,_=real_windows(view,.1,.2,cfg)
    assert options and counts["real_reachable_clear"]>=len(options)
    choice=options[0]
    pair=moving_pairs(view)[choice.info.front_id,choice.info.rear_id]
    band=adverse_corridor(view,choice,pair,.1,.2,forecast_launch=choice.shift_step*.2)[0]
    assert np.all(band.width>=0)
    state=e.s,e.v,e.a
    for jerk in choice.info.prefix:
        state=integrate(*integrate(*state,jerk,.1),jerk,.1)
    np.testing.assert_allclose(state[:2],(choice.info.s_align,choice.info.v_align),atol=1e-10,rtol=0)


def test_multiple_presimulation_checkpoints_resume_same_prefix():
    cfg=freeze(ROOT/"configs/round8_development.yaml")
    cfg.update(warmup=0,count_time=6,followup=4,enforce_deadline=False,graph_budget_ms=0)
    scene=dict(name="checkpoint_r8_test",main_rate=1450,ramp_rate=900,svo="high")
    precise=Arrival("M-interval","M",3.95,22.5,Driver(),15.)
    master=tuple(sorted((*arrivals(scene,91101,10.),precise),key=lambda a:(a.time,a.id)))
    runs=simulate(cfg,scene,91101,"p3",None,arrival_table=master,
                  checkpoint_selector=lambda tick,e,q,c: str(tick) if tick in (40,60) else None)
    assert [k for k,_ in runs["checkpoints"]]==["40","60"]
    assert precise not in runs["checkpoints"][0][1]["prefix"]
    for _,cp in runs["checkpoints"]:
        resume=simulate(cfg,scene,91101,"p3",None,arrival_table=master,resume_state=cp)
        for k in ("arrivals","vehicles","crossings","hazards"):
            assert resume[k]==runs[k]


def test_all_four_arms_share_guard_and_candidate_flags():
    cfg=freeze(ROOT/"configs/round8_recovery.yaml")
    assert len({task_id("e3",t) for t in task_matrix("e3",cfg)})==80
    profiles={key:settings_for_arm(cfg,key) for key in ARMS}
    assert {k for k,s in profiles.items() if s["round8_moving"]}=={"w10","w11"}
    assert {k for k,s in profiles.items() if s["round8_reanchor"]}=={"w11"}
    assert all(s["round6_direct_backup"] and s["round6_screen_corridor"] and not s["round7_protection"] for s in profiles.values())
