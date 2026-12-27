"""Reconstruct the exact physical prefix and test joint real-pair opportunities."""
from dataclasses import asdict
from pathlib import Path
from time import perf_counter
from collections import Counter
from merge_exp.driver import Vehicle, ObservableState,Road
from merge_exp.round8 import moving_pairs,real_windows
from merge_exp.safety import check_first_step
from round10_common import *
from round10_control import Head,Shift
from round10_traffic import simulate


class EndReplay(Exception):
    pass


def samples(raw):
    ramp=[r for r in raw["records"] if r["source"]=="R" and r["head"] is not None]
    fixed={}
    def put(label,t):
        if t is not None:
            i=round(t*10)
            fixed.setdefault(label,i+i%2)
    put("entry",ramp[0]["head"])
    for first,second in zip(ramp,ramp[1:]):
        if first["merged"] is not None and second["scheduled"]<=first["start"]:
            put("successor_merged" if second["merged"] else "successor_censored",second["head"])
    for t,vehicles in raw["trace"]:
        if not vehicles:
            continue
        v=vehicles[0]
        if v[3]<-.15 and v[2]>.25:
            put("deceleration",(t+1)*.1)
        if v[2]<=.25:
            put("stop",(t+1)*.1)
    for tick,ident,j,reason,scan,ms in raw["decisions"]:
        if reason in ("order","sweep","empty_band","dynamic","guard"):
            put("first_rejection",tick*.1)
    for row in ramp:
        put("actual_launch",row["start"])
    return fixed


def replay(cfg,raw,targets,candidate=None):
    decisions={r[0]:r for r in raw["decisions"]}
    shifts={round(r["start"]*10):r for r in raw["records"] if r["source"]=="R" and r["start"] is not None}
    records={r["id"]:r for r in raw["records"]}
    original=Head.decide
    observed={}
    result={}
    start=min(targets)
    def actual(ctrl,view,begin,policy=None,budget=.2):
        tick=view.tick
        ctrl.reset(view.ego.id)
        if tick in targets:
            observed[tick]=view
        if candidate is not None and tick>=start:
            if view.ego.id!=result.setdefault("ego",view.ego.id):
                return original(ctrl,view,begin)
            step=(tick-start)//2
            if tick%2:
                return ctrl.command
            if step<candidate.shift_step:
                command=float(candidate.jerk[step])
                if not check_first_step(view,command,.1,.2,sampled=True,stop_mode="comfort").safe:
                    result["reason"]="stop_or_guard"
                    raise EndReplay
                ctrl.command=command
                return command
            if step==candidate.shift_step:
                pair=moving_pairs(view).get((candidate.info.front_id,candidate.info.rear_id))
                cmd=ctrl.attempt(view,pair,candidate.info.target_accel)
                result.update(reason=ctrl.last_reason,executed=cmd is not None)
                if cmd is None:
                    raise EndReplay
                ctrl.command=cmd
                return cmd
            return original(ctrl,view,begin)
        if not tick%2:
            event=decisions[tick]
            assert event[1]==view.ego.id
            ctrl.command=event[2]
            if tick in shifts:
                ctrl.shift=Shift(tuple(shifts[tick]["pair"]),tick,3.,0.,[])
        return ctrl.command
    Head.decide=actual
    try:
        stop=(start+2*candidate.shift_step+32) if candidate is not None else max(targets)+1
        rerun=simulate(cfg,raw["scene"],raw["seed"],"A1",stop=stop*.1)
        if candidate is None:
            for r in rerun["records"]:
                for k in ("admitted","head","start","merged","crossing"):
                    if r[k] is not None:
                        assert abs(records[r["id"]][k]-r[k])<1e-7
        elif result.get("executed"):
            e=next(v for v in rerun["records"] if v["id"]==result["ego"])
            result["safe_merge"]=e["merged"] is not None and not any(h["t"]>=start*.1 for h in rerun["events"]) and not rerun["counts"].get("no_safe_step")
            result["merge"]=e["merged"]
    except EndReplay:
        pass
    finally:
        Head.decide=original
    return observed,result


def windows(cfg,resume):
    parent=directory("capacity")
    paths=sorted((parent/"shards").glob("near_high-*-A1.json.gz"))
    assert len(paths)==10
    out=run_dir("windows",cfg,["windows","traffic","control"],paths)
    if reuse(out,resume):
        return
    inventory=[]
    attempts=[]
    failures=[]
    scores=[]
    for path in paths:
        raw=unpack(path)
        seed=raw["seed"]
        selected=samples(raw)
        states,_=replay(cfg,raw,set(selected.values()))
        for label in ("entry","deceleration","stop","first_rejection","successor_merged","successor_censored","actual_launch"):
            t=selected.get(label)
            inventory.append(dict(seed=seed,selection=label,tick=t,available=t in states,reason="" if t in states else "not_observed"))
        for tick,view in states.items():
            if abs(view.ego.d+3.5)>1e-6:
                continue
            variants={}
            for mode in ("online","uncapped","dense","long"):
                settings=dict(round8_max_start_steps=65 if mode=="long" else 50,
                              round8_start_stride_steps=1 if mode=="dense" else 3,round8_rank_cap=4)
                deadline=perf_counter()+.028 if mode=="online" else None
                found,c,nearest=real_windows(view,.1,.2,settings,deadline=deadline,expanded=mode=="dense")
                variants[mode]=found
                failures.append(dict(seed=seed,tick=tick,mode=mode,n=len(found),**c))
            cache={}
            for mode,plans in variants.items():
                for w in plans:
                    key=(w.info.front_id,w.info.rear_id,w.shift_step,round(w.info.v_align,6),w.info.target_accel,tuple(w.info.prefix))
                    if key not in cache:
                        seen,proof=replay(cfg,raw,{tick},w)
                        assert seen[tick]==view
                        cache[key]=proof
                    proof=cache[key]
                    attempts.append(dict(seed=seed,tick=tick,ego=view.ego.id,mode=mode,front=key[0],rear=key[1],
                        launch_s=key[2]*.2,align=key[3],candidate=w.info.candidate_id,reason=proof.get("reason"),
                        safe=bool(proof.get("safe_merge")),merge=proof.get("merge")))
            pack(out/"states"/f"{seed}-{tick}.json.gz",dict(observation=asdict(view),source=path.name,
                prefix_sha=digest([d for d in raw["decisions"] if d[0]<tick]),raw_sha=fingerprint(path),
                waiting=[v["id"] for v in raw["records"] if v["scheduled"]<=tick*.1 and (v["admitted"] is None or v["admitted"]>tick*.1)]))
        print("D0",seed,len(states),len(attempts),flush=True)
    for tolerance in cfg["velocity_tolerances"]:
        unique=[]
        def same(a,b):
            return all(a[k]==b[k] for k in ("seed","tick","front","rear","launch_s")) and abs(a["align"]-b["align"])<=tolerance
        for a in attempts:
            if a["mode"]!="online" and a["safe"] and not any(same(a,b) for b in unique):
                unique.append(a)
        hits=sum(any(b["mode"]=="online" and same(a,b) and b["safe"] for b in attempts) for a in unique)
        scores.append(dict(tolerance=tolerance,unique=len(unique),hits=hits,missed=len(unique)-hits,recall=hits/len(unique) if unique else None))
    for stem,rows in (("snapshot_inventory",inventory),("candidate_replay",attempts),("search_audit",failures),("recall",scores)):
        write_csv(out/f"{stem}.csv",rows)
    complete(out,dict(seeds=10,states=len(failures)//4,proposals=len(attempts),safe=sum(a["safe"] for a in attempts),recall=scores))
