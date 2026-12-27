"""Additional fixed-menu contrasts and event generator checks. Read-only of live runs."""
from copy import deepcopy
from dataclasses import replace
from round12_common import *
from round12_policy import Policy,models
from round12_control import nominate,moving_pairs,ordered
from round12_opportunity import prefix_history
from merge_exp.driver import Road,Vehicle,ObservableState
from merge_exp.response import Context,nominal
from merge_exp.belief import yield_probability
from merge_exp.safety import sampled_stop
from merge_exp.sim import initial_event


def evaluate(cfg,resume):
    event=directory("event")
    out=run_dir("fixed",cfg,["compare","policy","control","opportunity","joint"],[event/"completion.json",directory("data")/"completion.json"])
    if reuse(out,resume):
        return
    models()
    checks=[]
    fixed=[]
    sensitivity=[]
    names=dict(zip(cfg["event_classes"],cfg["design"]["event"]["cells"]))
    for task in csv_rows(event/"run_ledger.csv"):
        if task["arm"]!="BRANCH":
            continue
        source=event/task["file"]
        kind=task["task"].split("-")[0]
        raw=unpack(source)
        seed=raw["seed"]
        main,e=initial_event(kind,seed,Road())
        arr=np.memmap(source.with_suffix(".bin"),dtype="<f8",mode="r").reshape(-1,6)
        assert np.allclose(arr[:len(main)+1,2:],[[v.s,v.v,v.a,v.d] for v in main+[e]])
        stamp=dict(stage="fixed",scene=kind,cell=names[kind],seed=seed,source=task["sha256"])
        checks.append(dict(**stamp,ego=e.id,s=e.s,speed=e.v,acc=e.a,front=main[0].s-e.s,
            rear=e.s-main[1].s,front_a=main[0].a,room=547.6-e.s,
            stopping=sampled_stop(e.s,e.v,e.a,.1,.2,547.6,mode="comfort").status))
        times=[0]
        t=next((r[0] for r in raw["decisions"] if r[0]>=10 and r[4]),None)
        if t:
            times.append(t)
        for tick in times:
            ix=np.searchsorted(arr[:,0],[tick,tick+1])
            cars=[]
            ego=None
            for _,idnum,s,v,a,d in arr[slice(*ix)]:
                r=raw["records"][int(idnum)]
                veh=Vehicle(r["id"],r["source"],s,v,a,d)
                if veh.source=="R":
                    ego=veh
                else:
                    cars.append(veh)
            view=ObservableState(tick,Road(),ego,tuple(cars))
            pairs=moving_pairs(view)
            menu=nominate(view,pairs.values(),True)
            observed=Policy("FULL",seed)
            prefix_history(raw,arr,tick,observed)
            for arm in cfg["event_arms"]:
                if arm=="BASE":
                    choices=menu
                    values=[]
                else:
                    pol=Policy(arm,seed)
                    if not pol.frozen:
                        pol.belief=deepcopy(observed.belief)
                    pol.prepare(view,pairs,float("inf"),64,True)
                    choices=pol.rank(view,deepcopy(menu),pairs)
                    values=[r[0] for r in pol.pool.values()]
                row=choices[0] if choices else {}
                primary=next((m for m in values if m["target"]==0 and ordered(view,pairs[m["pair"]])),{})
                fixed.append(dict(**stamp,tick=tick,arm=arm,menu=digest(menu),n=len(menu),kept=len(choices),pair=row.get("pair"),
                    target=row.get("target"),due=row.get("due"),p=primary.get("p_y"),D=primary.get("D"),
                    recourse=sum(bool(m["actions"]) for m in values),split=sum(m["split"] for m in values),
                    value=[(m["shared"],m["branch"]) for m in values if m["branch"]]))
            for g in pairs.values():
                if not ordered(view,g):
                    continue
                for u in (-1.5,0.,1.5):
                    c=Context(ego,g.rear,g.front,g.follower,u,view.road)
                    ref=nominal(c,.1)
                    if not any(ref.feasible):
                        continue
                    theta=np.arange(46)
                    probs=yield_probability(ref.delta,ref.gain,theta,6.5,ref.feasible)
                    sensitivity.append(dict(**stamp,tick=tick,pair=g.key,u=u,delta=ref.delta,gain=ref.gain,
                        spread=float(np.ptp(probs)),probabilities=probs.tolist(),p25=probs[25]))
        if len(checks)%30==0:
            print("fixed",len(checks),flush=True)
    write_csv(out/"initial_conditions.csv",checks)
    write_csv(out/"fixed_menu.csv",fixed)
    write_csv(out/"response_scan.csv",sensitivity)
    complete(out,dict(tasks=len(checks),rankings=len(fixed),scans=len(sensitivity)))

