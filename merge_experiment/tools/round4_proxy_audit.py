"""Independent round-four audit of legacy and ID-keyed section estimators."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
from pathlib import Path
from time import perf_counter

import numpy as np

from merge_exp.cli import atomic, encode, fingerprint, freeze, load_model, source_files, write_json
from merge_exp.driver import ObservableState, Road, Vehicle
from merge_exp.metrics import write_csv
from merge_exp.planner import projected_ego, time_axis
from merge_exp.round4_proxy import compare, vehicle_effects
from merge_exp.sim import simulate
from round2_diagnostics import assess_snapshot
from round3_diagnostics import estimates

ROOT = Path(__file__).resolve().parents[1]


def collect(job):
    settings, scene, split, seed, slot = job
    model = load_model(ROOT / "runs/round2-e3-formal")
    # One recorded snapshot per independent scene/seed. Rotate the prespecified
    # target state to preserve direct, waiting and approach examples when available.
    options = dict(settings, round4_profile=False, warmup=0, count_time=180, followup=0,
                   collect_snapshots=16, trace_continuous=False, enforce_deadline=False)
    all_states = simulate(options, scene, seed, "deterministic", model)["snapshots"]
    wanted = ("approach", "critical_insert", "wait")[slot % 3]
    if not all_states:
        return dict(scenario=scene["name"], split=split, seed=seed, wanted=wanted,
                    sampled=0, scope="no moving pre-shift head"), None
    match = next((s for s in all_states if s["category"] == wanted), None)
    picked = match or all_states[0]
    picked.update(split=split, snapshot_id=f"{split}-{scene['name']}-{seed}-{picked['tick']}")
    return dict(scenario=scene["name"], split=split, seed=seed, wanted=wanted,
                sampled=1, available=len(all_states), selected=picked["category"]), picked


def straight_path(plan, ego, dt):
    if plan["mode"] == "wait":
        return None
    start = 1.0 if plan["mode"] == "observe" else 0.0
    duration = plan["duration"] or 3.5
    time = time_axis(dt, start + duration + 0.4)
    s, v, _, _ = projected_ego(ego, plan["accel"], dt, len(time))
    return time, s, v, start, duration


def run_pair(job):
    settings, shot = job
    rows, _ = assess_snapshot((settings, shot))
    view = ObservableState(shot["tick"], Road(**settings["road"]), Vehicle(**shot["ego"]),
              tuple(Vehicle(**v) for v in shot["main"]), shot["scenario"].get("supply"),
              shot["estimated_main_rate"], shot["outlet_wait"])
    base = straight_path(shot["base"], view.ego, settings["dt_sim"])
    for info, plan in zip(rows, shot["candidates"]):
        start = perf_counter()
        effects = vehicle_effects(plan["gap"][1], 0.3) if plan["mode"] == "observe" else {}
        path = straight_path(plan, view.ego, settings["dt_sim"])
        count, total, delay = compare(view, path, effects, base, "id_chain")
        _, ref_total, _ = compare(view, base, {}, base, "id_chain")
        info.update(chain_count=count, chain_total_flow=60*(total-ref_total), chain_delay=delay,
                    chain_runtime_ms=(perf_counter()-start)*1000,
                    candidate_gap_changes=plan["gap"][:2]!=shot["base"]["gap"][:2],
                    response_ids="|".join(effects))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    cfg = freeze(args.config)
    settings = dict(cfg, round4_profile=False, delay_proxy_mode="legacy",
                    enforce_deadline=False, ramp_admission_limit=1)
    out = args.out
    out.mkdir(parents=True, exist_ok=False)
    manifest = dict(status="running", config_sha256=fingerprint(args.config), source=source_files(),
                    script_sha256=fingerprint(Path(__file__)), legacy_source_sha256=fingerprint(
                    Path(__file__).with_name("round2_diagnostics.py")), planned_by_split=60,
                    target="one independently seeded snapshot per scene and seed")
    write_json(out/"manifest.json", manifest)
    jobs = [(settings, scene, split, start+i, i)
            for scene in settings["scenarios"]
            for split,start in (("development", 84001), ("holdout", 84101)) for i in range(10)]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        selected = list(pool.map(collect, jobs))
        write_csv(out/"snapshot_inventory.csv", [r for r,_ in selected])
        snapshots = [s for _,s in selected if s is not None]
        atomic(out/"snapshots.json.gz", gzip.compress(encode(snapshots).encode("utf-8"), mtime=0))
        data = []
        for split in ("development", "holdout"):
            matched = [s for s in snapshots if s["split"] == split]
            for i, rows in enumerate(pool.map(run_pair, ((settings,s) for s in matched)), 1):
                data.extend(rows)
                if i%10 == 0 or i==len(matched):
                    print(f"[proxy {split}] {i}/{len(matched)} snapshots",flush=True)
            if split == "development":
                residual = [r["micro_delta_delay"]-r["chain_delay"] for r in data
                            if r["micro_pass"] is not None and not r["same_as_baseline"]]
                bound = max(0.0, float(np.quantile(residual, .95, method="higher"))) if residual else 0.0
                write_json(out/"frozen_proxy_rule.json", dict(residual_count=len(residual), delay_guard_s=bound,
                           min_dev_comparable=20, min_holdout_pass=8, quantile=0.95,
                           development_seeds=list(range(84001,84011)), holdout_seeds=list(range(84101,84111))))
        stats = estimates(data, bound)
    write_csv(out/"proxy_audit.csv", data)
    write_csv(out/"proxy_summary.csv", stats)
    hold = {(r["mode"]):r for r in stats if r["split"]=="holdout" and r["scenario"]=="all"}
    accepted = hold["calibrated"]
    chosen = ("id_calibrated" if len(residual)>=20 and accepted["accepted_comparable"]>=8
              and accepted["false_accept"] < hold["legacy"]["false_accept"]
              and (accepted["chain_prediction_p95_ms"] or np.inf) <= 200 else "legacy")
    manifest.update(status="complete", selection=chosen, selected=len(snapshots),
                    summary=stats, audited={p.name:fingerprint(p) for p in out.iterdir() if p.name!="manifest.json"})
    write_json(out/"manifest.json", manifest)


if __name__ == "__main__":
    main()
