"""Prospective single-state menu and observed switch-gap controls."""
from copy import deepcopy
import pandas as pd
from round12_runs import *
from round12_control import Controller
from round10_micro import menu
from merge_exp.driver import ObservableState,Road
from merge_exp.round8 import moving_pairs
import round10_common as old


def micro(cfg,resume):
    out=location("micro",cfg,[Path(__file__),ROOT/"tools/round10_micro.py"])
    if reuse(out,resume):
        return
    a,b=cfg["ranges"]["micro"]
    plan=[(n,cfg["scenarios"][n%2],("TRACK_A1" if (n-a)%4<2 else "TRACK_AP"),60 if n%3==0 else 120)
          for n in range(a,b+1)]
    write_json(out/"registration.json",plan)
    rows=[]
    ledger=[]
    for seed,scene,arm,start in plan:
        path=out/"shards"/f"{seed}.gz"
        lock=path.with_suffix(".sha256")
        if not (resume and path.exists() and lock.exists() and fingerprint(path)==lock.read_text()):
            result=unit(cfg,scene,arm,start,seed,out)
            pack(path,result)
            atomic(lock,fingerprint(path).encode())
        rows.append(unpack(path)["summary"])
        ledger.append(dict(task=str(seed),file="shards/"+path.name,sha256=fingerprint(path),seed=seed,arm=arm))
        if len(rows)%10==0:
            print("micro",len(rows),flush=True)
    write_csv(out/"service_pairs.csv",rows)
    write_csv(out/"run_ledger.csv",ledger)
    complete(out,dict(tasks=len(rows),matched=sum(r["matched"] for r in rows[20:])))


def unit(cfg,scene,arm,start,seed,out):
    row=dict(seed=seed,scene=scene["name"],arm=arm,split="holdout" if seed>cfg["ranges"]["micro"][0]+19 else "development",
             nominations=0,two_safe=False,two_goal=False,matched=False,different=False,delay=None,status="not_captured")
    snap=[]
    def capture(*state):
        tick,_,cars,ramp,waiting,*rest=state
        if tick>=start*10 and not tick%2 and ramp and not state[-1].shift and (len(ramp)>1 or waiting["R"]):
            snap.append(deepcopy(state))
            return True
    base=simulate(cfg,scene,seed,arm,240,stop=start+30,capture=capture)
    if not snap:
        return dict(summary=row)
    state=snap[0]
    tick,_,cars,ramp,waiting,*rest=state
    t=tick*.1
    ego=ramp[0]
    next_id=ramp[1].id if len(ramp)>1 else waiting["R"][0].id
    view=ObservableState(tick,Road(**cfg["road"]),ego,tuple(cars))
    options=menu(view)
    from round10_control import rollout,lead_step
    from merge_exp.driver import Driver
    from dataclasses import replace
    for opt in options:
        path=rollout(ego,opt["plan"])
        total=0.
        before=after=list(cars)
        for k in range(32):
            old=ref=None
            newbefore=[]
            newafter=[]
            for a,b in zip(before,after):
                if k>=14 and b.id==opt["pair"][1]:
                    ref=replace(ego,s=path[0,k],v=path[1,k],a=path[2,k],d=0.)
                x,y=lead_step(a,old,Driver()),lead_step(b,ref,Driver())
                total+=.1*((max(0,x.v-y.v)/10)**2+(max(0,x.a-y.a)/3)**2)
                old,ref=a,b
                newbefore.append(x)
                newafter.append(y)
            before,after=newbefore,newafter
        opt["local"]=[total,abs(opt["target"])]
    cohort=[r["id"] for r in base["records"] if r["source"]=="M" and
            (t<=r["scheduled"]<t+30 or (r["admitted"] is not None and r["crossing"] is None))]
    row.update(t=t,ego=ego.id,waiting=next_id,main_ids=cohort,nominations=len(options),status="empty")
    result=dict(summary=row,view=repr(view),options=options,results=[])
    if not options:
        return result
    h0,h1=[min(range(len(options)),key=lambda i:options[i][k]) for k in ("legacy","local")]
    row.update(h0=h0,h1=h1,different=h0!=h1)
    pack(out/"nominations"/f"{seed}.gz",dict(row=row,options=options))
    original=Controller.plan
    for option in options:
        def commit(ctrl,current):
            if current.tick!=tick:
                return original(ctrl,current)
            assert current.ego==ego
            cmd=ctrl.attempt(current,moving_pairs(current)[option["pair"]],option["target"])
            return cmd if cmd is not None else ctrl.stay(current,-3.)
        Controller.plan=commit
        try:
            raw=simulate(cfg,scene,seed,arm,240,stop=t+90,initial=state)
        finally:
            Controller.plan=original
        atomic(out/"physical"/f"{seed}-{len(result['results'])}.bin",raw.pop("physics").tobytes())
        by_id={r["id"]:r for r in raw["records"]}
        first=by_id[ego.id]
        head=by_id[next_id]["admitted" if arm=="TRACK_A1" else "head"]
        cross=sorted(v["id"] for v in raw["records"] if v["source"]=="R" and t<=(v["crossing"] or 1e9)<=t+65)
        safe=not bad(raw) and first["start"]==t and first["merged"] is not None
        goal=safe and first["merged"]<=t+18 and first["id"] in cross and head is not None and first["merged"]<=head<=t+25
        duration=[by_id[k]["crossing"]-by_id[k]["admitted"] for k in cohort if by_id[k]["crossing"] is not None]
        result["results"].append(dict(raw=raw,safe=safe,goal=goal,ids=cross,seconds=mean(duration) if duration and len(duration)==len(cohort) else None))
    trials=result["results"]
    x,y=trials[h0],trials[h1]
    both=x["goal"] and y["goal"] and x["ids"]==y["ids"]
    row.update(h0_goal=x["goal"],h1_goal=y["goal"],matched=both,status="matched" if both else "failed",
               two_safe=sum(r["safe"] for r in trials)>=2,
               two_goal=any(v["goal"] and w["goal"] and v["ids"]==w["ids"] for i,v in enumerate(trials) for w in trials[i+1:]))
    if both and h0!=h1 and x["seconds"] is not None and y["seconds"] is not None:
        row["delay"]=y["seconds"]-x["seconds"]
    return result


def switch(cfg,resume):
    import round10_events as historical
    out=location("switch",cfg,[Path(__file__),ROOT/"tools/round10_events.py",old.directory("event")/"completion.json"])
    if reuse(out,resume):
        return
    model=historical.models()
    comparisons=pd.read_csv(old.REVIEW/"event_pairs.csv")
    trials=comparisons[(comparisons.contrast=="C4-C3")&(comparisons.scenario=="switch_gap")]
    assert len(trials)==30 and sum(trials.completion_delta<0)==13
    summary=[]
    for r in trials.itertuples():
        seed=r.seed
        saved={d["arm"]:d for d in unpack(old.directory("event")/"shards"/f"{seed}.json.gz")}
        records={}
        line=dict(seed=seed,loss=r.completion_delta<0)
        for arm in ("C3","C4"):
            raw=historical.episode(seed,"switch_gap",arm)
            records[arm]=raw
            line[arm]=raw["merge"]
            line[arm+"_reproduced"]=raw["merge"]==saved[arm]["merge"]
            line[arm+"_choice"]=[d["key"] for d in raw["decisions"] if d["kind"]=="chosen"]
            line[arm+"_launch"]=raw["shifts"]
        x,y=records["C3"],records["C4"]
        line["first_diff"]=next((u[0] for u,v in zip(x["trace"],y["trace"]) if u[5]!=v[5] or abs(u[4]-v[4])>1e-7),None)
        by_tick={}
        for arm in ("C3","C4"):
            decisions=records[arm]["decisions"]
            for d in decisions:
                if d["kind"]=="candidate":
                    by_tick.setdefault((d["tick"],arm),[]).append(d)
        tick=line["first_diff"]
        old_menu=by_tick.get((tick,"C3"),[])
        new_menu=by_tick.get((tick,"C4"),[])
        def scored(items):
            return {(tuple(d["key"]),d["prefix"]):d["score"] for d in items if "score" in d}
        a,b=scored(old_menu),scored(new_menu)
        common=[k for k in a if k in b]
        line["common"]=len(common)
        line["score_only_flip"]=bool(common and max(common,key=a.get)!=max(common,key=b.get))
        line["bc_generated"]=any(d["key"]==("B","C") for d in new_menu)
        line["bc_retained"]=any(k[0]==("B","C") for k in b)
        line["failure"]="common_score" if line["score_only_flip"] else "no_divergence" if tick is None else "inspect_prefix"
        for arm in ("OPEN","BRANCH"):
            raw=simulate(cfg,cfg["scenarios"][0],seed,arm,38,event="switch_gap")
            raw.pop("physics")
            records[arm]=raw
            ego=raw["records"][0]
            line[arm]=ego["merged"]
            line[arm+"_start"]=ego["start"]
            line[arm+"_safe"]=not bad(raw)
            line[arm+"_pair"]=ego.get("pair")
        pack(out/"shards"/f"{seed}.gz",records)
        summary.append(line)
    write_csv(out/"switch13.csv",summary)
    complete(out,dict(tasks=len(summary),lost=sum(r["loss"] for r in summary),
                      score_flip=sum(r["score_only_flip"] for r in summary if r["loss"])))

