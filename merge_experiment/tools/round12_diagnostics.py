"""Post hoc ID checks and single-epoch AP alternatives on identical physical inputs."""
from collections import defaultdict
from dataclasses import replace
from round12_common import *
from merge_exp.driver import Vehicle,Road,Driver
from round10_control import alignment,follower_step
from round12_release import multi


def paired_release(cfg,resume=True):
    dev=directory("develop")
    out=run_dir("paired-release",cfg,["diagnostics","release"],[dev/"completion.json"])
    if reuse(out,resume):
        return
    road=Road()
    results=[]
    for r in csv_rows(dev/"run_ledger.csv"):
        if r["arm"]!="TRACK_AP":
            continue
        path=dev/r["file"]
        raw=unpack(path)
        rec=raw["records"]
        trips={x["id"]:x for x in rec}
        drivers={x["id"]:Driver(**x["driver"]) for x in raw["schedule"]}
        physics=np.memmap(path.with_suffix(".bin"),mode="r",dtype="<f8").reshape(-1,6)
        by_tick=defaultdict(list)
        for row in raw["releases"]:
            t,lead,follower,slots,valid,nominal,ref=row
            if slots or t%50==0:
                by_tick[t].append(row)
        def group(t):
            a,b=np.searchsorted(physics[:,0],[t,t+1])
            return [Vehicle(rec[int(i)]["id"],rec[int(i)]["source"],s,v,acc,d) for _,i,s,v,acc,d in physics[a:b]]
        for t,rows in by_tick.items():
            cars=group(t)
            main=[v for v in cars if v.d>=0]
            ramp=[v for v in cars if v.d<0]
            if not ramp:
                continue
            h=ramp[0]
            trip=trips[h.id]
            if trip["start"] is not None and round(trip["start"]*10)<t:
                wait=3.-(t-round(trip["start"]*10))*.1
            else:
                wait=max(3.,min(9.,(550-h.s)/max(h.v,5)))
            following={v.id:v for v in group(t+1)}
            for _,lead,follower,slots,valid,normal,ref in rows:
                if lead not in following or follower not in following:
                    continue
                ix=next(i for i,r in enumerate(ramp) if r.id==lead)
                a,b=ramp[ix:ix+2]
                assert b.id==follower
                old=alignment(b,a,main,wait+3*ix,normal,road)
                new,union=multi(b,a,main,slots,t,normal,road)
                assert new==ref and len(union)==len(valid)
                def rollout(target):
                    return follower_step(b,a,following[a.id],drivers[b.id],road,target if target is not None and abs(target-normal)>1e-6 else None)
                x,xmargin=rollout(old)
                y,ymargin=rollout(new)
                assert abs(y.v-following[follower].v)<1e-7
                results.append(dict(stage="develop",scene=raw["scene"]["name"],seed=raw["seed"],arm="TRACK_AP",tick=t,
                    source=r["sha256"],lead=lead,id=follower,slots=len(slots),n=len(valid),single=old,multi=new,
                    single_v=x.v,multi_v=y.v,change=y.v-x.v,single_margin=xmargin,multi_margin=ymargin))
        print("same AP",r["task"],len(results),flush=True)
    write_csv(out/"paired_release.csv",results)
    complete(out,dict(tasks=20,rows=len(results),different=sum(abs(r["change"])>1e-8 for r in results)))

