"""Independent raw-shard audit, corrected booking groups and reservations."""
from collections import Counter
import re

import matplotlib.pyplot as plt
from merge_exp.metrics import save_figure
from round10_common import *


def audit(cfg,resume):
    hist=RUNS/"round9-diagnosis"
    ledger=hist/"development_run_ledger.csv"
    old=RUNS/"round9-review/crossing_by_booking_cohort.csv"
    reg=RUNS/"round4-e1-verified/e1_paired_summary.csv"
    src=[ledger,old,reg,hist/"successive_release_trace.csv",hist/"gate_safety.json",
         hist/"handoff_counterfactual_entry_exact.csv",RUNS/"round3-review/report.md"]
    src.extend(hist/r["file"] for r in csv_rows(ledger))
    out=run_dir("audit",cfg,["audit"],src)
    if reuse(out,resume):
        return
    used=set()
    files=set()
    for pat in ("*manifest*.json","*registr*.json","*reserv*.json","frozen_config.yaml"):
        files.update(p for p in RUNS.glob("*/"+pat) if not p.parent.name.startswith("round10-"))
    files.update(p for p in (ROOT/"configs").glob("*.yaml") if p.name!="round10.yaml")
    for path in files:
        used.update(map(int,re.findall(r"(?<![a-zA-Z0-9.])1[0-9]{5}(?![a-zA-Z0-9.])",path.read_text(encoding="utf-8-sig"))))
    reserved={}
    for key,(a,b) in cfg["ranges"].items():
        proposed=set(range(a,b+1))
        if proposed & used:
            raise ValueError((key,sorted(proposed & used)))
        reserved[key]=sorted(proposed)
        used.update(proposed)
    write_json(out/"registry.json",dict(reserved=reserved,checked=len(files),config=cfg,registered=now()))
    published={r["task"]:r for r in csv_rows(old)}
    queue=[]
    totals=Counter()
    for row in csv_rows(ledger):
        p=hist/row["file"]
        assert fingerprint(p)==row["sha256"]
        raw=unpack(p)
        assert {v["vehicle_id"] for v in raw["vehicles"]}=={a["id"] for a in raw["arrivals"]}
        ramp=[v for v in raw["vehicles"] if v["source"]=="R"]
        for t in range(0,1021,60):
            pending=0
            for group in ("pre_window","window","continued"):
                batch=[v for v in ramp if cohort(v["scheduled"])==group]
                q=sum(v["scheduled"]<t and (v["admitted"] is None or v["admitted"]>=t) for v in batch)
                pending+=q
                queue.append(dict(task=row["task"],scene=row["scene"],time_s=t,booking=group,waiting=q,
                       entries=sum(v["admitted"] is not None and t-60<=v["admitted"]<t for v in batch),
                       crossings=sum(v["crossing"] is not None and t-60<=v["crossing"]<t for v in batch)))
            assert pending==sum(v["scheduled"]<t for v in ramp)-sum(v["admitted"] is not None and v["admitted"]<t for v in ramp)
            if t in (120,720):
                assert pending==int(published[row["task"]][f"queued_at_{t}"])
                if row["scene"]=="near_high":
                    totals[f"q{t}"]+=pending
        if row["scene"]=="near_high":
            for v in ramp:
                for k in ("scheduled","admitted","merged","crossing"):
                    totals[k]+=inside(v[k])
                    if inside(v["scheduled"]) and k!="scheduled":
                        totals["new_"+k]+=inside(v[k])
                        totals["by1020_"+k]+=v[k] is not None and v[k]<=1020
    assert [totals[k] for k in ("q120","scheduled","admitted","q720","merged","crossing","new_admitted","new_crossing",
            "by1020_admitted","by1020_merged","by1020_crossing")]==[91,678,29,740,29,31,0,0,3,2,2],totals
    relays=[r for r in csv_rows(src[3]) if r["scene"]=="near_high"]
    gaps=[float(r["e1_e2_interval_s"]) for r in relays if r["e2_completed_safely"]=="True"]
    assert len(relays)==44 and len(gaps)==35 and round(np.median(gaps),1)==71.2
    strict=csv_rows(src[5])
    for arm in set(r["variant"] for r in strict):
        sub=[r for r in strict if r["variant"]==arm]
        safe=[r for r in sub if r["e2_safe"]=="True"]
        assert (len(sub),len(safe),sum(bool(r["e3_entry_s"]) and r["e3_waiting_at_e2_shift"]=="True" for r in safe))==(12,3,2)
    nll=next(r for r in csv_rows(reg) if r["generator"]=="independent" and r["metric"]=="obs_nll" and r["subgroup"]=="all")
    assert np.allclose([float(nll[k]) for k in ("estimate","lower","upper")],[-.00131,-.01071,.00851],atol=5e-6)
    write_csv(out/"corrected_backlog.csv",queue)
    fig,ax=plt.subplots(figsize=(8,4))
    for group in ("pre_window","window","continued"):
        series=[sum(r["waiting"] for r in queue if r["scene"]=="near_high" and r["booking"]==group and r["time_s"]==t)
                for t in range(0,1021,60)]
        ax.plot(range(0,1021,60),series,label=group)
    ax.set(xlabel="Time (s)",ylabel="External queue (vehicles)",title="R9 near-high development • 10 seeds, corrected")
    ax.legend()
    save_figure(fig,out/"figures","corrected_backlog")
    write_json(out/"historical.json",dict(near=totals,relays=len(relays),completed=len(gaps),median_s=np.median(gaps),
              old_nll=nll,old_safety=read_json(src[4]),hashes={str(p):fingerprint(p) for p in src}))
    complete(out,dict(shards=13,waiting=totals["q720"],scheduled=totals["scheduled"],matched_controls=len(strict)))
