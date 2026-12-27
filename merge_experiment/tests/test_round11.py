"""Protocol regressions for clocks, information boundaries and the gated runner."""
from pathlib import Path
from dataclasses import replace
import sys
import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import round11
from round11_common import ROOT,config,inside
from round11_control import Controller,periodic,nominate,moving_pairs
from round11_policy import select,evidence,models
from round11_traffic import simulate
from round11_verify import joint_bounds
from merge_exp.driver import ObservableState,Road,Vehicle
from merge_exp.sim import initial_event
from time import perf_counter


def settings():
    return config(ROOT/"configs/round11.yaml")


def test_clock_and_bounds():
    assert list(map(inside,(119.9,120,719.9,720)))==[False,True,True,False]
    assert periodic(Vehicle("E","R",300,.25))==12
    assert periodic(Vehicle("E","R",300,.2499))==30
    assert list(evidence(np.log([.499,.5,2,2.01])))==[0,1,1,2]


def test_contingent_value():
    low={"a":(1.,-1.),"b":(0.,0.)}
    high={"a":(0.,0.),"b":(1.,-1.)}
    shared,branch,actions=select([.5,.5],[low,high])
    assert shared<branch and actions==["a","b"]
    shared,branch,actions=select([.5,.5],[low,low])
    assert shared==branch and actions==["a","a"]
    shared,branch,actions=select([.5,.5],[{"a":(1.,0.)},{"b":(1.,0.)}])
    assert shared is None and branch==(1.,0.)


def test_timeout_and_owner():
    cars,e=initial_event("natural_gap",110001,Road())
    view=ObservableState(0,Road(),e,tuple(cars))
    ctrl=Controller("TRACK",110001)
    ctrl.decide(view,perf_counter(),budget=-1)
    assert ctrl.counts["deadline"]==1 and ctrl.shift is None and ctrl.goal is None
    assert ctrl.next_search==0 and not ctrl.counts["launch"]
    ctrl.decide(view,perf_counter())
    assert ctrl.shift
    ctrl.reset("E2")
    assert ctrl.shift is None and not ctrl.command
    ctrl.reset("E3")
    assert ctrl.owner=="E3" and ctrl.goal is None


def test_no_truth_to_control(monkeypatch):
    import round11_traffic as traffic
    models()
    cfg=settings()
    scene=cfg["scenarios"][0]
    old=traffic.arrivals
    def change(*args):
        return tuple(replace(v,angle=45-v.angle) for v in old(*args))
    first=simulate(cfg,scene,110001,"FULL_AP",60)
    monkeypatch.setattr(traffic,"arrivals",change)
    second=simulate(cfg,scene,110001,"FULL_AP",60)
    assert first["schedule"]!=second["schedule"]
    assert first["decisions"][0][:5]==second["decisions"][0][:5]


def test_frozen_dispatch_and_pairing(monkeypatch):
    cfg=settings()
    for stage,n in (("develop",120),("event",1260),("recovery",120),("stress",90),("continuous",120),("confirm",60)):
        assert len(list(round11.jobs(cfg,stage)))==n
    monkeypatch.setattr(round11,"summary",lambda k:{"FULL_AP":{"passed":True},"passed":True,"unsafe":0})
    assert not round11.reason("confirm") and not round11.reason("continuous")
    models()
    cfg["ranges"]["confirm"]=[110001,110001]
    fixture=[]
    for _,scene,n,arm,*_ in round11.jobs(cfg,"confirm"):
        raw=simulate(cfg,scene,n,arm,38,event="natural_gap")
        fixture.append(raw)
    full,ref=fixture
    assert full["schedule"]==ref["schedule"]
    assert full["calls"]["predict"] and ref["counts"]["p3"] and not ref["calls"]
    scores=[int(r["records"][0]["crossing"] is not None) for r in fixture]
    assert not joint_bounds([[6*(scores[0]-scores[1]),0,0]],True)["passed"]
    assert joint_bounds([[6,0,0]]*30,True)["passed"]
    assert not joint_bounds([[0,0,0]]*30,True)["passed"]
    assert not joint_bounds([[6,0,np.nan]]*30,True)["passed"]

