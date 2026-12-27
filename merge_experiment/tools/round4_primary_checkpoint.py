"""Summarize a fully completed near_high stratum while other scenes still run."""

import argparse
from pathlib import Path

import numpy as np
import yaml

from merge_exp.cli import fingerprint, open_shard, read_json, write_json
from merge_exp.metrics import compare_seed, paired_summary, write_csv
from merge_exp.round4_runs import SAFETY


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    manifest=read_json(a.run/"manifest.json")
    settings=yaml.safe_load((a.run/"frozen_config.yaml").read_text(encoding="utf8"))
    found=[]
    metrics=[]
    by_arm={strategy:[] for strategy in settings["strategies"]}
    for seed in settings["seeds"]:
        prefix=f"e3-{settings['primary']}-{seed}-"
        records={arm:manifest["tasks"].get(prefix+arm,{}) for arm in settings["strategies"]}
        if not all(r.get("status")=="success" for r in records.values()):
            raise ValueError(f"unfinished primary stratum for seed {seed}")
        for arm,ref in records.items():
            if fingerprint(a.run/ref["path"])!=ref["sha256"]:
                raise ValueError(f"invalid shard: {ref['path']}")
        results={arm:open_shard(a.run,ref) for arm,ref in records.items()}
        comparator=results["p3"]
        for arm,r in results.items():
            assert r["arrival_sha256"]==comparator["arrival_sha256"]
            by_arm[arm].append(r["metrics"])
            metrics.append(r["metrics"])
            if arm!="p3":
                found.append(compare_seed(r,comparator,settings))
    estimates=paired_summary(found,settings)
    summary=[]
    for arm, group in by_arm.items():
        summary.append(dict(strategy=arm,seeds=len(group),
            **{k:sum(r.get(k,0) for r in group) for k in ("main_count","ramp_count","ramp_window_appointments",
                     "ramp_window_admitted","ramp_window_crossed","head_window_s","timeouts")},
            safety_seed_count=sum(any(r.get(k,0) for k in SAFETY) for r in group),
            median_seed_p95_ms=float(np.median([r["end_to_end_p95_ms"] for r in group]))))
    a.out.mkdir(parents=True,exist_ok=False)
    write_csv(a.out/"seed_metrics.csv",metrics)
    write_csv(a.out/"paired_seeds.csv",found)
    write_csv(a.out/"paired_summary.csv",estimates)
    write_csv(a.out/"strategy_summary.csv",summary)
    write_json(a.out/"manifest.json",dict(status="primary_stratum_complete",source=a.run.name,
                frozen_config_sha256=fingerprint(a.run/"frozen_config.yaml"),seeds=settings["seeds"],
                source_hash=manifest["source_sha256"],
                checked=len(metrics),results={p.name:fingerprint(p) for p in a.out.glob("*.csv")}))
    print(f"Verified {len(metrics)} near_high shards.",flush=True)


if __name__=="__main__":
    main()
