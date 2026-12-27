"""Independent same-state replay of the mainline proxy on reserved splits."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from merge_exp.cli import fingerprint, freeze, read_json, source_files, write_json
from merge_exp.metrics import write_csv
from round3_diagnostics import estimates
from round4_proxy_audit import collect, run_pair
from round6_audit import ROOT, RUNS


def audit(out, workers):
    out.mkdir(parents=True, exist_ok=True)
    cfg = freeze(ROOT / "configs/round6_recovery.yaml")
    cfg = dict(cfg, round6_recovery=False, round5_recovery=False, round4_profile=False,
               parking_model="sampled_graph", enforce_deadline=False)
    reserved = read_json(RUNS / "round6-diagnosis/seed_registration.json")["reservations"]
    jobs = [(cfg, scene, split, seed, i) for scene in cfg["scenarios"] for split in ("development", "holdout")
            for i, seed in enumerate(reserved[f"proxy_{split}"])]
    trials = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        gathered = list(pool.map(collect, jobs))
        write_csv(out / "snapshot_inventory.csv", [row for row, _ in gathered])
        shots = [s for _, s in gathered if s is not None]
        for split in ("development", "holdout"):
            subset = [s for s in shots if s["split"] == split]
            for rows in pool.map(run_pair, ((cfg, s) for s in subset)):
                trials.extend(rows)
            if split == "development":
                residuals = [r["micro_delta_delay"] - r["chain_delay"] for r in trials
                             if r["micro_pass"] is not None and not r["same_as_baseline"]]
                guard = max(0., float(np.quantile(residuals, .95, method="higher"))) if residuals else 0.
                write_json(out / "frozen_proxy_rule.json", dict(delay_guard_s=guard, calibration_rows=len(residuals),
                           quantile=.95, source_split="development", selected_for_recovery="legacy"))
            print(f"R6 proxy {split}: {len(subset)} snapshots", flush=True)
    write_csv(out / "proxy_replay.csv", trials)
    write_csv(out / "proxy_summary.csv", estimates(trials, guard))
    write_json(out / "manifest.json", dict(status="complete", development_seeds=reserved["proxy_development"],
               holdout_seeds=reserved["proxy_holdout"], group="scene and episode seed",
               source=source_files(), artifacts={p.name: fingerprint(p) for p in out.glob("*.csv")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=RUNS / "round6-proxy")
    parser.add_argument("--workers", type=int, default=2)
    options = parser.parse_args()
    audit(options.out, options.workers)
