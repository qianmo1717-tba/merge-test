"""V3 algebra, information boundary, actuator and interrupt tests."""
import sys
import pickle
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import pytest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import round12
from round12_common import ROOT,config
from round12_policy import select,models,evidence
from round12_joint import identity
from round12_release import multi,project_set,releases
from round12_opportunity import windows,match
from round12_traffic import simulate
from round12_control import Controller
from round12_verify import joint_bounds
from merge_exp.driver import Vehicle,Road
from merge_exp.belief import posterior


def settings():
    return config(ROOT/"configs/round12.yaml")


def test_eq23():
    a=identity(.75,.3,.15,.85,.6)
    assert a["threshold"]==pytest.approx(9/14)
    assert [a["gap"],a["frozen_gap"],a["change"]]==pytest.approx([.675,.36,.315])
    assert identity(.55,.3,.15,.85)["gap"]==pytest.approx(.535)
    assert identity(.6,.5,.6,.2,.55)["direction"]=="below"
    assert identity(.6,.5,.6,.6,.55)["threshold"] is None
    assert identity(1,.5,None,.6)["support"]=="forced"
    assert identity(.8,.9,None,None)["gap"] is None


def test_branches():
    assert list(evidence(np.log([.49,.5,2,2.01])))==[0,1,1,2]
    x,y,actions=select([.3,.7],[{"stay":(1.,0.),"switch":(0.,0.)},{"stay":(0.,0.),"switch":(1.,0.)}])
    assert y>x and actions==["stay","switch"]
    assert select([.4,.6],[{},{"go":(2.,0.)}])==(None,None,[])
    prior=np.array([.2,.3,.5])
    for p in (np.array([.1,.5,.9]),np.zeros(3)):
        assert np.allclose(posterior(prior,p,[.1,.1]),prior)


def test_release_sets():
    assert project_set([],10) is None
    a=[(10,"g",3.,5.),(10,"h",10.,12.)]
    assert project_set(a,8.)==10.
    assert project_set(a+[(12,"g",3.,4.)],8.)==4.
    ctrl=Controller("TRACK",120001)
    ctrl.menu=[{"due":10},{"due":14}]
    assert releases(ctrl,2,3)==[40,44]
    assert releases(ctrl,12,3)==[44]
    assert not releases(ctrl,16,3)
    assert multi(Vehicle("R","R",300,10),Vehicle("P","R",310,9),[],[42],2,10,Road())==(None,[])


def test_match():
    def c(t,v,target):
        return dict(pair=("A","B"),due=t,v=v,target=target)
    x=windows([c(2,11,0),c(4,11,0),c(4,10,1)])
    y=windows([c(4,10,0),c(4,12,1)])
    assert len(x)==len(match(x,y,1))==2
    assert len(match(x,y,.5))==1
    assert not match([],y,2)


def test_blind_first(monkeypatch):
    import round12_traffic as traffic
    cfg=settings()
    models()
    original=traffic.arrivals
    first=simulate(cfg,cfg["scenarios"][0],120002,"FULL_AP",45)
    def alt(*args):
        return tuple(replace(v,angle=45-v.angle) for v in original(*args) if v.time<first["decisions"][0][0]*.1+1.)
    monkeypatch.setattr(traffic,"arrivals",alt)
    other=simulate(cfg,cfg["scenarios"][0],120002,"FULL_AP",45)
    assert first["schedule"]!=other["schedule"]
    assert first["decisions"][0][:5]==other["decisions"][0][:5]


def test_checkpoint(tmp_path):
    cfg=settings()
    models()
    state=[]
    def capture(*s):
        if s[0]==60:
            state.append(deepcopy(s))
    def run(**kw):
        return simulate(cfg,cfg["scenarios"][0],120001,"FULL_AP",15,event="natural_gap",**kw)
    complete=run(capture=capture)
    p=tmp_path/"checkpoint.pkl"
    p.write_bytes(pickle.dumps(state[0]))
    resumed=run(initial=pickle.loads(p.read_bytes()))
    assert complete["records"]==resumed["records"]
    assert [d[:5] for d in complete["decisions"] if d[0]>=60]==[d[:5] for d in resumed["decisions"]]
    arr=np.asarray(complete["physics"]).reshape(-1,6)
    assert np.array_equal(arr[arr[:,0]>=60].ravel(),np.asarray(resumed["physics"]))


def test_locks(monkeypatch):
    cfg=settings()
    for k,n in (("develop",180),("event",1440),("stress",90),("recovery",140),("continuous",140),("confirm",120)):
        assert len(list(round12.jobs(cfg,k)))==n
    monkeypatch.setattr(round12,"summary",lambda k:dict(FULL_AP={"passed":False},passed=True,unsafe=0))
    assert round12.reason("continuous")==round12.reason("confirm")=="recovery_failed"
    assert not round12.reason("stress")
    assert joint_bounds([[6,0,0]]*30,True)["passed"]
    assert not joint_bounds([[6,0,1e-10]]*30,True)["passed"]

