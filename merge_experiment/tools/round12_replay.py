"""Recover R11 TRACK_AP queue and autonomous driver state at the measurement boundary."""
from collections import deque
from copy import deepcopy
from round12_common import *
from round11_traffic import simulate
from round11_control import Controller,nominate,moving_pairs
from merge_exp.sim import arrivals
from merge_exp.driver import Vehicle,Road,ObservableState
from merge_exp.safety import sampled_stop
from merge_exp.planner import integrate,bounded_jerk


def latest(e,due,tick,s,v):
    for wait in range((due-tick)//2,-1,-1):
        pos,vel,acc=e.s,e.v,e.a
        for step in range((due-tick)//2):
            j=bounded_jerk(acc,0. if step<wait else 2.5,.2)
            for _ in range(2):
                pos,vel,acc=integrate(pos,vel,acc,j,.1)
        if pos>=s-1 and vel>=v-1:
            return tick+2*wait


def snapshots(raw,samples):
    heads=[r for r in raw["records"] if r["head"] is not None]
    first=heads[0]
    def ticks(r):
        start=int(np.ceil(r["head"]*5-1e-8))*2
        end=round((r["start"] or raw["stop"])*10)
        return start,end
    a,b=ticks(first)
    x=samples[(samples[:,1]==raw["records"].index(first))&(samples[:,0]>=a)&(samples[:,0]<b)&(samples[:,0]%2==0)]
    def when(cond):
        return int(x[cond,0][0]) if np.any(cond) else None
    lost=next((w["tick"] for w in raw["windows"] if w["ego"]==first["id"] and w["reason"] in
              ("lost_pair","lost_corridor","dynamic","empty_band","sweep","order")),None)
    states=dict(entry=a,first_decel=when(x[:,4]<-.05),first_stop=when(x[:,3]<.25),
                lost_window=lost,pre_launch=b if first["start"] is not None else None)
    if raw["scene"]["name"]=="near_high":
        states["initial"]=next((1200 for r in heads if r["head"]<=120<(r["start"] or 1020)),None)
        states["longest"]=ticks(max(heads,key=lambda v:(v["merged"] or 1020)-v["head"]))[0]
    return states


def restore(raw,physics,tick):
    t=tick*.1
    schedule=arrivals(raw["scene"],raw["seed"],raw["stop"])
    rows={v["id"]:deepcopy(v) for v in raw["records"]}
    i=sum(v.time<=t+1e-9 for v in schedule)
    waiting={k:deque(x for x in schedule[:i] if x.source==k and (rows[x.id]["admitted"] or 1e9)>t) for k in ("M","R")}
    cars,ramp=[],[]
    lo,hi=np.searchsorted(physics[:,0],[tick,tick+1])
    for _,idx,s,v,a,d in physics[lo:hi]:
        r=raw["records"][int(idx)]
        (ramp if d<0 else cars).append(Vehicle(r["id"],r["source"],s,v,a,d))
    for v in rows.values():
        for k in ("admitted","head","first_search","start","merged","crossing","exit"):
            if v[k] is not None and (v[k]>t or (k in ("start","first_search") and v[k]==t)):
                v[k]=None
        if v["start"] is None:
            for k in ("pair","response","evidence_tick"):
                v.pop(k,None)
    signals={b:(h,label,delay,peak,ego) for h,b,ego,label,_,_,delay,peak,_ in raw["response_history"] if h<tick}
    assert ramp and len(ramp)==sum(x["source"]=="R" and x["admitted"] is not None and x["merged"] is None for x in rows.values())
    ctrl=Controller("TRACK",raw["seed"])
    ctrl.reset(ramp[0].id)
    return (tick,i,cars,ramp,waiting,{},-1.,signals,rows,ctrl)


def replay(cfg,resume):
    root=ROOT/cfg["baseline"]
    out=run_dir("replay",cfg,["replay"],[root/"completion.json"])
    if reuse(out,resume):
        return
    results=[]
    for r in csv_rows(root/"run_ledger.csv"):
        if r["arm"]!="TRACK_AP":
            continue
        src=root/r["file"]
        raw=unpack(src)
        samples=np.memmap(src.with_suffix(".bin"),dtype="<f8",mode="r").reshape(-1,6)
        path=out/"shards"/(r["task"]+".gz")
        lock=path.with_suffix(".sha256")
        if resume and lock.exists() and path.exists() and fingerprint(path)==lock.read_text():
            results.extend(unpack(path))
            continue
        entries=[]
        for kind,tick in snapshots(raw,samples).items():
            tags=dict(stage="replay",task=raw["task"],seed=raw["seed"],scene=raw["scene"]["name"],
                      state=kind,tick=tick,source=r["sha256"])
            if tick is None:
                entries.append(dict(**tags,reason="not_reached"))
                continue
            state=restore(raw,samples,tick)
            ego=state[3][0]
            view=ObservableState(tick,Road(),ego,tuple(state[2]))
            dense=nominate(view,moving_pairs(view).values(),True)
            end=min(1020,tick*.1+30)
            old=next(x for x in raw["records"] if x["id"]==ego.id)
            entries.append(dict(**tags,arm="original",ego=ego.id,s=ego.s,v=ego.v,start=old["start"],pair=old.get("pair"),
                                success=(old["merged"] or 1e9)<=end,reason="archived"))
            for mode,expanded,track,retry in (("dense",True,0,0),("track",False,1,0),("restart",False,0,1),("combined",True,1,1)):
                ctrl=Controller("TRACK",raw["seed"],factors=f"1{track}{retry}",dense=expanded)
                x=simulate(cfg,raw["scene"],raw["seed"],"TRACK_AP",stop=end,initial=(*state[:-1],ctrl))
                trip=next(v for v in x["records"] if v["id"]==ego.id)
                new=next((w for w in x["windows"] if "due" in w),{})
                first=next((w for w in x["windows"] if w["reason"] not in ("track","approach","valid","wait")),None)
                records={k[0]:k for k in raw["decisions"] if k[0]>=tick}
                different=next((c[0] for c in x["decisions"] if c[0] not in records or abs(c[2]-records[c[0]][2])>1e-8),None)
                entries.append(dict(**tags,arm=mode,ego=ego.id,s=ego.s,v=ego.v,dense=len(dense),
                    first_command_diff=different,first_rejection=first,first_target=new,
                    latest_start=latest(ego,new["due"],tick,new["s"],new["v"]) if new else None,
                    exit_margin=sampled_stop(ego.s,ego.v,ego.a,.1,.2,547.6,mode="comfort").margin,
                    start=trip["start"],pair=trip.get("pair"),success=trip["merged"] is not None and not x["events"] and not x["counts"].get("no_safe_step"),
                    reason=ctrl.last_reason,counts=x["counts"]))
        pack(path,entries)
        atomic(lock,fingerprint(path).encode())
        results.extend(entries)
        print("R11 forks",r["task"],len(results),flush=True)
    write_csv(out/"candidate_replay.csv",results)
    complete(out,dict(tasks=len(results),forks=sum(v.get("arm") not in ("original",None) for v in results)))


if __name__=="__main__":
    replay(config(ROOT/"configs/round12.yaml"),True)

