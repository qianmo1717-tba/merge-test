"""Exercise the real-pair policy while both sources continue to arrive."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path

from merge_exp.cli import fingerprint, freeze, read_json, source_files, write_json
from merge_exp.metrics import write_csv
from merge_exp.round5_stop import SAFETY
from merge_exp.sim import arrivals, simulate
from round7_develop import load_gzip, save_gzip
from round8_audit import ROOT, RUNS, digest
from round8_windows import model


def focal_outcomes(run, stop_s=720):
    m=run["metrics"]
    cases=[]
    schedule=sorted((v for v in run["vehicles"] if v["source"]=="R"),key=lambda v:(v["scheduled"],v["vehicle_id"]))
    controls={(r["ego_id"],r["tick"]):r for r in run["decisions"] if r["reason"]=="round4_shift" and r["executed"]}
    for i,trip in enumerate(schedule):
        start=trip["merge_start"]
        merged=trip["merged"]
        if start is None or start>stop_s:
            continue
        event=controls.get((trip["vehicle_id"],round(start*10)))
        if not event:
            continue
        ref=event["candidate"]
        next_trip=schedule[i+1] if i+1<len(schedule) else {}
        subsequent=next_trip.get("admitted")
        ordered=bool(next_trip and next_trip["scheduled"]<=start+1e-8 and
                     (subsequent is None or subsequent>start+1e-8))
        relay=bool(ordered and merged is not None and subsequent is not None and merged<=subsequent+1e-8)
        associated=sum(h["type"] in ("collision","out_of_bounds","gap_violation") and trip["vehicle_id"] in h["vehicle_ids"].split("|")
                       for h in run["hazards"])
        cases.append(dict(scene=m["scenario"],seed=m["seed"],arm=m["strategy"],source="real_pair" if ":moving:" in ref else
                         "direct_backup" if ref.endswith(":direct_backup") else "early" if ":early:" in ref else "graph",
                         candidate=ref,ego_id=trip["vehicle_id"],observed_front=event["front_id"],observed_rear=event["rear_id"],
                         scheduled_s=trip["scheduled"],entry_s=trip["admitted"],actual_start_s=start,merge_s=merged,
                         cross_s=trip["crossing"],next_id=next_trip.get("vehicle_id"),next_appointment_s=next_trip.get("scheduled"),
                         next_actual_admission_s=subsequent,next_waiting_before_launch=ordered,proved_relay=relay and not associated,
                         safety_events=associated,warmup=start<120,simulator_stopped_s=stop_s,
                         window_chain=all(trip[k] is not None and 120<=trip[k]<720 for k in ("scheduled","admitted","merged","crossing"))))
    return cases


def work(job):
    out,cfg,scene,seed,arm,ending=job
    title=f'{scene["name"]}-{seed}-{arm}'
    memo=out/"shards"/(title+".json")
    if memo.exists():
        data=read_json(memo)
        assert fingerprint(out/data["shard"])==data["sha256"]
        return data
    table=arrivals(scene,seed,1020)
    run=simulate(cfg,scene,seed,arm,model(),arrival_table=table,stop_at_tick=round(ending*10))
    path=out/"shards"/(title+".json.gz")
    save_gzip(path,run)
    m=run["metrics"]
    scans=[d["graph_counts"] for d in run["decisions"] if d["reason"]=="round4_search" and d["tick"]>=1200]
    rows=focal_outcomes(run,ending)
    data=dict(task=title,scene=scene["name"],seed=seed,arm=arm,stop_s=ending,
              shard=path.relative_to(out).as_posix(),sha256=fingerprint(path),arrivals_sha256=digest([asdict(a) for a in table]),
              source_settings="continuous through 1020 in the exogenous schedule",guard={k:m[k] for k in SAFETY},
              searches_after_120=len(scans),real_clear_after_120=sum(x.get("real_reachable_clear",0) for x in scans),
              real_truncated_after_120=sum(bool(x.get("real_budget_exhausted")) for x in scans),timeouts=m["timeouts"],
              actual_chains=rows)
    write_json(memo,data)
    return data


def run(out,workers,ending,near,low,arms):
    out.mkdir(parents=True,exist_ok=True)
    cfg=freeze(ROOT/"configs/round8_development.yaml")
    jobs=[(out,cfg,scene,s,arm,ending) for scene in cfg["scenarios"]
          for s in cfg["seeds"][:near if scene["name"]=="near_high" else low] for arm in arms]
    provenance=dict(planned=[f'{j[2]["name"]}-{j[3]}-{j[4]}' for j in jobs],ending_s=ending,configuration=cfg,
                    exact_source=source_files(),workers=workers,development_only=True)
    ledger=out/"registration.json"
    if ledger.exists():
        assert read_json(ledger)==provenance
    else:
        write_json(ledger,provenance)
    done=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i,f in enumerate(as_completed([pool.submit(work,j) for j in jobs]),1):
            row=f.result()
            done.append(row)
            print(f"R8-1 pilot {i}/{len(jobs)} · {row['task']}",flush=True)
    done.sort(key=lambda r:r["task"])
    episodes=[r for case in done for r in case["actual_chains"]]
    high=[r for r in episodes if r["scene"]=="near_high" and r["proved_relay"] and r["source"]=="real_pair"]
    write_csv(out/"closed_loop_relay.csv",episodes)
    write_csv(out/"pilot_ledger.csv",[{k:v for k,v in r.items() if k!="actual_chains"} for r in done])
    write_json(out/"gate_closed_loop_development.json",dict(status="complete",tasks=len(done),sample_end_s=ending,
               near_high_actual_real_relays=len(high),near_high_late_real_relays=sum(not r["warmup"] for r in high),
               near_high_all_late_relays=sum(r["scene"]=="near_high" and r["proved_relay"] and not r["warmup"] for r in episodes),
               near_high_witnesses=len({(r["seed"],r["ego_id"]) for r in high}),safety_totals={k:sum(r["guard"][k] for r in done) for k in SAFETY}))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=RUNS/"round8-window-pilot")
    p.add_argument("--workers",type=int,default=4)
    p.add_argument("--ending",type=int,default=480)
    p.add_argument("--near",type=int,default=5)
    p.add_argument("--low",type=int,default=2)
    p.add_argument("--arms",nargs="+",default=["w10","w11"])
    opt=p.parse_args()
    run(opt.out,opt.workers,opt.ending,opt.near,opt.low,opt.arms)
