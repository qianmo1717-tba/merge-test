"""Raw physical verification and grouped estimates independent of gate decisions."""
import pandas as pd
from collections import Counter,defaultdict
from statistics import mean,median
from round12_common import *
from round12_runs import metrics
from merge_exp.belief import angle_prior,posterior,yield_probability
from round12_control import periodic


def trajectory(raw,path,item):
    a=np.fromfile(path.with_suffix(".bin"),dtype="<f8").reshape(-1,6)
    assert len(a)==item["samples"] and np.isfinite(a).all()
    trips=raw["records"]
    assert len(trips)==len(set(r["id"] for r in trips))
    assert [r["id"] for r in trips]==[r["id"] for r in raw["schedule"]]
    result=dict(task=item["task"],seed=raw["seed"],arm=raw["arm"],scene=raw["scene"]["name"],source=item["file"],collision_steps=0,gap_steps=0,wrong=0,unsafe=item["unsafe"],first=raw["events"][:1])
    if len(a)==0:
        return result
    ticks,nums,s,v,acc,d=a.T
    ids=nums.astype(int)
    isr=np.array([r["source"]=="R" for r in trips])
    assert np.all(ticks[1:]>=ticks[:-1]) and min(v)>=-1e-7
    ramp=d< -1e-7
    result["bounds"]=int(((s+2.4>550+1e-7)&ramp).sum())
    result["unchecked"]=raw["counts"].get("no_safe_step",0)
    for mask,lane in ((d>=-1.8,"main"),(ramp,"ramp")):
        indices=np.flatnonzero(mask)
        if not len(indices):
            continue
        if lane=="main" and (mask&ramp).any():
            indices=indices[np.lexsort((-s[indices],ticks[indices]))]
        same=ticks[indices[1:]]==ticks[indices[:-1]]
        lead=indices[:-1][same]
        tail=indices[1:][same]
        gap=s[lead]-s[tail]-4.8
        margin=gap-2-.8*v[tail]-np.maximum(0,v[tail]**2-v[lead]**2)/8
        result["collision_steps"]+=int((gap<0).sum())
        result["gap_steps"]+=int((margin< -1e-7).sum())
        flags=isr[ids[tail]]*2+isr[ids[lead]]
        for j,category in enumerate(("MM","MR","RM","RR")):
            selected=flags==j
            if selected.any():
                col=lane+"_"+category
                result[col+"_min"]=float(margin[selected].min())
                bad=selected&(margin< -1e-7)
                result[col+"_steps"]=int(bad.sum())
                if bad.any():
                    first=np.flatnonzero(bad)[0]
                    result[col+"_first"]=[int(ticks[tail[first]]),trips[ids[tail[first]]]["id"],trips[ids[lead[first]]]["id"]]
                    pairs=set(zip(ticks[tail[bad]],ids[tail[bad]],ids[lead[bad]]))
                    result[col+"_episodes"]=sum((t-1,i,k) not in pairs for t,i,k in pairs)
        if lane=="main":
            for sub,other,k in ((lead,tail,1),(tail,lead,0)):
                check=np.flatnonzero(ramp[sub])
                for h in check:
                    r=trips[ids[sub[h]]]
                    result["wrong"]+=int(r["pair"][k]!=trips[ids[other[h]]]["id"])
    # By vehicle, recover admissions, physical handoffs, crossing interpolants and all saved 0.1s steps.
    order=np.argsort(ids,kind="stable")
    sizes=np.bincount(ids,minlength=len(trips))
    offset=0
    for tick,car,ego,label,prob,draw,*_ in raw["response_history"]:
        assert label.removeprefix("forced_")==("Y" if draw<prob else "K")
    observed={(tick,car,ego):label for tick,car,ego,label,*_ in raw["response_history"]}
    assert len(observed)==len(raw["response_history"])
    for r,size in zip(trips,sizes):
        if not size:
            assert r["admitted"] is None
            continue
        ix=order[offset:offset+size]
        offset+=size
        assert ticks[ix[0]]==round(r["admitted"]*10)
        assert ticks[ix[-1]]-ticks[ix[0]]+1==size
        assert np.all(np.diff(ticks[ix])==1)
        loc=s[ix]
        hit=np.flatnonzero(loc>=800)
        if len(hit):
            j=hit[0]
            assert j>0
            at=.1*(ticks[ix[j-1]]+(800-loc[j-1])/(loc[j]-loc[j-1]))
            assert abs(at-r["crossing"])<1e-6
        elif r["crossing"] is not None:
            assert r["crossing"]>=raw["stop"]-.10001
        if r["source"]=="R":
            if r.get("response"):
                h=r["evidence_tick"]
                assert observed[h,r["pair"][1],r["id"]]==r["response"]
                assert 0<=round(r["start"]*10)-h<30
            if r["merged"] is not None:
                end=round(r["merged"]*10)
                assert end-round(r["start"]*10)==30
                if end<=ticks[ix[-1]]:
                    assert ticks[ix[np.flatnonzero(~ramp[ix])[0]]]==end
    if not item["unsafe"] and not result["bounds"]:
        assert not result["gap_steps"] and not result["collision_steps"],result
    return result


def independent(raw,info):
    cars=raw["records"]
    r=[x for x in cars if x["source"]=="R"]
    m=[x for x in cars if x["source"]=="M"]
    for group,k in ((r,"ramp"),(m,"main")):
        assert len({x["id"] for x in group if inside(x["crossing"])})==info[k]
    assert info["flow"]==6*(info["ramp"]+info["main"])
    assert sum(inside(x["scheduled"]) and inside(x["crossing"]) for x in r)==info["chain"]==info["chain5"]
    heads=[min(300,(x["merged"] or 1020)-x["head"]) for x in r if inside(x["head"])]
    assert (mean(heads) if heads else None)==info["head300"]
    complete=[v for v in m if inside(v["scheduled"])]
    if complete and all(v["crossing"] for v in complete):
        assert abs(mean(v["crossing"]-v["admitted"] for v in complete)-info["main_time"])<1e-7
    triple=natural=0
    for i,x in enumerate(r[2:],2):
        y,z=r[i-2:i]
        if inside(x["head"]) and inside(y["merged"]) and inside(z["merged"]) and x["scheduled"]<z["merged"]:
            assert x["admitted"]<=x["head"] and y["merged"]<=z["start"]<z["merged"]<=x["head"]
            triple+=1
            natural+=int(all(v.get("response")=="K" and "evidence_tick" in v for v in (y,z)))
    assert (triple,natural)==(info["relay"],info["double_k"])
    for t in range(60,int(raw["stop"])+1,60):
        for batch in ("pre_window","window","continued"):
            known=[x for x in r if x["scheduled"]<t and cohort(x["scheduled"])==batch]
            queue=Counter()
            for x in known:
                for k in ("admitted","merged","crossing"):
                    if x[k] is None or x[k]>=t:
                        queue[k]+=1
                        break
                else:
                    queue["passed"]+=1
            assert len(known)==sum(queue.values())
            yield dict(task=info["task"],cohort=batch,t=t,scheduled=len(known),outside=queue["admitted"],
                       pending_tick=sum(t-.1+1e-9<r["scheduled"]<t for r in known),
                       internal=queue["merged"],merged_uncrossed=queue["crossing"],crossed=queue["passed"])


def recover(frame,arm):
    requirements=[]
    for scene in ("near_high","low_high"):
        g=frame[frame.scene==scene]
        x,y=[g[g.arm==label].set_index("seed").sort_index() for label in (arm,"W10_A1")]
        assert x.index.equals(y.index) and len(x)==10
        diff=x.head300.astype(float)-y.head300.astype(float)
        strict=(y.chain5>0).sum()<5 or scene=="near_high"
        gain=(x[["ramp","chain5"]].sum()-y[["ramp","chain5"]].sum())
        valid=(gain>0).all() and diff.count()==10 and diff.median()<0 if strict else (gain>=0).all()
        if scene=="near_high":
            valid=valid and (x.relay>0).sum()>=2 and x.double_k.sum()>=1
        requirements.append(valid and (x.chain5>0).sum()>=5)
    return bool(all(requirements) and frame.unsafe.sum()==0)


def joint_bounds(differences,safe):
    x=np.asarray(differences,dtype=float)
    if not len(x) or not np.isfinite(x).all():
        return dict(passed=False,status="missing")
    indices=np.random.default_rng(9142).integers(0,len(x),size=(10000,len(x)))
    sampled=x[indices].mean(1)
    intervals=np.quantile(sampled,[.025,.975],axis=0)
    bounds=np.quantile(sampled,[.05/3,1-.05/3],axis=0)
    passed=len(x)==30 and safe and bounds[0,0]>0 and bounds[0,1]>=0 and bounds[1,2]<=0
    return dict(n=len(x),mean=x.mean(0).tolist(),interval=intervals.tolist(),bounds=bounds.tolist(),passed=bool(passed))


def pairs(frame):
    results=[]
    confirmation=None
    for (stage,scene),g in frame.groupby(["stage","condition"]):
        controls=[("TRACK_A1","W10_A1"),("TRACK_A2","TRACK_A1"),("TRACK_AP","TRACK_SINGLE"),("TRACK_AF","TRACK_A1"),("TRACK_AP","TRACK_AF"),
                  ("TRACK_AP","W10_AP"),("W10_AP","W10_A1"),("FULL_AP","TRACK_AP"),("FULL_AP","W10_A1")]
        if stage=="continuous":
            controls=[("FULL",c) for c in g.arm.unique() if c!="FULL"]
        if stage=="confirm":
            controls=[("FULL_AP","P3_AP")]
        for arm,ref in controls:
            if arm not in set(g.arm) or ref not in set(g.arm):
                continue
            x,y=[g[g.arm==k].set_index("seed").sort_index() for k in (arm,ref)]
            assert x.index.equals(y.index)
            cols=["main","ramp","flow","chain","chain5","main_time","main_wait","main_booking_cross","restricted",
                  "relay","head300","q_area","external720","pending720","initial_head","occupied","launch",
                  "follower_hard_braking_steps","deadline","unsafe","new_entry","follow_chain","merges"]
            d=x[cols].astype(float)-y[cols].astype(float)
            assert (d.flow==6*(d.main+d.ramp)).all()
            for k in cols:
                results.append(dict(stage=stage,scene=scene,contrast=arm+"-"+ref,metric=k,
                    complete=int(d[k].count()),per_seed=d[k].to_dict(),**ci(d[k])))
            if stage=="confirm":
                confirmation=joint_bounds(d[["flow","main","main_time"]],not g.unsafe.sum())
    return results,confirmation



def event_pairs(groups):
    rows=[]
    for seed,arms in groups.items():
        for k in ("BASE","OPEN","FROZEN","POST","CVAE","FROZEN_CVAE","LEGACY_COST"):
            x,y=arms["BRANCH"],arms[k]
            xr,yr=x["records"][0],y["records"][0]
            def signature(raw):
                return [(b["tick"],b["pair"],b["target"]) for b in raw["branches"] if b.get("chosen")]
            def success(raw):
                return int(raw["records"][0]["merged"] is not None and not raw["events"] and not raw["counts"].get("no_safe_step"))
            first=next((a[0] for a,b in zip(x["decisions"],y["decisions"]) if abs(a[2]-b[2])>1e-7),None)
            rows.append(dict(seed=seed,kind=x["task"].split("-")[0],contrast="BRANCH-"+k,
                        choice=signature(x)!=signature(y),command=first is not None,first=first,
                        start=(xr["start"],xr.get("pair"))!=(yr["start"],yr.get("pair")),
                        complete=success(x)-success(y),cross=int(bool(xr["crossing"]))-int(bool(yr["crossing"])),
                        branch=success(x),other=success(y)))
    return rows


def verify_all(cfg):
    import round12 as scheduler
    computed={}
    stages={}
    statuses=[]
    ledger=[]
    safety=[]
    from round11_diagnostics import first_cut
    active=[]
    traffic=[]
    vehicles=[]
    queues=[]
    relays=[]
    events=defaultdict(dict)
    calls=[]
    branches=Writer("branch_paths","kind tick ego pair target p_y prior qk qy D change residual weights invalid union coarse q4 support gap threshold fixed_flip theta split chosen actions shared branch proposed_p command actual_pair prefix menus trajectories")
    releases=Writer("release_intervals","tick lead follower slots intervals normal reference actual_head actual_speed error_s reason head_to_start")
    windows=Writer("window_trace","tick ego actual_s actual_v room command reason pair due at s v lower upper vlo vhi target launch conditional legacy valid branch_key")
    timeout=[]
    post=[]
    timers=[]
    main=[]
    failure_rows=[]
    order=["audit","smoke","replay","data","a","safety","develop","paired-release","opportunity","switch","event","fixed","micro","freeze","recovery","stress","continuous","confirm"]
    totals=[120,12,572,13500,6000,361,180,20,300,30,1440,180,60,1,140,90,140,120]
    for stage,planned in zip(order,totals):
        info=scheduler.summary(stage)
        if not info:
            statuses.append(dict(stage=stage,planned=planned,completed=0,failed=0,skipped=planned,pending=0,
                                 reason=scheduler.reason(stage) if stage in scheduler.DEPEND else "dependency"))
            continue
        folder=directory(stage)
        print("verify",stage,flush=True)
        receipt=read_json(folder/"completion.json")
        for f,h in receipt["files"].items():
            assert fingerprint(folder/f)==h,(stage,f)
        versions=read_json(folder/"manifest.json")
        for name,h in versions["sources"].items():
            assert fingerprint(ROOT/"tools"/name)==h,name
        for path,h in versions["inputs"].items():
            assert fingerprint(Path(path))==h,path
        stages[stage]=dict(folder=folder.name,sha256=fingerprint(folder/"completion.json"),summary=info)
        n=info.get("tasks",info.get("rebuilt",info.get("events",info.get("holdout",1))))
        assert n==planned,(stage,n,planned)
        statuses.append(dict(stage=stage,planned=n,completed=n,failed=0,skipped=0,pending=0,reason=""))
        ledger.append(dict(stage=stage,task="receipt",source=str((folder/"completion.json").relative_to(ROOT)),
                           sha256=fingerprint(folder/"completion.json")))
        assert versions["configuration"]==cfg or digest(versions["configuration"])==digest(cfg)
        if not (folder/"run_ledger.csv").exists():
            continue
        hashes={}
        entries=csv_rows(folder/"run_ledger.csv")
        assert len(entries)==n
        for item in entries:
            path=folder/item["file"]
            task=item["task"]
            ledger.append(dict(stage=stage,source=path.relative_to(ROOT).as_posix(),**item))
            raw=unpack(path)
            assert fingerprint(path)==item["sha256"]
            if stage!="micro":
                assert fingerprint(path.with_suffix(".bin"))==item["physical_sha"]
            if stage=="micro":
                if raw.get("results"):
                    row=raw["summary"]
                    assert len({digest(t["raw"]["schedule"]) for t in raw["results"]})==1
                    for slot,rule in enumerate(("legacy","local")):
                        assert row[f"h{slot}"]==min(range(len(raw["options"])),key=lambda k:raw["options"][k][rule])
                    for trial in raw["results"]:
                        trips={r["id"]:r for r in trial["raw"]["records"]}
                        ids=sorted(k for k,r in trips.items() if r["source"]=="R" and row["t"]<=(r["crossing"] or 1e9)<=row["t"]+65)
                        assert ids==trial["ids"]
                        t=row["t"]
                        merge=trips[row["ego"]]["merged"]
                        assert bool(trial["safe"] and row["ego"] in ids and merge<=t+18 and merge<=(trips[row["waiting"]]["admitted" if row["arm"]=="TRACK_A1" else "head"] or 1e9)<=t+25)==trial["goal"]
                continue
            assert digest(raw["schedule"])==item["schedule"]
            if stage not in ("safety","smoke"):
                key=task.rsplit("-",1)[0]+("-background" if item["arm"]=="background" else "")
                assert hashes.setdefault(key,item["schedule"])==item["schedule"]
                if stage in ("recovery","stress"):
                    expected=read_json(directory("freeze")/"registered.json")[stage]["hashes"][key]
                    assert expected==item["schedule"]
            item["unsafe"]=int(item["unsafe"])
            item["samples"]=int(item["samples"])
            checked=trajectory(raw,path,item)
            safety.append(dict(stage=stage,**checked))
            tags=dict(stage=stage,task=task,arm=item["arm"],seed=int(item["seed"]))
            tags.update(source=path.relative_to(ROOT).as_posix(),scene=raw["scene"]["name"])
            lookup={x["id"]:x for x in raw["records"]}
            for t,l,f,slots,valid,normal,ref in raw["releases"]:
                trip=lookup[f]
                head=trip["head"]
                releases.append(dict(**tags,tick=t,lead=l,follower=f,slots=slots,intervals=valid,normal=normal,reference=ref,
                    actual_head=head,actual_speed=trip.get("head_speed"),
                    error_s=(head-min(slots,key=lambda x:abs(x*.1-head))*.1) if slots and head else None,
                    reason="projected" if ref is not None else "empty" if slots else "no_release",
                    head_to_start=trip["start"]-head if trip["start"] is not None else None))
            for w in raw["windows"]:
                windows.append(dict(**tags,**w))
            commands=raw["decisions"]
            assert all(x[0]%2==0 for x in commands)
            calls.append(dict(**tags,**{**raw["counts"],**raw["calls"]},responses=len(raw["response_history"]),
                              real_y=sum(x[3]=="Y" for x in raw["response_history"])))
            times=[x[-1] for x in commands]
            timers.append(dict(**tags,n=len(times),p50=raw["runtime"][0] if times else None,
                p95=raw["runtime"][1] if times else None,p99=raw["runtime"][2] if times else None,
                maximum=max(times,default=None),late=sum(t>200 for t in times),
                fallback=sum(x[3]=="deadline" for x in commands)))
            last={}
            for record in raw["branches"]:
                if record["kind"]=="actual":
                    assert abs(sum(record["after"])-1)<1e-8 and abs(sum(record["before"])-1)<1e-8
                    assert record["start"]>=last.get(record["rear"],0)
                    last[record["rear"]]=record["tick"]
                    post.append(dict(**tags,**record))
                elif record["kind"]=="timeout":
                    timeout.append(dict(**tags,**record))
                else:
                    verify_forecast(record)
                    assert abs(sum(record["weights"])-1)<1e-8
                    branches.append(dict(**tags,**record))
            if stage=="event":
                events[raw["seed"]][raw["arm"]]={**{k:raw[k] for k in ("records","task","events","counts","decisions")},
                    "branches":[dict(tick=m["tick"],pair=m["pair"],target=m["target"],chosen=True) for m in raw["branches"] if m.get("chosen")]}
            if stage in ("smoke","safety","event"):
                continue
            if stage in ("develop","recovery") and raw["mode"] in ("FULL","TRACK"):
                active.extend(dict(stage=stage,**v) for v in first_cut(raw,path))
            info,_,relay=metrics(raw)
            queues.extend(dict(stage=stage,**x) for x in independent(raw,info))
            relays.extend(dict(stage=stage,**x) for x in relay)
            group=[x for x in raw["records"] if x["source"]=="M" and inside(x["scheduled"])]
            info.update(stage=stage,condition=task.split("-")[0],
                        main_booking_cross=mean(x["crossing"]-x["scheduled"] for x in group) if group and not info["main_censored"] else None,
                        restricted=mean(min(1020,x["crossing"] or 1020)-x["scheduled"] for x in group) if group else None)
            traffic.append(info)
            main.extend(dict(**tags,**v) for v in group)
            vehicles.extend(dict(**tags,cohort=cohort(v["scheduled"]),**v) for v in raw["records"])
            stopped=next((x for x in raw["records"] if x["source"]=="R" and x["head"] is not None and x["head"]<720 and (x["merged"] or 1e6)>=720),None)
            if stopped:
                windows=[w for w in raw["windows"] if w["ego"]==stopped["id"]]
                first=next((x for x in windows if "due" in x),{})
                loss=next((x for x in windows if x["reason"] not in ("wait","track","valid","approach")),{})
                failure_rows.append(dict(**tags,blocker=stopped["id"],head=stopped["head"],old=stopped["scheduled"]<120,
                    first_control=stopped["head"],unique_targets=len({(tuple(v["pair"]),v["due"]) for v in windows if "pair" in v}),
                    first_window=first,first_loss=loss,expires=first.get("due"),final=windows[-1:]))

    for w in (windows,releases,branches):
        w.close()
    trace=verify_ab()
    opp=verify_opp() if "opportunity" in stages else {}
    if "opportunity" in stages:
        for item in csv_rows(directory("opportunity")/"capture_ledger.csv"):
            ledger.append(dict(stage="opportunity",**item))
    frame=pd.DataFrame(traffic)
    estimates,final=pairs(frame) if len(frame) else ([],None)
    if "recovery" in stages:
        recorded=stages["recovery"]["summary"]
        for arm in ("FULL_AP","TRACK_AP"):
            independent_pass=recover(frame[frame.stage=="recovery"],arm)
            assert independent_pass==recorded[arm]["passed"]
            computed[arm]=recorded[arm]
    if "confirm" in stages:
        assert final is not None
    computed["confirmation"]=final or dict(status="not_started")
    computed["continuous"]=stages.get("continuous",dict(status="not_started"))
    computed["safety"]=stages["safety"]["summary"]
    computed["historical"]="same trajectory unknown"
    computed["wrong_order"]=sum(r["wrong"] for r in safety)
    contrasts=event_pairs(events)
    for label,g in pd.DataFrame(contrasts).groupby("contrast") if contrasts else ():
        for col in ("complete","cross"):
            estimates.append(dict(stage="event",scene="all",contrast=label,metric=col,complete=len(g),**ci(g[col])))
    for name,rows in dict(task_status=statuses,run_ledger=ledger,safety_audit=safety,policy_calls=calls,runtime=timers,
                           seed_metrics=traffic,vehicle_funnel=vehicles,queue_balance=queues,relay_trace=relays,
                           timeouts=timeout,online_evidence=post,event_pairs=contrasts,matched_main_ids=main,
                           paired_summary=estimates,constraint_trace=active,blocked_heads=failure_rows).items():
        if rows:
            write_csv(REVIEW/(name+".csv"),rows)
    for stage,files in dict(replay=["candidate_replay"],audit=["first_divergence","historical_constraints"],
                            a=["posterior_trace","predictor_factorial","predictor_means","action_scores","calibration","false_y"],
                            opportunity=["opportunity_identity","reference_windows","window_matches","snapshots"],
                            fixed=["fixed_menu","response_scan","initial_conditions"],micro=["service_pairs"],switch=["switch13"]).items():
        if stage in stages:
            for name in files:
                atomic(REVIEW/(("model_factorial" if name=="predictor_factorial" else name)+".csv"),(directory(stage)/(name+".csv")).read_bytes())
    if not relays:
        atomic(REVIEW/"relay_trace.csv",b"stage,task,first,second,third,merge1,merge2,booked,entered,head,k1,k2,natural\n")
    if "paired-release" in stages:
        atomic(REVIEW/"paired_release.csv",(directory("paired-release")/"paired_release.csv").read_bytes())
    write_json(REVIEW/"gates.json",computed)
    write_json(REVIEW/"registry.json",dict(created=now(),stages=stages,config=cfg,
        sources={f.name:fingerprint(f) for f in (ROOT/"tools").glob("round12*.py")}))
    write_json(REVIEW/"verification.json",dict(status="pass",physical=len(safety),posterior=trace,observations=len(post),
        opportunity=opp,forecasts=branches.count,event_pairs=len(contrasts),differences=0,traffic=len(traffic),wrong_order=computed["wrong_order"],
        sums={k:sum(x[k] for x in statuses) for k in ("planned","completed","skipped","failed","pending")}))
    print("verified",len(ledger),"records",flush=True)



def verify_ab():
    folder=directory("a")
    df=pd.read_csv(folder/"posterior_trace.csv")
    assert len(df)==36000 and abs(df.normalized-1).max()<1e-9
    angles,prior=angle_prior(1.)
    beta={r["seed"]:r["fit"]["beta"] for r in read_json(directory("data")/"model_manifest.json")["seeds"]}
    state={}
    for r in df.itertuples():
        key=r.split,r.driver,r.init,r.model
        before=state.get(key,prior)
        assert abs(before@angles-r.prior_mean)<1e-7
        prob=yield_probability(r.delta,r.gain,angles,beta[r.init],(r.mask!="Y",r.mask!="K"))
        assert abs(before@prob-r.online)<1e-7
        state[key]=posterior(before,prob,np.array([r.log_k,r.log_y]))
        assert abs(state[key]@angles-r.posterior_mean)<1e-7
    scores=pd.read_csv(folder/"trajectory_scores.csv")
    paired=pd.read_csv(folder/"predictor_factorial.csv")
    for split,group in scores.groupby("split"):
        s=group.groupby(["model","driver"]).mean(numeric_only=True)
        g=s.loc["gmm"]
        c=s.loc["cvae"]
        for metric,contrast,values in (("obs_nll","cvae-gmm",c.obs_nll-g.obs_nll),
                                     ("brier","online-frozen",g.brier_online-g.brier_frozen)):
            row=paired[(paired.split==split)&(paired.metric==metric)&(paired.contrast==contrast)].iloc[0]
            assert np.isclose(row.estimate,values.mean(),atol=1e-10)
    return len(df)



class Writer:
    def __init__(self,name,cols):
        self.handle=(REVIEW/(name+".csv")).open("w",newline="",encoding="utf8")
        self.writer=csv.DictWriter(self.handle,fieldnames="stage task seed arm scene source".split()+cols.split(),extrasaction="ignore")
        self.writer.writeheader()
        self.count=0
    def append(self,row):
        self.writer.writerow(row)
        self.count+=1
    def close(self):
        self.handle.close()


def verify_forecast(m):
    if m["support"]=="both":
        d=m["qy"]-m["qk"]
        p=m["p_y"]
        assert abs(m["gap"]-m["qk"]-p*d)<1e-10
        assert abs(m["change"]-(p-m["prior"])*d)<1e-10
        assert abs(m["change"])<=abs(p-m["prior"])+1e-10
    if m.get("branch") and m.get("shared"):
        assert tuple(np.round(m["branch"],9))>=tuple(np.round(m["shared"],9))
    assert abs(sum(m["weights"])-1)<1e-8


def verify_opp():
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import maximum_bipartite_matching
    folder=directory("opportunity")
    total=identities=checks=missing=0
    for path in (folder/"states").glob("*.gz"):
        total+=1
        d=unpack(path)
        missing+=int("missing" in d["tags"])
        for m in d["identities"]:
            verify_forecast(m)
            identities+=1
        for r in d["matches"]:
            ref=d["windows"]
            test=next(x["pool"] for x in d["forks"] if x["mode"]==r["mode"] and x["budget"]==r["budget"])
            assert len(ref)==r["references"] and len(test)==r["nominees"]
            mat=np.zeros((len(ref),len(test)),int)
            for i,a in enumerate(ref):
                for j,b in enumerate(test):
                    mat[i,j]=int(a["pair"]==b["pair"] and a["lo"]<=b["hi"] and b["lo"]<=a["hi"] and abs(a["v"]-b["v"])<=r["limit"])
            count=(maximum_bipartite_matching(csr_matrix(mat))>=0).sum() if mat.size else 0
            assert count==r["hits"]==len(r["edges"]) and all(mat[i,j] for i,j in r["edges"])
            assert all(len({e[k] for e in r["edges"]})==count for k in (0,1))
            checks+=1
    assert total==300
    return dict(snapshots=total,missing=missing,identities=identities,matches=checks)
