"""Freeze the R5-2 independent recovery matrix before consuming its seeds."""

import argparse
import csv
from pathlib import Path
import shutil

from merge_exp.cli import fingerprint, freeze, open_shard, read_json, source_files, task_id, task_matrix, write_json
from merge_exp.metrics import write_csv

ROOT=Path(__file__).resolve().parents[1]
SAFE=("ramp_collision","ramp_out_of_bounds","ramp_gap_violation","unchecked_first_steps")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--development",type=Path,required=True)
    p.add_argument("--audit",type=Path,required=True)
    p.add_argument("--proxy",type=Path,required=True)
    a=p.parse_args()
    dev=read_json(a.development/"manifest.json")
    if any(dev["stages"][name]["status"]!="success" for name in ("e2","e3")):
        raise ValueError("development single and traffic events must be ready")
    audit=read_json(a.audit/"manifest.json")
    proxy=read_json(a.proxy/"manifest.json")
    if audit["status"]!="complete" or proxy["status"]!="complete":
        raise ValueError("candidate and proxy diagnostic stages must be ready")
    if min(audit["snapshots"].values())<20 or audit["distinct_heads"]<10:
        raise ValueError("the snapshot inventory has insufficient coverage")
    with (a.development/"short_recovery.csv").open(encoding="utf8",newline="") as f:
        rows=[r for r in csv.DictReader(f) if r["arm"]=="d11" and
              r["initial_class"]=="initially_feasible"]
    if len(rows)!=22 or any(int(r[k]) for r in rows for k in SAFE):
        raise ValueError("development D11 must retain the short-ramp safety gate")
    with (a.development/"seed_metrics.csv").open(encoding="utf8",newline="") as f:
        development=[r for r in csv.DictReader(f) if r["task_id"].startswith("e3-") and r["strategy"]=="d11"]
    if len(development)!=20 or any(int(r[k]) for r in development for k in SAFE):
        raise ValueError("the D11 continuous development safety regression did not pass")
    handoff=[]
    for folder in (ROOT/"runs/round5-recovery-dev-v2",a.development):
        saved=read_json(folder/"manifest.json")
        for seed in (85006,85009):
            task=f"e3-low_high-{seed}-d11"
            out=open_shard(folder,saved["tasks"][task])
            handoff.append(dict(run=folder.name,seed=seed,
                 collision=out["metrics"]["ramp_collision"],
                 skipped_lateral=sum(r["source"]=="R" and r["merged"] is not None and r["merge_start"] is None
                                     for r in out["vehicles"]),
                 checked_admission=sum(e["reason"]=="round5_admission_handoff" and e["certified"]
                                       for e in out["decisions"])))
    assert all(not h["collision"] and not h["skipped_lateral"] for h in handoff[2:])
    config=ROOT/"configs/round5_recovery.yaml"
    cfg=freeze(config)
    if cfg["round4_proxy"]!=proxy["selection"]:
        raise ValueError("proxy results and final recovery profile differ")
    stop=ROOT/"runs/round5-stop/gate_stop.json"
    if not read_json(stop)["passed"]:
        raise ValueError("R5-1 did not pass")
    register=read_json(ROOT/"runs/round5-baseline/seed_reservations.json")
    if cfg["seeds"]!=register["recovery"]["seeds"]:
        raise ValueError("independent recovery seeds differ from pre-reservation")
    tasks={stage:[(task_id(stage,t),t[1],t[2]) for t in task_matrix(stage,cfg)] for stage in ("e2","e3")}
    assert len(tasks["e3"])==80 and len(tasks["e2"])==60
    a.out.mkdir(parents=True,exist_ok=False)
    sources=source_files()
    for name,sha in sources.items():
        src=ROOT/name
        path=a.out/"source"/name
        path.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src,path)
        if fingerprint(path)!=sha:
            raise ValueError(f"source changed while registering {name}")
    write_csv(a.out/"admission_handoff_replay.csv",handoff)
    reference=fingerprint(stop)
    write_json(a.out/"manifest.json",dict(status="frozen_before_reserved_seeds",code=sources,
        configuration=cfg,configuration_sha256=fingerprint(config),tasks=tasks,
        development_sha256=fingerprint(a.development/"manifest.json"),
        candidate_audit_sha256=fingerprint(a.audit/"manifest.json"), candidate_audit_run=a.audit.name,
        proxy_sha256=fingerprint(a.proxy/"manifest.json"),stop_gate_sha256=reference,
        minimum_chain_seeds=5,per_scene_pairs=10,arm="d11",comparison="d00",
        occupancy="median of positive per-head occupancies per seed, paired median D11 minus D00",
        long_restart="low-speed rescan, plan within 2 seconds, matching shift, merge and next actual entry",
        sampling="same causal arrival namespace; no use of the final confirmation seeds"))
    print("[R5-2] registered 60 short-ramp and 80 paired recovery tasks",flush=True)


if __name__=="__main__":
    main()
