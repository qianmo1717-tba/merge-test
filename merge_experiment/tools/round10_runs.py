"""Serial continuous experiment, inventory conservation and service comparisons."""
from statistics import mean, median
from round10_common import *
from round10_traffic import simulate, arrivals,asdict


def summarize(raw,tag):
    vehicles=raw["records"]
    assert len(vehicles)==len(raw["schedule"])==len({r["id"] for r in vehicles})
    assert [(r["id"],r["scheduled"]) for r in vehicles]==[(r["id"],r["time"]) for r in raw["schedule"]]
    ramp=[r for r in vehicles if r["source"]=="R"]
    for key in ("admitted","head","start","merged"):
        times=[v[key] if v[key] is not None else 1e8 for v in ramp]
        assert times==sorted(times)
    for r in ramp:
        times=[r[k] if r[k] is not None else 1e8 for k in ("scheduled","admitted","head","start","merged","crossing")]
        assert times==sorted(times),r
    groups=[]
    for r in raw["balances"]:
        t=r["t"]
        state=[sum(v[k] is not None and v[k]<t-1e-8 for v in ramp) for k in ("scheduled","admitted","merged","crossing")]
        # A completed integration at t is already present in the physical snapshot.
        at=sum(v["merged"] is not None and abs(v["merged"]-t)<1e-8 for v in ramp)
        pending=sum(t-.1+1e-9<v["scheduled"]<t for v in ramp)
        assert r["external"]+pending==state[0]-state[1]
        assert r["internal"]==state[1]-state[2]-at
        assert r["merged_uncrossed"]==state[2]+at-state[3]
        groups.append(dict(task=tag,t=t,external=state[0]-state[1],pending_tick=pending,
                           internal=state[1]-state[2],merged_uncrossed=state[2]-state[3],
                           scheduled=state[0],entries=state[1],merges=state[2],crossings=state[3]))
    heads=[min(300,(r["merged"] or raw["stop"])-r["head"]) for r in ramp if inside(r["head"])]
    new=[v for v in ramp if inside(v["scheduled"])]
    def area(r,key):
        return max(0,min(720,r[key] or 720)-max(120,r["scheduled"]))
    main=[v for v in vehicles if v["source"]=="M" and inside(v["scheduled"])]
    missing=[v["id"] for v in main if v["crossing"] is None]
    delay=mean(v["crossing"]-v["admitted"] for v in main) if main and not missing else None
    count=raw["counts"]
    n=sum(inside(v["crossing"]) for v in ramp)
    m=sum(inside(v["crossing"]) and v["source"]=="M" for v in vehicles)
    info=dict(task=tag,scene=raw["scene"]["name"],rate=raw["scene"]["ramp_rate"],seed=raw["seed"],arm=raw["arm"],
              occupancy_max=count["maximum_occupancy"],window_booking=len(new),new_entry=sum(inside(r["admitted"]) for r in new),
              chain=sum(all(inside(r[k]) for k in ("admitted","start","merged","crossing")) for r in new),
              entries=sum(inside(r["admitted"]) for r in ramp),merges=sum(inside(r["merged"]) for r in ramp),
              ramp=n,main=m,flow=(n+m)*6,head300=mean(heads) if heads else None,heads=len(heads),
              q_area=sum(area(v,"merged") for v in ramp),external_area=sum(area(v,"admitted") for v in ramp),
              pending720=sum(r["scheduled"]<720 and (r["merged"] is None or r["merged"]>=720) for r in ramp),
              external720=sum(r["scheduled"]<720 and (r["admitted"] is None or r["admitted"]>=720) for r in ramp),
              main_time=delay,main_censored=len(missing),missing_ids=missing,
              main_wait=mean((v["admitted"] or raw["stop"])-v["scheduled"] for v in main) if main else None,
              observed_cross=sum(r["crossing"] is not None and r["crossing"]>=720 for r in ramp),
              **{k:count.get(k,0) for k in ("collision","gap","bounds","no_safe_step","minimum_risk","deadline",
                    "real_search","search","nominal","launch_checks","launch","sweep","empty_band","dynamic","intersection",
                    "projected","speed_changed","advance_braking","main_hard_braking_steps","follower_hard_braking_steps")})
    chains=[]
    for first,second,third in zip(ramp,ramp[1:],ramp[2:]):
        if inside(first["merged"]) and inside(second["merged"]) and inside(third["head"]) and third["scheduled"]<=second["start"]:
            chains.append(dict(task=tag,seed=raw["seed"],arm=raw["arm"],scene=info["scene"],first=first["id"],
                               second=second["id"],third=third["id"],first_merge=first["merged"],second_merge=second["merged"],
                               third_booking=third["scheduled"],third_entry=third["admitted"],third_head=third["head"],
                               natural=first["response"]==second["response"]=="K"))
    info["chains"]=len(chains)
    info["unsafe"]=sum(info[k] for k in ("collision","gap","bounds","no_safe_step","minimum_risk"))
    return info,groups,chains


def batch(out,cfg,jobs,resume):
    ledger=[]
    summary=[]
    queues=[]
    relays=[]
    funnel=[]
    stamps=[]
    plan=[dict(task=name,scenario=s,seed=n,arm=a,stop=t,local=l) for name,s,n,a,t,l in jobs]
    reg=out/"tasks.json"
    if reg.exists():
        assert read_json(reg)==plan
    else:
        write_json(reg,plan)
    # A summary-only revision can reuse physical simulations, never old balances.
    if resume:
        current=read_json(out/"manifest.json")
        for directory_path in out.parent.glob("*/tasks.json"):
            prior=directory_path.parent
            if prior==out or read_json(directory_path)!=plan:
                continue
            previous=read_json(prior/"manifest.json")
            if any(previous[k]!=current[k] for k in ("configuration","inputs")):
                continue
            if any(previous["sources"].get(k)!=v for k,v in current["sources"].items() if k!="round10_runs.py"):
                continue
            for item in plan:
                src=prior/"shards"/(item["task"]+".json.gz")
                dst=out/"shards"/src.name
                stamp=src.with_suffix(".meta")
                if not dst.exists() and stamp.exists() and src.exists() and fingerprint(src)==read_json(stamp)["sha256"]:
                    atomic(dst,src.read_bytes())
                    write_json(dst.with_suffix(".meta"),dict(read_json(stamp),reused_from=prior.name))
    for i,(tag,scene,seed,arm,end,local) in enumerate(jobs,1):
        p=out/"shards"/(tag+".json.gz")
        stamp=p.with_suffix(".meta")
        start=now()
        if resume and stamp.exists() and p.exists() and fingerprint(p)==read_json(stamp)["sha256"]:
            raw=unpack(p)
        else:
            raw=simulate(cfg,scene,seed,arm,end,local)
            pack(p,raw)
            write_json(stamp,dict(start=start,end=now(),sha256=fingerprint(p)))
        assert raw["schedule"]==[asdict(a) for a in arrivals(scene,seed,end)]
        assert raw["arm"]==arm and raw["stop"]==end and raw["scene"]==scene
        info,q,links=summarize(raw,tag)
        ledger.append(dict(task=tag,seed=seed,arm=arm,file=p.relative_to(out).as_posix(),**read_json(stamp),schedule=digest(raw["schedule"])))
        summary.append(info)
        queues.extend(q)
        relays.extend(links)
        funnel.extend(dict(task=tag,booking=cohort(v["scheduled"]),**v) for v in raw["records"])
        stamps.append(dict(task=tag,p50=raw["runtime"][0],p95=raw["runtime"][1],p99=raw["runtime"][2],
                         deadlines=info["deadline"],calls=raw["counts"]))
        if i<=3 or i%5==0 or i==len(jobs):
            print(out.parent.name,i,len(jobs),tag,"ramp",info["ramp"],"unsafe",info["unsafe"],flush=True)
    for name,rows in (("run_ledger",ledger),("seed_metrics",summary),("vehicle_funnel",funnel),("relay_trace",relays),
                      ("queue_balance",queues),("runtime",stamps)):
        write_csv(out/(name+".csv"),rows)
    return summary


def capacity(cfg,resume):
    out=run_dir("capacity",cfg,["control","traffic","runs"],[directory("audit")/"registry.json"])
    if reuse(out,resume):
        return
    jobs=[]
    for case in cfg["scenarios"]:
        for n in range(100101,100111):
            for arm in cfg["arms"]:
                jobs.append((f'{case["name"]}-{n}-{arm}',case,n,arm,1020,False))
    for rate in (100,200,300):
        case=dict(cfg["scenarios"][0],ramp_rate=rate)
        for n in range(100101,100104):
            for arm in ("A1","AP"):
                jobs.append((f'scan{rate}-{n}-{arm}',case,n,arm,1020,False))
    rows=batch(out,cfg,jobs,resume)
    scan=[r for r in rows if r["scene"]=="near_high" and r["seed"]<=100103 and r["arm"] in ("A1","AP")]
    write_csv(out/"demand_scan.csv",scan)
    complete(out,dict(tasks=len(rows),scan=len(scan),hard_bound="unknown",unsafe=sum(r["unsafe"] for r in rows),
                 maximum=max(r["occupancy_max"] for r in rows),head=cfg["primary_head"],selected=cfg["primary_admission"]))


def gate(rows):
    results={}
    for scene in ("near_high","low_high"):
        group={(r["seed"],r["arm"]):r for r in rows if r["scene"]==scene}
        values=[(group[n,"AP"],group[n,"A1"]) for n in range(103001,103011)]
        diff=lambda k:sum(a[k]-b[k] for a,b in values)
        baseline=sum(b["chain"]>0 for a,b in values)
        heads=[a["head300"]-b["head300"] for a,b in values if a["head300"] is not None and b["head300"] is not None]
        good=sum(a["chain"]>0 for a,b in values)
        relays=sum(a["chains"]>0 and not a["unsafe"] for a,b in values)
        retain=scene=="low_high" and baseline>=5
        gain=(diff("ramp")>=0 and diff("chain")>=0) if retain else (
            diff("ramp")>0 and diff("chain")>0 and len(heads)==10 and median(heads)<0)
        results[scene]=dict(ap=good,a1=baseline,relay_seeds=relays,ramp_delta=diff("ramp"),chain_delta=diff("chain"),
            head_pairs=len(heads),median=median(heads) if heads else None,passed=good>=5 and gain and (scene!="near_high" or relays>=2))
    return dict(scenes=results,recovered=all(r["passed"] for r in results.values()) and not any(r["unsafe"] for r in rows))


def admission(cfg,resume):
    out=run_dir("admission",cfg,["control","traffic","runs"],[directory(s)/"completion.json" for s in ("safety","capacity")])
    if reuse(out,resume):
        pressure(cfg,resume)
        return
    jobs=[(f'{s["name"]}-{n}-{a}',s,n,a,1020,False) for s in cfg["scenarios"] for n in range(103001,103011) for a in cfg["arms"]]
    rows=batch(out,cfg,jobs,resume)
    result=gate(rows)
    write_json(out/"gate_recovery.json",result)
    complete(out,dict(tasks=len(rows),**result))
    pressure(cfg,resume)


def pressure(cfg,resume):
    out=run_dir("pressure",cfg,["control","traffic","runs"],[directory("admission")/"completion.json"])
    if reuse(out,resume):
        return
    jobs=[]
    for group in ("long","local","limited"):
        case=dict(cfg["scenarios"][0])
        if group=="limited":
            case["supply"]=1200
        jobs.extend((f"{group}-{n}-{arm}",case,n,arm,1200 if group=="long" else 1020,group=="local")
                    for n in range(106001,106011) for arm in ("A1","AP"))
    rows=batch(out,cfg,jobs,resume)
    complete(out,dict(tasks=len(rows),unsafe=sum(r["unsafe"] for r in rows)))
