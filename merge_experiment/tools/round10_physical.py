"""Replay archived commands with full main-road adjacency checks and extend long observation."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from time import perf_counter
import round10_traffic as traffic
from round10_common import *
from round10_control import Head,Shift
from merge_exp.driver import LENGTH,Road,safety_distance


def rebuild(inputs):
    cfg,stage,tag,src,h,dst,extend=inputs
    assert fingerprint(src)==h
    if dst.exists() and dst.with_suffix(".sha256").exists() and fingerprint(dst)==dst.with_suffix(".sha256").read_text():
        return unpack(dst)["audit"]
    raw=unpack(src)
    prior=raw["stop"]
    commands={x[0]:x for x in raw["decisions"]}
    births={int(round(x["start"]*10)):x for x in raw["records"] if x["start"] is not None}
    assert len(commands)==len(raw["decisions"])
    road=Road(**cfg["road"])
    previous=Head.decide
    follow=traffic.lead_step
    minima={}
    failures={}
    counts=Counter()
    pair_tests=0
    wrong=[]
    def adjacency(car,ahead,driver,*args,**kwargs):
        if ahead:
            category="ramp_neighbor" if "R" in (ahead.source,car.source) else "main_pair"
            margin=ahead.s-car.s-LENGTH-safety_distance(car.v,ahead.v,road)
            if margin<minima.get(category,1e8):
                minima[category]=margin
            counts[category+"_samples"]+=1
            if margin< -1e-7:
                counts[category+"_deficit_steps"]+=1
                if ahead.s-car.s<LENGTH:
                    counts[category+"_collision_steps"]+=1
                if category not in failures:
                    import sys
                    failures[category]=[sys._getframe(1).f_locals["tick"],car.id,ahead.id,car.s,ahead.s,car.v,ahead.v,margin]
        return follow(car,ahead,driver,*args,**kwargs)
    def dispatch(ctrl,view,begin):
        nonlocal pair_tests
        t=view.tick
        if t>=prior*10:
            return previous(ctrl,view,begin)
        ctrl.reset(view.ego.id)
        if t%2==0:
            row=commands[t]
            assert view.ego.id==row[1]
            ctrl.command=row[2]
            if row[4]:
                # Search state matters only if a long run reaches the extension.
                ctrl.next_search=t+(30 if view.ego.v<.25 else 12)
            if t in births:
                entry=births[t]
                assert entry["id"]==view.ego.id
                ctrl.shift=Shift(tuple(entry["pair"]),t,3.,0.,[])
        if ctrl.shift:
            pair_tests+=1
            f,b=ctrl.shift.pair
            main=view.main
            if not any(u.id==f and v.id==b and u.s>view.ego.s>v.s for u,v in zip(main,main[1:])):
                wrong.append([t,view.ego.id,f,b])
        return ctrl.command
    Head.decide=dispatch
    traffic.lead_step=adjacency
    try:
        if extend:
            assert prior==1200 and all(v["start"] is None or v["merged"] is not None for v in raw["records"])
        new=traffic.simulate(cfg,raw["scene"],raw["seed"],raw["arm"],1500 if extend else prior,raw["local"])
    finally:
        Head.decide=previous
        traffic.lead_step=follow
    assert new["schedule"][:len(raw["schedule"])]==raw["schedule"]
    assert new["trace"][:len(raw["trace"])]==raw["trace"]
    assert new["balances"][:len(raw["balances"])]==raw["balances"]
    assert [e for e in new["events"] if e["t"]<prior]==raw["events"]
    for a,b in zip(raw["records"],new["records"]):
        for k in ("id","admitted","head","start","merged","crossing","exit"):
            if extend and a[k] is None:
                assert b[k] is None or b[k]>=prior
            else:
                assert a[k]==b[k],(tag,a["id"],k,a[k],b[k])
    report=dict(stage=stage,task=tag,source_sha256=h,arm=raw["arm"],seconds=new["stop"],prefix_s=prior,
                bookings=len(raw["records"]),lateral_checks=pair_tests,wrong_order_steps=len(wrong),first_wrong=wrong[:1],
                minimum_ramp=raw["minimum_clearance"] if raw["minimum_clearance"]<1e5 else None,
                minimum_main=minima.get("main_pair"),minimum_adjacent=minima.get("ramp_neighbor"),
                first_deficits=failures,**counts)
    out=dict(audit=report)
    if extend:
        out["tail"]=dict(decisions=[x for x in new["decisions"] if x[0]>=12000],
                         trace=[x for x in new["trace"] if x[0]>=12000],schedule=new["schedule"],records=new["records"],
                         events=[x for x in new["events"] if x["t"]>=1200],counts=new["counts"])
        for a,b in ((120,720),(720,1020),(720,1200),(1200,1500)):
            for source in ("M","R"):
                report[f"{source}_{a}_{b}"]=sum(r["source"]==source and r["crossing"] is not None and a<=r["crossing"]<b for r in new["records"])
        report["late_hazards"]=len(out["tail"]["events"])
        report["late_uncertified"]=new["counts"].get("no_safe_step",0)
        report["late_deadline"]=new["counts"].get("deadline",0)
    pack(dst,out)
    atomic(dst.with_suffix(".sha256"),fingerprint(dst).encode())
    return report


def physical(cfg,resume=True,workers=2):
    lines=("admission","pressure")
    out=run_dir("physical",cfg,["control","traffic","physical"],[directory(s)/"completion.json" for s in lines])
    if reuse(out,resume):
        return
    jobs=[]
    for line in lines:
        root=directory(line)
        for r in csv_rows(root/"run_ledger.csv"):
            tag=r["task"]
            jobs.append((cfg,line,tag,root/r["file"],r["sha256"],out/"shards"/(tag+".json.gz"),tag.startswith("long-")))
    rows=[]
    def log(results):
        for row in results:
            rows.append(row)
            if len(rows)%5==0 or len(rows)==1:
                print("physical check",len(rows),len(jobs),row["task"],flush=True)
    # Never time an extension under a concurrent offline workload.
    log(map(rebuild,[x for x in jobs if x[-1]]))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        log(pool.map(rebuild,[x for x in jobs if not x[-1]]))
    write_csv(out/"all_neighbors.csv",rows)
    write_csv(out/"run_ledger.csv",[dict(task=r["task"],file="shards/"+r["task"]+".json.gz",
        sha256=fingerprint(out/"shards"/(r["task"]+".json.gz"))) for r in rows])
    complete(out,dict(replayed=len(rows),extended=sum(r["seconds"]==1500 for r in rows),
        wrong_order_steps=sum(r["wrong_order_steps"] for r in rows),
        ramp_deficit_runs=sum(bool(r.get("ramp_neighbor_deficit_steps")) for r in rows),
        background_deficit_runs=sum(bool(r.get("main_pair_deficit_steps")) for r in rows)))


if __name__=="__main__":
    physical(config(ROOT/"configs/round10.yaml"))
