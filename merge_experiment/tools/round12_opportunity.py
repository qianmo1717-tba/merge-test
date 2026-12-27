"""Common-state opportunity experiment. No clairvoyant samples reach the policy."""
from copy import deepcopy
from scipy.optimize import linear_sum_assignment
from round12_runs import *
from round12_control import Controller,nominate,moving_pairs,ordered
from round12_replay import snapshots,restore,latest
from round12_policy import Policy
from merge_exp.driver import Road,Vehicle,ObservableState


def match(ref,online,limit):
    if not ref or not online:
        return []
    cost=np.full((len(ref),len(online)),1e9)
    for i,x in enumerate(ref):
        for j,y in enumerate(online):
            diff=abs(x["v"]-y["v"])
            if x["pair"]==y["pair"] and max(x["lo"],y["lo"])<=min(x["hi"],y["hi"]) and diff<=limit:
                cost[i,j]=100*abs(x["due"]-y["due"])+diff+1e-7*(i+1)*(j+1)
    return [(int(i),int(j)) for i,j in zip(*linear_sum_assignment(cost)) if cost[i,j]<1e9]


def windows(pool):
    result=[]
    for c in sorted(pool,key=lambda x:(x["pair"],x["target"],x["due"])):
        last=result[-1] if result else {}
        if last and (c["pair"],c["target"])==(last["pair"],last["target"]) and c["due"]<=last["hi"]+2:
            last["hi"]=c["due"]
        else:
            result.append(dict(c,lo=c["due"],hi=c["due"]))
    return result


class AuditController(Controller):
    fixed=False
    def decide(self,view,started,budget=.2):
        return super().decide(view,started,1e6 if self.fixed else budget)
    def plan(self,view):
        if self.fixed:
            self.deadline=float("inf")
        ret=super().plan(view)
        if not hasattr(self,"first"):
            self.first=deepcopy(self.menu)
            self.trace.append(dict(menu=self.first,tick=view.tick))
        return ret


def prefix_history(raw,arr,tick,policy):
    def project(k):
        i,j=np.searchsorted(arr[:,0],[k,k+1])
        main=[]
        ramp=[]
        for _,idx,s,v,a,d in arr[i:j]:
            rec=raw["records"][int(idx)]
            (ramp if d<0 else main).append(Vehicle(rec["id"],rec["source"],s,v,a,d))
        if ramp:
            return ObservableState(k,Road(),ramp[0],tuple(main))
    # Reuse observations from the shared reference only up to this tick.
    for k in range(max(0,tick-150),tick,10):
        past=project(k)
        current=project(k+10)
        if past and current and past.ego.id==current.ego.id:
            g=next((v for v in moving_pairs(past).values() if ordered(past,v)),None)
            if not g:
                continue
            j=next((x[2] for x in raw["decisions"] if x[0]==k),0.)
            pred=policy.prediction(past,g,past.ego.a+.2*j)
            if pred:
                ctx,ref,p,_=pred
                policy.pending=(k,ctx,ref,p,policy.distribution(ctx,k),None)
                policy.update(current)


def trial(cfg,raw,arr,kind,tick,split,sha):
    seed=raw["seed"]
    tags=dict(stage="opportunity",split=split,scene=raw["scene"]["name"],seed=seed,state=kind,tick=tick,source=sha)
    out=dict(tags=tags,identities=[],reference=[],matches=[],forks=[],history=[])
    if tick is None:
        tags["missing"]="unreached"
        return out
    state=restore(raw,arr,tick)
    ego=state[3][0]
    tags["ego"]=ego.id
    view=ObservableState(tick,Road(),ego,tuple(state[2]))
    pairs=moving_pairs(view)
    current=next((g.key for g in pairs.values() if ordered(view,g)),None)
    pol=Policy("FULL",seed)
    prefix_history(raw,arr,tick,pol)
    out["history"]=pol.logs
    pol.prepare(view,pairs,float("inf"),64,True)
    identities=[x[0] for x in pol.pool.values()]
    out["identities"]=identities
    tags["base_d"]=next((r["D"] for r in identities if r["pair"]==current and r["target"]==0),None)
    for u in (0.,1.5,-1.5):
        rows=[m for m in identities if m["target"]==u and m["support"]=="both"]
        if rows:
            flip=max(rows,key=lambda r:r["gap"])["pair"]!=max(rows,key=lambda r:r["frozen_gap"])["pair"]
            for m in rows:
                m["joint_flip"]=flip
    def replay(ctrl,arm,stop):
        result=simulate(cfg,raw["scene"],seed,arm,initial=(*state[:-1],ctrl),stop=min(1020,stop))
        trip=next(x for x in result["records"] if x["id"]==ego.id)
        ok=not bad(result) and not result["counts"].get("no_certified_continuation")
        return dict(trip=trip,safe=ok,events=result["events"],commands=result["decisions"],trace=result["windows"],
                    hard=result["counts"].get("main_hard_braking_steps",0),
                    next_head=next((v["head"] for v in result["records"] if v["head"] and v["head"]>tick*.1),None),
                    physical=digest_bytes(result["physics"]))
    candidates=nominate(view,pairs.values(),True)
    verified=[]
    for c in candidates:
        ctrl=Controller("TRACK",seed)
        ctrl.reset(ego.id)
        ctrl.goal=deepcopy(c)
        run=replay(ctrl,"TRACK_AP",c["due"]*.1+3.3)
        trip=run["trip"]
        valid=bool(run["safe"] and trip["merged"] and trip["pair"]==c["pair"] and round(10*trip["start"])==c["due"])
        out["reference"].append(dict(**c,verified=valid,latest=latest(ego,c["due"],tick,c["s"],c["v"]),**run))
        if valid:
            verified.append(c)
    ref=windows(verified)
    out["windows"]=ref
    for mode in ("FULL","POST"):
        for budget in ("fixed","clock"):
            ctrl=AuditController(mode,seed)
            ctrl.reset(ego.id)
            ctrl.policy.belief=deepcopy(pol.belief)
            ctrl.fixed=budget=="fixed"
            run=replay(ctrl,mode+"_AP",tick*.1+30)
            pool=windows(run["trace"][0]["menu"])
            out["forks"].append(dict(mode=mode,budget=budget,pool=pool,decision=run["commands"][0][2],**run))
            trip=run["trip"]
            def sent(c):
                return bool(trip["merged"] and run["safe"] and c["pair"]==trip["pair"] and c["lo"]<=round(trip["start"]*10)<=c["hi"])
            for limit in cfg["search"]["match_mps"]:
                edges=match(ref,pool,limit)
                natural=[i for i,r in enumerate(ref) if any(m["pair"]==r["pair"] and m["target"]==0 and (m["qk"] or 0)>0 for m in identities)]
                out["matches"].append(dict(mode=mode,budget=budget,limit=limit,references=len(ref),nominees=len(pool),
                    hits=len(edges),edges=edges,executed=sum(sent(pool[j]) for i,j in edges),
                    delivered=sum(sent(c) for c in pool),extra=bool(run["safe"] and trip["merged"] and not any(map(sent,ref))),
                    natural=len(natural),missed_k=len(set(natural)-{i for i,j in edges}),start=trip["start"],
                    merged=trip["merged"],cross=trip["crossing"],command=run["commands"][0][2] if run["commands"] else None,
                    deadline=sum(c[3]=="deadline" for c in run["commands"]),hard=run["hard"],next_head=run["next_head"]))
    return out


def digest_bytes(data):
    return hashlib.sha256(data.tobytes()).hexdigest()


def opportunity(cfg,resume):
    out=location("opportunity",cfg,[Path(__file__),ROOT/"tools/round12_replay.py"])
    if reuse(out,resume):
        return
    models()
    allrows=[]
    ledger=[]
    for split in ("dev","test"):
        a,b=cfg["ranges"]["opportunity_"+split]
        if split=="test":
            a,b=read_json(REVIEW/"incident/registration.json")["opportunity_test"]
        for scene,seed in product(cfg["scenarios"],range(a,b+1)):
            task=scene["name"]+"-"+str(seed)
            raw,info=one(out,cfg,task,scene,seed,"TRACK_AP",resume=resume)
            ledger.append(info)
            arr=np.memmap((out/info["file"]).with_suffix(".bin"),dtype="<f8",mode="r").reshape(-1,6)
            times=snapshots(raw,arr)
            for kind in cfg["search"]["snapshots"]:
                path=out/"states"/(task+"-"+kind+".gz")
                lock=path.with_suffix(".sha256")
                if not (resume and path.exists() and lock.exists() and fingerprint(path)==lock.read_text()):
                    d=trial(cfg,raw,arr,kind,times[kind],split,info["sha256"])
                    pack(path,d)
                    atomic(lock,fingerprint(path).encode())
                allrows.append(unpack(path))
            print("opportunity",task,len(allrows),flush=True)
        if split=="dev":
            values=[abs(x["tags"]["base_d"]) for x in allrows if x["tags"].get("base_d") is not None]
            cuts=np.unique(np.quantile(values,cfg["search"]["strata_quantiles"])).tolist() if values else []
            write_json(out/"strata.json",dict(n=len(values),cuts=cuts,registered=now()))
    for d in allrows:
        x=d["tags"].get("base_d")
        d["tags"]["stratum"]="NA" if x is None else "negative" if x<0 else int(np.searchsorted(cuts,x))
    for name,key in (("opportunity_identity","identities"),("window_matches","matches"),("reference_windows","reference")):
        write_csv(out/(name+".csv"),[{**row,**d["tags"]} for d in allrows for row in d[key] or [{}]])
    write_csv(out/"snapshots.csv",[r["tags"] for r in allrows])
    write_csv(out/"capture_ledger.csv",ledger)
    complete(out,dict(tasks=len(allrows),valid=sum("missing" not in d["tags"] for d in allrows),
                      refs=sum(len(d.get("windows",[])) for d in allrows),cuts=cuts))

