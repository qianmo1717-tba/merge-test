"""Bounded development episodes and same-state early-approach replays."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
import gzip
import json
from pathlib import Path
from time import perf_counter

from merge_exp.cli import atomic, encode, fingerprint, freeze, load_model, read_json, source_files, write_json
from merge_exp.driver import LENGTH
from merge_exp.metrics import write_csv
from merge_exp.round5_recovery import recovery_pairs, recovery_wait
from merge_exp.round5_stop import SAFETY
from merge_exp.round7 import early_windows
from merge_exp.sim import arrivals, simulate
from round5_candidate_audit import guarded_trial, reconstruct
from round6_replay import model_at
from round7_audit import HIST, ROOT, RUNS, digest
from round7_demand import snapshot_picker


def save_gzip(path, data):
    atomic(path, gzip.compress(encode(data).encode(), compresslevel=4, mtime=0))


def load_gzip(path):
    with gzip.open(path, "rt", encoding="utf8") as stream:
        return json.load(stream)


def episode(job):
    cfg, scenario, seed, arm, out = job
    ident = f'{scenario["name"]}-{seed}-{arm}'
    path = out / "shards" / (ident + ".json.gz")
    status = out / "shards" / (ident + ".json")
    if status.exists():
        result = read_json(status)
        assert result["sha256"] == fingerprint(path)
        return result
    picker = snapshot_picker(limit=12)
    selected, plans = {}, []

    def capture(view, now, trip, controller):
        if controller.merge and controller.merge_started == view.tick and len(plans) < 4:
            w = controller.round4_runtime.merge_window
            if w is not None:
                plans.append(dict(tick=view.tick, path=asdict(w)))
                return "actual_merge_start"
        label = picker(view, now, trip, controller)
        if label:
            _, remaining, needs = recovery_wait(view)
            selected[view.tick] = dict(remaining_m=remaining, required_m=needs, ego_speed=view.ego.v)
        return label

    end = cfg["warmup"] + cfg["count_time"] + cfg["followup"]
    table = arrivals(scenario, seed, end)
    out_data = simulate(cfg, scenario, seed, arm, model_at(cfg["baseline_run"]), arrival_table=table,
                        snapshot_selector=capture if arm in ("c00", "c10") else None)
    out_data["actual_plans"] = plans
    out_data["selected"] = selected
    for shot in out_data["snapshots"]:
        shot["snapshot_id"] = f'{ident}-{shot["ego"]["id"]}-{shot["tick"]}'
    save_gzip(path, out_data)
    result = dict(task=ident, scene=scenario["name"], seed=seed, arm=arm, status="success",
                  path=path.relative_to(out).as_posix(), sha256=fingerprint(path), arrival_sha256=digest(out_data["arrivals"]))
    write_json(status, result)
    return result


def collect_summary(out, ledger, cfg):
    cases, chains, timings = [], [], []
    for r in ledger:
        run = load_gzip(out / r["path"])
        m = run["metrics"]
        trips = sorted((v for v in run["vehicles"] if v["source"] == "R"), key=lambda v: v["scheduled"])
        events = {(d["ego_id"],d["tick"]): d for d in run["decisions"] if d["reason"] == "round4_shift" and d["executed"]}
        for a,b in zip(trips,trips[1:]):
            if a["merge_start"] is None or a["merged"] is None or b["admitted"] is None:
                continue
            d = events.get((a["vehicle_id"], round(a["merge_start"]/cfg["dt_sim"])))
            if d is None or not a["merged"] <= b["admitted"] < cfg["warmup"] + cfg["count_time"]:
                continue
            name = d["candidate"]
            chains.append(dict(task=r["task"], scene=r["scene"], seed=r["seed"], arm=r["arm"],
                               candidate=name, path="early" if ":early:" in name else "direct" if name.endswith(":direct_backup") else "graph",
                               id=a["vehicle_id"], admitted=a["admitted"], shift=a["merge_start"], merged=a["merged"],
                               next_id=b["vehicle_id"], next_admitted=b["admitted"], crossing=a["crossing"],
                               **{k:m[k] for k in SAFETY}))
        search = [e["graph_counts"] for e in run["decisions"] if e["reason"] == "round4_search"]
        of = [e for e in run["decisions"] if e["reason"] == "round7_mainline_screen"]
        cases.append(dict(**r, chain_before_end=sum(x["task"] == r["task"] for x in chains),
                          ramp_count=m["ramp_count"], main_count=m["main_count"], merges=m["ramp_merged"],
                          timeout=m["timeouts"], early_opportunities=sum(x.get("early_certified",0) for x in search),
                          early_wait_loss=sum(x.get("early_wait_loss",0) for x in search),
                          mainline_screened=len(of), mainline_accepted=sum(e["mainline_passed"] for e in of),
                          **{k:m[k] for k in SAFETY}))
        for stage in ("graph","control","validation","fallback","mainline_screen","end_to_end"):
            timings.append(dict(task=r["task"], stage=stage, **{k:m.get(f"{stage}_{k}") for k in
                                 ("samples","p50_ms","p95_ms","p99_ms","max_ms")}))
    for stem, rows in (("pilot_seed_metrics",cases),("pilot_actual_chains",chains),("timing_by_stage",timings),("run_ledger",ledger)):
        write_csv(out / f"{stem}.csv", rows)
    return cases,chains


def audit_one(job):
    cfg, shot = job
    view = reconstruct(shot, cfg)
    dt, period = cfg["dt_sim"], cfg["dt_control"]
    _, room, need = recovery_wait(view)
    local = recovery_pairs(view)
    base = None
    rows = []
    for mode in ("launch_only", "speed_only", "gap_only", "combined"):
        before = perf_counter()
        found, counts = early_windows(view, dt, period, cfg, local, mode=mode)
        row = dict(snapshot_id=shot["snapshot_id"], scene=shot["scenario"]["name"], seed=shot["seed"], id=view.ego.id,
                   selection=shot["selection"], time_s=shot["time"], position_m=view.ego.s, speed_mps=view.ego.v,
                   accel=view.ego.a, ramp_remaining_m=room, restart_needed_m=need, mode=mode, count=len(found),
                   search_ms=(perf_counter()-before)*1000, **counts)
        if found:
            model = model_at(cfg["baseline_run"])
            if base is None:
                base = guarded_trial(cfg, shot, None, model, None)
            picked = found[0]
            row.update(candidate=picked.info.candidate_id, front=picked.info.front_id, rear=picked.info.rear_id,
                       start_s=picked.info.t_lateral_window[0], align_speed=picked.info.v_align,
                       earliest_wait_loss=picked.wait_loses_window, safe_exit_margin=picked.comfort_stop_margin,
                       **guarded_trial(cfg, shot, picked,model,base))
        rows.append(row)
    return rows


def development(opt):
    out = opt.out
    out.mkdir(parents=True, exist_ok=True)
    cfg = freeze(ROOT / "configs/round7_development.yaml")
    cfg.update(warmup=0, count_time=180, followup=60)
    reg = read_json(RUNS / "round7-diagnosis/seed_registration.json")
    seed_list = reg["reservations"]["development"]
    jobs = [(cfg, scene, seed, arm, out) for scene in cfg["scenarios"] for seed in
            seed_list[:(opt.near if scene["name"] == "near_high" else opt.low)] for arm in opt.arms]
    frozen = dict(configuration=cfg, sources=source_files(), planned=[f'{s["name"]}-{n}-{a}' for _,s,n,a,_ in jobs],
                  independent=False, reference="arm C00, same 240 s arrivals, count window [0,180)")
    regfile = out / "development_registration.json"
    if regfile.exists():
        assert read_json(regfile) == frozen
    else:
        write_json(regfile, frozen)
    ledger = []
    with ProcessPoolExecutor(max_workers=opt.workers) as pool:
        for i, f in enumerate(as_completed([pool.submit(episode, job) for job in jobs]), 1):
            row = f.result()
            ledger.append(row)
            print(f"R7-2 development {i}/{len(jobs)} {row['task']}", flush=True)
    ledger.sort(key=lambda r:r["task"])
    cases,chains = collect_summary(out,ledger,cfg)
    print(f"R7-2 pilot: {len(cases)} episodes, {sum(x['scene']=='near_high' and x['arm']=='c10' for x in chains)} near-high C10 chains", flush=True)


def sensitivity(opt):
    out = opt.out
    demand = RUNS / "round7-demand/shards"
    jobs = []
    cfg = freeze(ROOT / "configs/round6_recovery.yaml")
    for path in sorted(demand.glob("*-b11-s00.json.gz")):
        run = load_gzip(path)
        snapshots = ([s for s in run["snapshots"] if s["time"] < 720 and "first_low" in s["selection"]]
                     if opt.stopped_only else [s for s in run["snapshots"] if s["time"] < 120])
        for s in snapshots[:4]:
            s["snapshot_id"] = f'{path.name[:-8]}-{s["ego"]["id"]}-{s["tick"]}'
            jobs.append((cfg,s))
    results = []
    with ProcessPoolExecutor(max_workers=opt.workers) as pool:
        for rows in pool.map(audit_one,jobs):
            results.extend(rows)
    write_csv(out / "early_launch_sensitivity.csv", results)
    write_csv(out / "head_before_stop_replay.csv", [r for r in results if r["mode"] == "combined"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=RUNS/"round7-development")
    p.add_argument("--workers",type=int,default=3)
    p.add_argument("--near",type=int,default=4)
    p.add_argument("--low",type=int,default=2)
    p.add_argument("--arms",nargs="+",default=["c00","c10","c01","c11"])
    p.add_argument("--sensitivity",action="store_true")
    p.add_argument("--stopped-only",action="store_true")
    opts=p.parse_args()
    if opts.sensitivity:
        opts.out.mkdir(parents=True,exist_ok=True)
        sensitivity(opts)
    else:
        development(opts)
