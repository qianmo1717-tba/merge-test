"""No-ramp sensitivity analysis with the original main bookings, drivers and outlet."""
from concurrent.futures import ProcessPoolExecutor
from collections import Counter
from round10_common import *
import round10_traffic as traffic
from merge_exp.driver import LENGTH,Road,safety_distance


def main_only(job):
    cfg,case,seed,stop,expected=job
    original=traffic.arrivals
    model=traffic.lead_step
    roster=tuple(a for a in original(case,seed,stop) if a.source=="M")
    assert digest([traffic.asdict(a) for a in roster])==expected
    risk=Counter()
    low=1e6
    first=[]
    road=Road(**cfg["road"])
    def observe(car,lead,driver,*args,**kwargs):
        nonlocal low
        if lead:
            gap=lead.s-car.s-LENGTH
            margin=gap-safety_distance(car.v,lead.v,road)
            if margin< -1e-7:
                risk["deficit"]+=1
                if not first:
                    first.extend([car.id,lead.id,car.s,lead.s,margin])
            if gap<0:
                risk["collision"]+=1
            low=min(low,margin)
        return model(car,lead,driver,*args,**kwargs)
    traffic.arrivals=lambda *a:roster
    traffic.lead_step=observe
    try:
        reference=traffic.simulate(cfg,case,seed,"A1",stop)
    finally:
        traffic.arrivals=original
        traffic.lead_step=model
    return dict(main_bookings_sha256=expected,supply=case.get("supply"),stop=stop,
        no_ramp_min=low,no_ramp_deficit=risk["deficit"],no_ramp_collision=risk["collision"],
        no_ramp_first=first,no_ramp_main=sum(inside(v["crossing"]) for v in reference["records"]))


def background(cfg,workers,resume):
    physical=directory("physical")
    out=run_dir("background",cfg,["control","traffic","background"],[physical/"completion.json"])
    if reuse(out,resume):
        return
    queue={}
    refs={}
    verified=[]
    for row in csv_rows(physical/"run_ledger.csv"):
        check=unpack(physical/row["file"])
        a=check["audit"]
        src=directory(a["stage"])/"shards"/(a["task"]+".json.gz")
        assert fingerprint(src)==a["source_sha256"]
        raw=unpack(src)
        schedule=check.get("tail",raw)["schedule"]
        key=digest([r for r in schedule if r["source"]=="M"])
        job=(cfg,raw["scene"],raw["seed"],a["seconds"],key)
        label=digest(job[1:])
        refs[a["task"]]=label
        queue[label]=job
        verified.append(a)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        baseline=dict(zip(queue,pool.map(main_only,queue.values())))
    rows=[]
    for item in verified:
        control=baseline[refs[item["task"]]]
        main=item.get("main_pair_deficit_steps",0)
        rows.append(dict(task=item["task"],stage=item["stage"],**control,observed_deficit=main,
            delta_deficit=main-control["no_ramp_deficit"],observed_collision=item.get("main_pair_collision_steps",0),
            adjacent_ramp_deficit=item.get("ramp_neighbor_deficit_steps",0)))
    write_csv(out/"background.csv",rows)
    complete(out,dict(controls=len(queue),with_reference_deficit=sum(q["no_ramp_deficit"]>0 for q in baseline.values()),
         reference_collision=sum(q["no_ramp_collision"] for q in baseline.values()),
         deficit_increase=sum(r["delta_deficit"]>0 for r in rows),deficit_decrease=sum(r["delta_deficit"]<0 for r in rows),
         observed_collision=sum(r["observed_collision"] for r in rows)))
