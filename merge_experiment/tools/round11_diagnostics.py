"""Post-hoc decomposition on archived trajectories. Never called inside control."""
from round11_common import *
from round10_control import rollout
from merge_exp.driver import Vehicle, Road, WIDTH, LENGTH
from merge_exp.corridor import adverse_path,position_bounds
from merge_exp.planner import lane_position,time_axis,bounded_jerk
import pandas as pd


def first_cut(raw,src):
    traces=raw["windows"]
    trips={r["id"]:r for r in raw["records"]}
    table=[]
    samples=np.memmap(src.with_suffix(".bin"),mode="r",dtype="<f8").reshape(-1,6)
    seen=set()
    for row in traces:
        if "pair" not in row or row["reason"] not in ("empty_band","sweep","dynamic","guard","order","track","approach","valid"):
            continue
        ego=row["ego"]
        key=ego,row["reason"]
        if key in seen:
            continue
        seen.add(key)
        tick=row["tick"]
        lo,hi=np.searchsorted(samples[:,0],[tick,tick+1])
        cars={}
        for _,i,s,v,a,d in samples[lo:hi]:
            vehicle=raw["records"][int(i)]
            cars[vehicle["id"]]=Vehicle(vehicle["id"],vehicle["source"],s,v,a,d)
        e=cars[ego]
        f,b=[cars.get(k) for k in row["pair"]]
        if not f or not b:
            continue
        times=time_axis(.1,3.2)
        front=adverse_path(f,times,True)
        rear=adverse_path(b,times,False)
        shared=np.abs(lane_position(times,3.))<=WIDTH
        for goal in (0.,1.5,-1.5,2.5):
            acc=e.a
            jerks=[]
            for i in range(16):
                j=bounded_jerk(acc,goal,.2)
                acc+=.2*j
                jerks.append(j)
            pos,speed,_=rollout(e,jerks)
            lower,upper,leader,road=position_bounds(Road(),speed,shared,times<=3.00001,front,rear)
            fail=np.flatnonzero(lower>upper)
            idx=fail[0] if len(fail) else int(np.argmin(upper-lower))
            trip=trips[ego]
            table.append(dict(task=raw["task"],ego=ego,tick=tick,actual_s=e.s,actual_v=e.v,room=547.6-e.s,
                reason=row["reason"],recorded_pair=row["pair"],front=f.id,rear=b.id,diagnostic_target=goal,
                first_negative_s=times[idx] if len(fail) else None,affected_tick=tick+int(round(times[idx]*10)),
                lower=lower[idx],upper=upper[idx],front_limit=leader[idx],road_limit=road[idx],
                rear_violation=lower[idx]-pos[idx],front_violation=pos[idx]-leader[idx],
                width=upper[idx]-lower[idx],road_active=road[idx]<leader[idx],command=row["command"],
                due=row["due"],start=trip["start"],merged=trip["merged"],cross=trip["crossing"]))
    return table


def opportunities():
    root=directory("replay")
    df=pd.read_csv(root/"tracking_factorial.csv",dtype={"arm":str})
    traces=pd.read_csv(root/"window_trace.csv",dtype={"arm":str})
    done=df[df.success].copy()
    rows=[]
    for tol in (.5,1.,2.):
        realized={}
        for (seed,snap,arm),part in traces.groupby(["seed","snapshot","arm"],sort=False):
            realized[seed,snap,arm]=part
        clusters={}
        for row in done.itertuples():
            tick=round(row.launch*10)
            path=realized.get((row.seed,row.snapshot,row.arm))
            if path is None:
                continue
            sample=path[path.tick==tick]
            if not len(sample):
                continue
            speed=sample.iloc[0].actual_v
            key=row.seed,row.ego,row.pair,tick
            values=clusters.setdefault(key,[])
            match=next((v for v in values if abs(v["speed"]-speed)<=tol),None)
            if match is None:
                match=dict(seed=row.seed,ego=row.ego,pair=row.pair,tick=tick,speed=speed,tolerance=tol,arms=set(),states=set())
                values.append(match)
            match["arms"].add(row.arm)
            match["states"].add(row.snapshot)
        for group in clusters.values():
            for item in group:
                rows.append(dict(item,arms=sorted(item["arms"]),states=sorted(item["states"])))
    write_csv(REVIEW/"unique_windows.csv",rows)
    seed=df.groupby(["seed","arm"]).success.sum().unstack()
    contrasts=[]
    for digit in range(3):
        plus=seed[[k for k in seed if k!="dense" and k[digit]=="1"]].mean(axis=1)
        minus=seed[[k for k in seed if k!="dense" and k[digit]=="0"]].mean(axis=1)
        contrasts.append(dict(factor="FTR"[digit],**ci(plus-minus)))
    write_csv(REVIEW/"factor_effects.csv",contrasts)

