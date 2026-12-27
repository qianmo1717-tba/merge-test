"""Rebuild event contrasts and continuous cohorts from hashed raw files."""
from collections import Counter,defaultdict
from statistics import mean,median
from itertools import combinations
import pandas as pd
from round10_common import *
from merge_exp.belief import angle_prior, posterior,yield_probability
from merge_exp.safety import sampled_stop
from merge_exp.driver import LENGTH

CONTRASTS=(("C2","C1"),("C3","C2"),("C4","C3"),("C4","C5"),("C6","C7"),("C6","C4"),("C7","C5"),("C4","C8"))
LINES=("audit","smoke","data","a","b","safety","capacity","windows","event","regression","admission","pressure","micro","physical","budget","background","continuous","confirm")


def summaries():
    data={}
    for name in LINES:
        try:
            loc=directory(name)
            doc=read_json(loc/"completion.json")
            data[name]=dict(version=loc.name,**doc["summary"])
        except FileNotFoundError:
            continue
    return data


def event_recheck(raw,reference,decisions,contrasts,safety,branches):
    first=raw[0]
    case={r["arm"]:r for r in raw}
    assert set(case)=={f"C{i}" for i in range(9)}
    for r in raw:
        assert r["initial"]==first["initial"] and r["seed"]==first["seed"]
        row=reference[r["seed"],r["arm"]]
        assert (row["completed"]=="True")==bool(r["safe"] and r["merge"] is not None)
        assert (row["crossed"]=="True")==bool(r["cross"] is not None)
        if not r["safe"]:
            ego=r["initial"][0]
            cert=sampled_stop(ego["s"],ego["v"],ego["a"],.1,.2,550-LENGTH/2,mode="emergency")
            overrun=next((x[0] for x in r["trace"] if x[3]<0 and x[1]+LENGTH/2>550),None)
            safety.append(dict(stage="event",task=f'{r["seed"]}-{r["arm"]}',kind=r["kind"],
                               initial_stop=cert.status,stop_margin=cert.margin,first_observed_overrun_tick=overrun,
                               initial=r["initial"],hazards=r["hazards"],counts=r["counts"]))
        last={}
        scored={}
        choices={}
        branch_cases=[]
        for d in r["decisions"]:
            if d["kind"]=="evidence":
                assert abs(sum(d["posterior"])-1)<1e-8
                assert d["tick"]>=last.get(d["rear"],0)+10
                last[d["rear"]]=d["tick"]
                assert int(np.digitize(d["log_ratio"],[-np.log(2),np.log(2)]))==d["bin"]
                selection=choices[(d["tick"]-10,d["rear"])]
                if selection.get("branches"):
                    selection["observed_bin"]=d["bin"]
                    selection["observed_advice"]=selection["branches"][d["bin"]]
            if d["kind"]=="candidate" and d.get("reason")=="scored":
                scored[(d["tick"],tuple(d["key"]),d["prefix"])]=d
                if d.get("branches"):
                    branch_cases.append(d)
            if d["kind"]=="chosen":
                selection=scored[(d["tick"],tuple(d["key"]),d["target"])]
                selection["chosen"]=True
                choices[(d["tick"],d["key"][1])]=selection
            if d.get("weights"):
                assert abs(sum(d["weights"])-1)<1e-8
            decisions.append(dict(seed=r["seed"],arm=r["arm"],scenario=r["kind"],**d))
        for d in branch_cases:
            active={a for a,w in zip(d["branches"],d["weights"]) if w>=1e-12 and a!="unobserved"}
            branches.append(dict(seed=r["seed"],arm=r["arm"],scenario=r["kind"],tick=d["tick"],key=d["key"],
                signal=d["prefix"],weights=d["weights"],options=d["branches"],differentiated=len(active)>1,
                chosen=bool(d.get("chosen")),observed_bin=d.get("observed_bin"),advice=d.get("observed_advice")))
    def keyset(r,kind):
        return [(d["tick"],d["key"],d.get("prefix",d.get("target"))) for d in r["decisions"]
                if d["kind"]==kind and d.get("reason","scored")=="scored"]
    for a,b in CONTRASTS:
        x,y=case[a],case[b]
        if a=="C2":
            assert [p for p in keyset(x,"candidate") if p[0]==0]==[p for p in keyset(y,"candidate") if p[0]==0]
        cmd=next((p[0] for p,q in zip(x["trace"],y["trace"]) if abs(p[4]-q[4])>1e-7),None)
        chosen=keyset(x,"chosen")!=keyset(y,"chosen")
        merged=lambda v:int(v["safe"] and v["merge"] is not None)
        contrasts.append(dict(seed=x["seed"],scenario=x["kind"],contrast=a+"-"+b,
             changed_pool=sorted(keyset(x,"candidate"))!=sorted(keyset(y,"candidate")),changed_choice=chosen,
             changed_order=keyset(x,"candidate")!=keyset(y,"candidate"),
             max_jerk_difference=max((abs(p[4]-q[4]) for p,q in zip(x["trace"],y["trace"])),default=0),
             first_command_tick=cmd,changed_command=cmd is not None,changed_launch=x["shifts"]!=y["shifts"],
             completion_delta=merged(x)-merged(y),crossing_delta=int(x["cross"] is not None)-int(y["cross"] is not None),
             restricted_delta=(x["merge"] or 38)-(y["merge"] or 38),braking_delta=x["hazards"].get("brake_steps",0)-y["hazards"].get("brake_steps",0)))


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


def continuous_recheck(raw,line,metrics,ledger_item,safety):
    r=metrics[ledger_item["task"]]
    all_trips={t["id"]:t for t in raw["records"]}
    assert len(all_trips)==len(raw["records"])==len(raw["schedule"])
    assert digest(raw["schedule"])==ledger_item["schedule"]
    for a in raw["schedule"]:
        assert all_trips[a["id"]]["scheduled"]==a["time"]
    ramp=[t for t in all_trips.values() if t["source"]=="R"]
    prev=0
    for t in ramp:
        if t["head"] is not None:
            assert prev is not None and prev<=t["head"]+1e-7 and t["admitted"]<=t["head"]
        if t["start"] is not None:
            assert t["head"] is not None and t["head"]<=t["start"]
            assert t["pair"][0]!=t["pair"][1] and not any(k.startswith("@") for k in t["pair"])
        prev=t["merged"]
    for k in ("admitted","head","merged"):
        z=[t[k] if t[k] is not None else 1e7 for t in ramp]
        assert z==sorted(z)
    cross=Counter(t["source"] for t in all_trips.values() if inside(t["crossing"]))
    complete=sum(all(inside(t[k]) for k in ("scheduled","admitted","start","merged","crossing")) for t in ramp)
    assert complete==int(r["chain"]) and cross["M"]==int(r["main"]) and cross["R"]==int(r["ramp"])
    assert int(r["flow"])==6*sum(cross.values())
    main=[t for t in all_trips.values() if t["source"]=="M" and inside(t["scheduled"])]
    censored=[t["id"] for t in main if t["crossing"] is None]
    assert len(censored)==int(r["main_censored"])
    if not censored:
        assert abs(mean(t["crossing"]-t["admitted"] for t in main)-float(r["main_time"]))<1e-8
    for t in range(0,raw["stop"],60):
        q=sum(t>v["scheduled"] and (v["admitted"] is None or v["admitted"]>=t) for v in ramp)
        p=sum(t>v["scheduled"]>t-.1+1e-9 for v in ramp)
        assert q==raw["balances"][t//60]["external"]+p
    if raw["events"] or raw["counts"].get("no_certified_continuation"):
        safety.append(dict(stage=line,task=r["task"],hazards=raw["events"],counts=raw["counts"]))
    return dict(r,stage=line)


def verify(cfg,resume,workers=2):
    REVIEW.mkdir(exist_ok=True,parents=True)
    data=summaries()
    if "pressure" in data:
        from round10_physical import physical
        physical(cfg,resume,workers)
        from round10_budget import budget
        budget(cfg,resume)
        from round10_background import background
        background(cfg,workers,resume)
        data=summaries()
        atomic(REVIEW/"all_neighbors.csv",(directory("physical")/"all_neighbors.csv").read_bytes())
    logs=[]
    faults=[]
    events=[]
    decisions=[]
    branches=[]
    traffic=[]
    service=[]
    registry=read_json(directory("audit")/"registry.json")
    registry["versions"]=data
    registry["review_sources"]={p.name:fingerprint(p) for p in (ROOT/"tools").glob("round10*.py")}
    write_json(REVIEW/"registry.json",registry)
    for name in data:
        loc=directory(name)
        for f,h in read_json(loc/"completion.json")["files"].items():
            assert fingerprint(loc/f)==h,(name,f)
        if not (loc/"run_ledger.csv").exists():
            continue
        ledger=csv_rows(loc/"run_ledger.csv")
        if name=="event":
            reference={(int(r["seed"]),r["arm"]):r for r in csv_rows(loc/"window_funnel.csv")}
        if name in ("admission","pressure","capacity"):
            metrics={r["task"]:r for r in csv_rows(loc/"seed_metrics.csv")}
            schedules=defaultdict(set)
        for item in ledger:
            path=loc/item["file"]
            assert fingerprint(path)==item["sha256"]
            raw=unpack(path)
            if name=="event":
                event_recheck(raw,reference,decisions,events,faults,branches)
            if name=="physical":
                a=raw["audit"]
                if a["first_deficits"] or a["wrong_order_steps"]:
                    faults.append(dict(stage=name,task=a["task"],kind="additional_all_neighbors",
                                  hazards=a["first_deficits"],wrong_order=a["first_wrong"],source=path.relative_to(ROOT).as_posix()))
            if name in ("admission","pressure","capacity"):
                row=continuous_recheck(raw,name,metrics,item,faults)
                from round10_recount import check_service
                service.append(check_service(raw,row))
                traffic.append(row)
                schedules[item["task"].rsplit("-",1)[0]].add(item["schedule"])
            if name=="micro":
                row=raw["summary"]
                if "results" in raw:
                    assert len({digest(r["raw"]["schedule"]) for r in raw["results"]})==1
                    assert row["h0"]==min(range(len(raw["target"]["menu"])),key=lambda i:raw["target"]["menu"][i]["legacy"])
                    assert row["h1"]==min(range(len(raw["target"]["menu"])),key=lambda i:raw["target"]["menu"][i]["local"])
                    for r in raw["results"]:
                        passed=[v["id"] for v in r["raw"]["records"] if v["source"]=="R" and v["crossing"] is not None and row["t"]<=v["crossing"]<=row["t"]+65]
                        assert passed==r["passed"]
                        trips={v["id"]:v for v in r["raw"]["records"]}
                        first=trips[row["ego"]]
                        release=trips[row["waiting"]]["admitted" if row["arm"]=="A1" else "head"] if row["waiting"] else None
                        assert release==r["release"]
                        goal=bool(r["safe"] and first["merged"]<=row["t"]+18 and first["id"] in passed and
                            (not row["waiting"] or (release is not None and first["merged"]-1e-8<=release<=row["t"]+25)))
                        assert r["goal"]==goal
                    left,right=[raw["results"][row[k]] for k in ("h0","h1")]
                    assert row["online_equal"]==bool(left["goal"] and right["goal"] and left["passed"]==right["passed"])
                    if row["delay"] is not None:
                        def elapsed(q):
                            return mean(t["crossing"]-t["admitted"] for t in q["raw"]["records"] if t["id"] in row["main_ids"])
                        assert abs(elapsed(right)-elapsed(left)-row["delay"])<1e-8
            logs.append(dict(stage=name,version=loc.name,status="completed",formal=name=="admission",
                             path=path.relative_to(ROOT).as_posix(),**item))
        if name in ("admission","pressure","capacity"):
            assert all(len(g)==1 for g in schedules.values())
        print("verified",name,len(ledger),flush=True)
    beliefs=verify_ab()
    from round10_recount import evaluate
    check=evaluate(data,service,traffic)
    write_csv(REVIEW/"run_ledger.csv",logs)
    write_csv(REVIEW/"event_pairs.csv",events)
    write_csv(REVIEW/"branch_paths.csv",branches)
    write_csv(REVIEW/"decision_trace.csv",decisions)
    write_csv(REVIEW/"safety_audit.csv",faults)
    write_csv(REVIEW/"seed_metrics.csv",traffic)
    pairs=[]
    if traffic:
        by_group=defaultdict(dict)
        for r in traffic:
            by_group[r["stage"],r["task"].rsplit("-",1)[0]][r["arm"]]=r
        for (line,task),g in by_group.items():
            for a,b in (("A2","A1"),("AF","A1"),("AF","A2"),("AP","AF"),("AP","A1")):
                if a not in g or b not in g:
                    continue
                row=dict(stage=line,scenario=task.rsplit("-",1)[0],seed=g[a]["seed"],contrast=a+"-"+b)
                for metric in ("ramp","main","flow","head300","new_entry","chain","pending720","external720","q_area","main_wait","main_time","merges"):
                    row[metric]=float(g[a][metric])-float(g[b][metric]) if g[a][metric] and g[b][metric] else None
                assert row["flow"]==6*(row["ramp"]+row["main"])
                pairs.append(row)
    write_csv(REVIEW/"traffic_pairs.csv",pairs)
    effects=[]
    for keys,group in pd.DataFrame(pairs).groupby(["stage","scenario","contrast"]) if pairs else ():
        for metric in ("ramp","main","flow","head300","chain","external720","pending720","q_area","main_time","new_entry","main_wait","merges"):
            effects.append(dict(stage=keys[0],scenario=keys[1],contrast=keys[2],metric=metric,pairs_complete=int(group[metric].count()),**ci(group[metric])))
    if events:
        for label,group in pd.DataFrame(events).groupby("contrast"):
            for m in ("completion_delta","crossing_delta","restricted_delta","braking_delta"):
                effects.append(dict(stage="event",scenario="all",contrast=label,metric=m,pairs_complete=int(group[m].count()),**ci(group[m])))
    write_csv(REVIEW/"paired_summary.csv",effects)
    for stage,files in (("event",["window_funnel"]),("micro",["service_pairs"]),("windows",["candidate_replay"]),
                        ("admission" if "admission" in data else "capacity",["vehicle_funnel","queue_balance","relay_trace","runtime"])):
        if stage in data:
            for f in files:
                atomic(REVIEW/(f+".csv"),(directory(stage)/(f+".csv")).read_bytes())
    verification=dict(status="pass",files=len(logs),event_pairs=len(events),traffic=len(traffic),updates=beliefs,
                      fault_tasks=len(faults),differences=0,independent_gate=check,
                      expanded_safety=data.get("physical"),background=data.get("background"),
                      limits=["historical_exact_replay unknown","partial finite-prefix recourse","no matched distinct micro choices",
                              "continuous and confirm gated by D1","whole-network clearance failed"],versions={k:v["version"] for k,v in data.items()})
    write_json(REVIEW/"verification.json",verification)
    print(verification,flush=True)


def incomplete_report(stages,failures):
    REVIEW.mkdir(parents=True,exist_ok=True)
    lines=["# 第十轮实验阶段记录","","本次运行尚未完成复算，当前结果仅供定位中断。","",
           "待检查阶段为 "+"、".join(failures)+"。","","## 已保存阶段",""]
    for name,info in stages.items():
        lines.append(f"- [{name}](../round10-{name}/{info['version']}/completion.json)")
    if (REVIEW/"failures.log").exists():
        lines.extend(["","[失败日志](failures.log)"])
    lines.extend(["","修复后从本轮清单续跑。","",r"    .\run.ps1 tools/round10.py --stage all --config configs/round10.yaml --resume",""])
    atomic(REVIEW/"incomplete.md","\n".join(lines).encode("utf8"))
    print("Incomplete report:",REVIEW/"incomplete.md",flush=True)


def report(cfg,resume):
    from round10_report import render
    stages=summaries()
    required=("audit","data","a","b","safety","event","windows","capacity","micro")
    missing=[k for k in required if k not in stages]
    receipt=REVIEW/"verification.json"
    verification=read_json(receipt) if receipt.exists() else {}
    versions={k:v["version"] for k,v in stages.items()}
    if verification.get("status")!="pass" or verification.get("versions")!=versions:
        missing.append("verify")
    if missing:
        incomplete_report(stages,missing)
        raise RuntimeError("Missing verified inputs: "+", ".join(missing))
    render(cfg,stages)
