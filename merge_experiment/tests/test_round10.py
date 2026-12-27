"""Boundary, hidden-input and restricted-path regressions."""
from pathlib import Path
import sys
from dataclasses import replace
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from round10_common import cohort,config,ROOT,pack,unpack,fingerprint
from round10_control import Head,certify,ordered,moving_pairs
from round10_traffic import simulate,room_to_enter
from merge_exp.belief import Beliefs, posterior,yield_probability
from merge_exp.driver import Road,Vehicle,ObservableState,RAMP_D
from merge_exp.game import Gap
from merge_exp.sim import initial_event,arrivals
from merge_exp.planner import lane_position


def test_round10_boundary():
    assert list(map(cohort,[119.9,120,719.9,720]))==["pre_window","window","window","continued"]


def test_round10_nonoverlap():
    b=Beliefs(1.)
    p=yield_probability(.1,.2,b.angles,7,(True,False))
    assert np.allclose(posterior(b.prior,p,[-1.,-50.]),b.prior)
    assert b.update("B",0,10,p,[-1.,-50.])
    assert not b.update("B",9,19,p,[1.,1.])
    assert np.isclose(b.get("B").sum(),1)
    assert np.allclose(b.get("C"),b.prior)


def test_round10_order():
    main,e=initial_event("natural_gap",100001,Road())
    view=ObservableState(0,Road(),e,tuple(main))
    pairs=moving_pairs(view)
    assert ordered(view,pairs["A","B"])
    assert not ordered(view,Gap(main[1],main[0],None))
    assert certify(view,Gap(main[1],None,None),0.)[1]=="order"
    assert not ordered(view,Gap(main[0],replace(main[1],source="boundary"),None))
    assert not ordered(view,Gap(main[0],main[2],None))
    assert certify(view,pairs["A","B"],0.,cached=[])[1]=="expired"
    assert lane_position(3.,3.)==0


def test_round10_admission_and_truth():
    cfg=config(ROOT/"configs/round10.yaml")
    scenario=cfg["scenarios"][0]
    bookings=arrivals(scenario,100001,90)
    booking=next(a for a in bookings if a.source=="R")
    tail=Vehicle("Q","R",302.,0.,0.,RAMP_D)
    assert room_to_enter([tail],"AF",booking,Road()) is None
    assert room_to_enter([tail],"AP",booking,Road()) is None
    empty=dict(scenario,ramp_rate=0)
    assert simulate(cfg,empty,100001,"AF",end=10)["counts"]["maximum_occupancy"]==0
    one=dict(scenario,ramp_rate=0)
    assert room_to_enter([],"AF",booking,Road())==room_to_enter([],"AP",replace(booking,angle=45),Road())


def test_round10_prefix_and_checkpoint(tmp_path):
    view=ObservableState(0,Road(),Vehicle("E","R",340,19,d=RAMP_D),())
    head=Head()
    head.reset("E")
    head.command=1.
    head.reset("N")
    assert head.command==0 and head.shift is None
    p=tmp_path/"case.gz"
    raw=dict(ego=view.ego.id,tick=view.tick)
    pack(p,raw)
    sha=fingerprint(p)
    assert unpack(p)==raw
    pack(p,dict(raw,tick=1))
    assert fingerprint(p)!=sha


def test_round10_conditional_y():
    from merge_exp.response import Context,earliest_merge,nominal
    road=Road()
    main,ego=initial_event("branch_sensitive",100001,road)
    rear=replace(main[1],s=main[1].s+2.)
    ctx=Context(ego,rear,main[0],main[2],1.5,road)
    ref=nominal(ctx,.1)
    assert all(ref.feasible)
    keep,yielding=[earliest_merge(ctx,ref.s[i],ref.v[i],.1) for i in (0,1)]
    assert keep==2.5 and yielding==.75
    assert ref.gain==keep-yielding


def test_round10_interrupted_report(tmp_path,monkeypatch):
    import pytest
    import round10_review as review
    monkeypatch.setattr(review,"REVIEW",tmp_path)
    monkeypatch.setattr(review,"summaries",lambda: {})
    with pytest.raises(RuntimeError,match="Missing verified inputs"):
        review.report({},True)
    text=(tmp_path/"incomplete.md").read_text(encoding="utf8")
    assert "verify" in text and "--resume" in text
    assert not (tmp_path/"report.md").exists()
