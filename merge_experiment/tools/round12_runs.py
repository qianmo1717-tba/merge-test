"""Serial clocked cohorts, keyed physical samples and checksummed atomic recovery."""
from time import perf_counter
from statistics import mean,median
from itertools import product
from collections import Counter
from merge_exp.round5_stop import frozen_labels
from round12_common import *
from round12_policy import models
from round12_traffic import simulate
from round10_runs import summarize

ENGINE=["runs","traffic","policy","control","release","joint","guard"]


def location(stage,cfg,extra=()):
    return run_dir(stage,cfg,ENGINE,[ROOT/"tools/round10_control.py",ROOT/"tools/round10_runs.py",
                                      directory("data")/"completion.json",REVIEW/"incident/registration.json",*extra])


def bad(raw):
    return sum(raw["counts"].get(k,0) for k in ("collision","gap","bounds","no_safe_step","minimum_risk"))


def one(out,cfg,task,scene,seed,arm,end=1020,local=False,event=None,resume=True):
    path=out/"shards"/(task+".gz")
    data=path.with_suffix(".bin")
    lock=path.with_suffix(".json")
    if resume and lock.exists():
        check=read_json(lock)
        if path.exists() and data.exists() and fingerprint(path)==check["sha256"] and fingerprint(data)==check["physical_sha"]:
            return unpack(path),check
    started=now()
    raw=simulate(cfg,scene,seed,arm,end,local,event=event)
    raw["task"]=task
    physics=raw.pop("physics")
    atomic(data,physics.tobytes())
    pack(path,raw)
    check=dict(task=task,seed=seed,arm=arm,started=started,finished=now(),file="shards/"+path.name,
               sha256=fingerprint(path),physical_sha=fingerprint(data),schedule=digest(raw["schedule"]),
               samples=len(physics)//6,unsafe=bad(raw),size=data.stat().st_size+path.stat().st_size)
    assert unpack(path)["task"]==task and data.stat().st_size==check["samples"]*48
    write_json(lock,check)
    return raw,check


def smoke(cfg,resume):
    out=location("smoke",cfg)
    if reuse(out,resume):
        return
    models()
    rows=[]
    start=perf_counter()
    for arm in ("FULL_AP","P3_AP","OPEN","FROZEN","POST","CVAE","FROZEN_CVAE","LEGACY_COST","TRACK_AF","W10_A1"):
        raw,item=one(out,cfg,arm,cfg["scenarios"][0],120001,arm,38,event="natural_gap",resume=resume)
        if arm=="FULL_AP":
            print("probe",raw["calls"],flush=True)
            assert raw["calls"].get("predict")
        if arm=="P3_AP":
            assert raw["counts"]["p3"]
        rows.append(item)
    assert all(r["schedule"]==rows[0]["schedule"] for r in rows)
    for arm in ("FULL_AP","P3_AP"):
        raw,item=one(out,cfg,"traffic-"+arm,cfg["scenarios"][0],120002,arm,150,resume=resume)
        rows.append(item)
    write_csv(out/"run_ledger.csv",rows)
    complete(out,dict(tasks=len(rows),seconds=perf_counter()-start,bytes=sum(r["size"] for r in rows),
                      different=rows[-2]["sha256"]!=rows[-1]["sha256"],fixture_only=True))


def safety(cfg,resume):
    import round10_common as old
    from merge_exp.game import Gap
    from merge_exp.driver import Vehicle,ObservableState,Road
    from round10_control import certify
    archive=old.directory("safety")
    out=location("safety",cfg,[archive/"completion.json"])
    if reuse(out,resume):
        return
    models()
    probes=csv_rows(archive/"safety_paths.csv")
    import ast
    for r in probes:
        e,f,b=[Vehicle(**ast.literal_eval(r[k])) for k in ("ego","front","rear")]
        assert certify(ObservableState(2844,Road(),e,(f,b)),Gap(f,b,None),-1.5)[1]=="order"
    rows=[]
    ledger=[]
    cases=[(n,"short_ramp",label) for n,label in sorted(frozen_labels(ROOT).items())]
    cases.extend((120003,k,"controlled") for k in cfg["event_classes"][:-1])
    for arm in ("W10_A1","TRACK_A1","FULL_AP","OPEN","POST","FROZEN","CVAE","FROZEN_CVAE","LEGACY_COST","P3_AP"):
        for n,kind,label in cases:
            raw,meta=one(out,cfg,f"{arm}-{kind}-{n}",cfg["scenarios"][0],n,arm,38,event=kind,resume=resume)
            ledger.append(meta)
            rows.append(dict(arm=arm,seed=n,kind=kind,stratum=label,unsafe=bad(raw),
                             first=raw["events"][:1],counts=raw["counts"]))
        print("safety",arm,len(rows),sum(r["unsafe"]>0 for r in rows if r["stratum"] in ("controlled","initially_feasible")),flush=True)
    for n in (106002,106005,106010):
        for arm in ("W10_A1","W10_AP","background"):
            scene=dict(cfg["scenarios"][0],supply=1200)
            if arm=="background":
                scene["ramp_rate"]=0
            raw,item=one(out,cfg,f"limited-{n}-{arm}",scene,n,arm,resume=resume)
            ledger.append(item)
            rows.append(dict(arm=arm,seed=n,kind="limited",stratum="limited",unsafe=bad(raw),
                             first=raw["events"][:1],counts=raw["counts"],minimum=raw["minima"]))
    for scene in cfg["scenarios"]:
        raw,item=one(out,cfg,scene["name"],dict(scene,ramp_rate=0),120003,"background",resume=resume)
        ledger.append(item)
        rows.append(dict(arm="background",seed=120003,kind=scene["name"],stratum="controlled",
                         unsafe=bad(raw),first=raw["events"][:1],minimum=raw["minima"]))
    write_csv(out/"regression.csv",rows)
    write_csv(out/"run_ledger.csv",ledger)
    failures=[r["arm"] for r in rows if r["unsafe"] and r["stratum"] in ("initially_feasible","controlled")]
    complete(out,dict(tasks=len(rows),historical_probes=len(probes),failed=failures,passed=not failures,
                      limited_failures=sum(r["unsafe"]>0 for r in rows if r["stratum"]=="limited")))


def jobs(cfg,stage):
    spec=cfg["design"][stage]
    block="development" if stage=="develop" else stage
    a,b=cfg["ranges"][block]
    if stage=="event":
        a,b=read_json(REVIEW/"incident/registration.json")["event"]
    scenarios=cfg["scenarios"] if stage in ("develop","recovery","continuous") else cfg["scenarios"][:1]
    for arm,scene,condition,n in product(spec["arms"],scenarios,spec["cells"] if stage=="stress" else ["base"],range(a,b+1)):
        kind=cfg["event_classes"][(n-a)//30] if stage=="event" else None
        tag=kind or (condition if stage=="stress" else scene["name"])
        case=dict(scene)
        if condition=="limited":
            case["supply"]=1200
        if arm=="background":
            case["ramp_rate"]=0
        yield f"{tag}-{n}-{arm}",case,n,arm,38 if kind else 1500 if condition=="long" else 1020,condition=="local",kind
        if stage in ("develop","recovery") and arm==spec["arms"][0]:
            yield f"{tag}-{n}-background",dict(case,ramp_rate=0),n,"background",1020,False,None
            if stage=="develop":
                yield f"{tag}-{n}-TRACK_SINGLE",case,n,"TRACK_SINGLE",1020,False,None


def metrics(raw):
    r,queues,old=summarize(raw,raw["task"])
    r["chain5"]=r["chain"]
    ramps=[v for v in raw["records"] if v["source"]=="R"]
    r["chain"]=sum(all(inside(v[k]) for k in ("scheduled","admitted","head","start","merged","crossing")) for v in ramps)
    r["old_double_k"]=sum(z["natural"] for z in old)
    relay=[]
    for x,y,z in zip(ramps,ramps[1:],ramps[2:]):
        if inside(x["merged"]) and inside(y["merged"]) and inside(z["head"]) and z["scheduled"]<y["merged"]:
            relay.append(dict(task=r["task"],first=x["id"],second=y["id"],third=z["id"],
                merge1=x["merged"],merge2=y["merged"],booked=z["scheduled"],entered=z["admitted"],head=z["head"],
                k1=x.get("response"),k2=y.get("response"),natural=x.get("response")==y.get("response")=="K"))
    r["relay"]=len(relay)
    r["double_k"]=sum(z["natural"] for z in relay)
    r["occupied"]=sum(max(0,min(720,x["merged"] or 720)-max(120,x["head"])) for x in ramps if x["head"] is not None)
    r["initial_head"]=sum(max(0,min(720,x["merged"] or 720)-120) for x in ramps if x["head"] is not None and x["head"]<120)
    r["max_wait"]=max((min(720,x["merged"] or 720)-x["scheduled"] for x in ramps if x["scheduled"]<720),default=0)
    r["follow_chain"]=sum(inside(x["scheduled"]) and (x["crossing"] or 1e6)<1020 for x in ramps)
    for lo,hi in ((120,1200),(720,1020),(1200,1500)):
        r[f"cross_{lo}_{hi}"]=sum(lo<=(x["crossing"] or 1e6)<hi for x in ramps)
    q=[x for x in queues if 120<=x["t"]<=720]
    r["slope"]=float(np.polyfit([x["t"] for x in q],[x["external"]+x["internal"] for x in q],1)[0]) if len(q)>1 else None
    r.update(raw["calls"])
    return r,queues,relay


def gate(rows,arm):
    result={}
    for scene in ("near_high","low_high"):
        group=[r for r in rows if r["scene"]==scene]
        a,b=([r for r in group if r["arm"]==k] for k in (arm,"W10_A1"))
        assert len(a)==len(b)==10 and [r["seed"] for r in a]==[r["seed"] for r in b]
        heads=[x["head300"]-y["head300"] for x,y in zip(a,b) if None not in (x["head300"],y["head300"])]
        success=sum(r["chain5"]>0 for r in a)
        ref=sum(r["chain5"]>0 for r in b)
        delta=[sum(x[k]-y[k] for x,y in zip(a,b)) for k in ("ramp","chain5")]
        relays=sum(r["relay"]>0 for r in a)
        natural=sum(r["double_k"] for r in a)
        strict=scene=="near_high" or ref<5
        ok=(min(delta)>0 and len(heads)==10 and median(heads)<0) if strict else min(delta)>=0
        result[scene]=dict(success=success,baseline=ref,ramp_delta=delta[0],chain_delta=delta[1],
            heads=len(heads),median=median(heads) if heads else None,relays=relays,natural=natural,
            passed=success>=5 and ok and (scene!="near_high" or relays>=2 and natural>=1))
    result["passed"]=all(x["passed"] for x in result.values()) and not any(r["unsafe"] for r in rows)
    return result


def batch(cfg,stage,resume):
    out=location(stage,cfg)
    if reuse(out,resume):
        return read_json(out/"completion.json")["summary"]
    models()
    plan=list(jobs(cfg,stage))
    write_json(out/"plan.json",plan)
    ledger=[]
    rows=[]
    schedules={}
    for task,scene,n,arm,end,local,event in plan:
        raw,meta=one(out,cfg,task,scene,n,arm,end,local,event,resume=resume)
        family=task.rsplit("-",1)[0]
        if arm!="background":
            assert schedules.setdefault(family,meta["schedule"])==meta["schedule"]
        ledger.append(meta)
        if not event:
            row,_,_=metrics(raw)
            rows.append(row)
        if len(ledger)%10==0 or len(ledger)==1:
            print(stage,len(ledger),len(plan),task,"issues",sum(v["unsafe"]>0 for v in ledger),flush=True)
            write_csv(out/"run_ledger.csv",ledger)
    write_csv(out/"run_ledger.csv",ledger)
    result=dict(tasks=len(ledger),unsafe=sum(r["unsafe"]>0 for r in ledger))
    if rows:
        write_csv(out/"seed_metrics.csv",rows)
    if stage in ("develop","recovery"):
        for arm in ("FULL_AP","TRACK_AP"):
            result[arm]=gate(rows,arm)
    complete(out,result)
    return result


if __name__=="__main__":
    cfg=config(ROOT/"configs/round12.yaml")
    smoke(cfg,True)
    safety(cfg,True)
    if read_json(directory("safety")/"completion.json")["summary"]["passed"]:
        batch(cfg,"develop",True)

