"""Independent same-state candidate costs and measured vehicle-level disturbance."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

import numpy as np

from merge_exp.cli import fingerprint, freeze, read_json, source_files, write_json
from merge_exp.metrics import save_figure, write_csv
from merge_exp.round4_proxy import disturbance
from round2_diagnostics import assess_snapshot
from round4_proxy_audit import collect, straight_path
from round5_candidate_audit import reconstruct
from round5_review import csvrows
from round7_audit import ROOT, RUNS
from round7_develop import load_gzip


def run_case(job):
    cfg, shot = job
    view = reconstruct(shot, cfg)
    shot = dict(shot, candidates=[p for p in shot["candidates"] if p["mode"] == "merge"][:2],
                base=next((p for p in shot["candidates"] if p["mode"] == "wait"),
                          dict(mode="wait", accel=-3., duration=0., gap=["","",""])))
    if not shot["candidates"]:
        return [], [], []
    rows, timeline = assess_snapshot((cfg, shot))
    vehicle_rows = []
    tracks = defaultdict(dict)
    brakes = Counter()
    for a in timeline:
        k = (a["candidate"],a["vehicle_id"],a["variant"])
        if a["event"] == "kinematics" and a["time"] <= 12:
            tracks[k][a["tick"]] = a
        if a["event"] == "hard_brake":
            brakes[k] += 1
    for r, plan in zip(rows, shot["candidates"]):
        path = straight_path(plan, view.ego, cfg["dt_sim"])
        before = perf_counter()
        predicted = disturbance(view, path)
        r.update(estimated_delay_s=predicted["delay_s"], predicted_main_count_change=predicted["delta_count"],
                 speed_loss_m=predicted["speed_loss_m"], peak_extra_braking=predicted["peak_extra_braking"],
                 observed_main_count=predicted["observed_cohort"], affected=predicted["affected_vehicles"],
                 prediction_ms=(perf_counter()-before)*1000)
        for role in ("b","c","d"):
            ident = r.get(role+"_id")
            if ident is None:
                continue
            k = r["candidate"], ident
            actual, ref = tracks[(*k,"candidate")], tracks[(*k,"baseline")]
            ticks = sorted(actual.keys() & ref.keys())
            debt = sum(max(0.,ref[t]["speed"]-actual[t]["speed"]) for t in ticks)*.2
            braking = max((ref[t]["acceleration"]-actual[t]["acceleration"] for t in ticks), default=0.)
            prediction = next((p for p in predicted["chain"] if p["vehicle_id"] == ident), {})
            vehicle_rows.append(dict(split=r["split"], snapshot_id=r["snapshot_id"], scenario=r["scenario"], seed=r["seed"],
                                     candidate=r["candidate"], role=role, vehicle_id=ident, actual_samples=len(ticks),
                                     actual_speed_loss_m=debt if ticks else None, extra_braking_mps2=max(0.,braking) if ticks else None,
                                     actual_cross_delay_s=r[role+"_cross_delta"], predicted_speed_loss_m=prediction.get("speed_loss_m"),
                                     predicted_cross_delay_s=prediction.get("section_delay_s"),
                                     candidate_hard_brake_events=brakes[(*k,"candidate")], reference_hard_brake_events=brakes[(*k,"baseline")]))
    return rows, vehicle_rows, [dict(split=shot["split"], scenario=shot["scenario"]["name"], seed=shot["seed"], **r) for r in timeline]


def coverage(rows, margin):
    result = []
    for split in ("development", "holdout", "executed_context"):
        sub = [r for r in rows if r["split"] == split]
        if not sub:
            continue
        known = [r for r in sub if r["micro_pass"] is not None]
        for label, cut in (("legacy",None),("disturbance_zero_margin",0.),("disturbance_calibrated",margin)):
            accept = (lambda r: r["proxy_pass"]) if cut is None else (
                lambda r: r["observed_main_count"] > 0 and r["predicted_main_count_change"] >= 0 and
                r["estimated_delay_s"]+cut <= 1e-8 and r["peak_extra_braking"] <= .2 and r["speed_loss_m"] <= .1)
            hits = [r for r in known if accept(r)]
            result.append(dict(split=split, mode=label, candidates=len(sub), comparable=len(known), accepted=len(hits),
                               false_accept=sum(not r["micro_pass"] for r in hits),
                               false_reject=sum(not accept(r) and r["micro_pass"] for r in known),
                               abstain_unknown_truth=len(sub)-len(known),
                               abstain_unobserved=sum(r["observed_main_count"]==0 for r in sub),
                               prediction_p95_ms=float(np.quantile([r["prediction_ms"] for r in sub],.95)),
                               coverage=len(hits)/len(known) if known else None))
    return result


def mainline(out,workers):
    out.mkdir(parents=True, exist_ok=True)
    cfg = dict(freeze(ROOT/"configs/round6_recovery.yaml"),round6_recovery=False,round5_recovery=False,
               round4_profile=False,parking_model="sampled_graph",enforce_deadline=False)
    reservations=read_json(RUNS/"round7-diagnosis/seed_registration.json")["reservations"]
    jobs=[(cfg,scene,split,seed,i) for scene in cfg["scenarios"] for split in ("development","holdout")
          for i,seed in enumerate(reservations[f"proxy_{split}"])]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        picked=list(pool.map(collect,jobs))
        write_csv(out/"proxy_snapshot_inventory.csv",[r for r,_ in picked])
        snapshots=[s for _,s in picked if s]
        for path in sorted((RUNS/"round7-development/shards").glob("*.json.gz")):
            trial=load_gzip(path)
            actual=[s for s in trial["snapshots"] if s["selection"]=="actual_merge_start"]
            if actual:
                snapshots.append(dict(actual[0],split="executed_context"))
        all_rows, per_vehicle, traces=[],[],[]
        for split in ("development","holdout","executed_context"):
            candidates=[s for s in snapshots if s["split"]==split]
            for rows,vehicle,trajectory in pool.map(run_case,((cfg,s) for s in candidates)):
                all_rows.extend(rows)
                per_vehicle.extend(vehicle)
                traces.extend(trajectory)
            if split=="development":
                residuals=[r["micro_delta_delay"]-r["estimated_delay_s"] for r in all_rows if r["micro_pass"] is not None]
                margin=max(0.,float(np.quantile(residuals,.95,method="higher"))) if residuals else None
                write_json(out/"frozen_mainline_rule.json",dict(margin_s=margin,residuals=len(residuals),quantile=.95,
                           reference="safe wait choice, then common deterministic follow-up",source_seeds=reservations["proxy_development"],
                           observed_delay_max_s=0, observed_count_min_difference=0))
            print(f"R7-2 mainline {split}: {len(candidates)} snapshots",flush=True)
    stats=coverage(all_rows,margin if margin is not None else float("inf"))
    hold=next((r for r in stats if r["split"]=="holdout" and r["mode"]=="disturbance_calibrated"),{})
    old=next(r for r in csvrows(RUNS/"round6-proxy/proxy_summary.csv")
             if r["scenario"]=="all" and r["split"]=="holdout" and r["mode"]=="legacy")
    for name,data in (("mainline_candidate_holdout",all_rows),("mainline_disturbance_by_vehicle",per_vehicle),
                      ("mainline_coverage",stats),("mainline_trajectory_pairs",traces)):
        write_csv(out/f"{name}.csv",data)
    write_json(out/"gate_mainline_development.json",dict(status="pass" if hold.get("accepted",0)>0 and not hold.get("false_accept") else "evidence_insufficient",
               heldout=hold, margin_s=margin, legacy_r6_holdout=dict(comparable=int(old["comparable"]),
                    accepted=int(old["accepted_comparable"]),false_accept=int(old["false_accept"])),
               source_sha256=source_files(), split_seed_overlap=False, calibration_does_not_establish_closed_loop=True))
    plot(out,traces,per_vehicle)


def plot(out,traces,vehicles):
    import matplotlib.pyplot as plt

    candidates=[r for r in vehicles if r["actual_cross_delay_s"] is not None and r["actual_samples"]]
    if not candidates:
        return
    chosen=max(candidates,key=lambda r:r["actual_cross_delay_s"])
    entries=[r for r in traces if r["snapshot_id"]==chosen["snapshot_id"] and r["candidate"]==chosen["candidate"]
             and r["event"]=="kinematics" and r["time"]<=15]
    ids=[r for r in candidates if r["snapshot_id"]==chosen["snapshot_id"] and r["candidate"]==chosen["candidate"]]
    fig,axis=plt.subplots(figsize=(8,4))
    for row in ids:
        ident=row["vehicle_id"]
        for v,style in (("baseline",":"),("candidate","-")):
            series=[s for s in entries if s["vehicle_id"]==ident and s["variant"]==v]
            axis.plot([s["time"] for s in series],[s["speed"] for s in series],linestyle=style,label=f'{row["role"].upper()} {v}')
    axis.set(xlabel="Time after paired snapshot (s)",ylabel="Speed (m/s)",title=f'Mainline disturbance · {chosen["snapshot_id"]}')
    axis.legend(ncol=2)
    save_figure(fig,out/"figures","mainline_speed_propagation")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=RUNS/"round7-mainline")
    p.add_argument("--workers",type=int,default=2)
    opts=p.parse_args()
    mainline(opts.out,opts.workers)
