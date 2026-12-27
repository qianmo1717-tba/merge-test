"""Evaluate the development entry gate and freeze the independent recovery study."""

from collections import Counter, defaultdict
from dataclasses import asdict
import os
from pathlib import Path
from shutil import copy2
import sys

from merge_exp.cli import fingerprint, freeze, open_shard, read_json, source_files, task_id, task_matrix, write_json
from merge_exp.metrics import write_csv
from merge_exp.round5_stop import SAFETY, frozen_labels
from merge_exp.round7 import ARMS
from merge_exp.sim import arrivals
from round5_review import csvrows
from round6_replay import replay_candidate
from round7_audit import ROOT, RUNS, check_hash, digest

DEV = RUNS / "round7-development"
SAFETY_RUN = RUNS / "round7-safety-final"
MAIN = RUNS / "round7-mainline"
REG = RUNS / "round7-registration"


def safety_check(out):
    path = SAFETY_RUN
    manifest = read_json(path / "manifest.json")
    assert manifest["source_files"] == source_files()
    assert manifest["stages"]["e2"]["status"] == "success"
    assert len(manifest["tasks"]) == 120
    check_hash(path / "frozen_config.yaml", manifest["config_sha256"])
    labels, rows = frozen_labels(ROOT), []
    for name, task in sorted(manifest["tasks"].items()):
        assert task["status"] == "success"
        check_hash(path / task["path"], task["sha256"])
        shard = open_shard(path, task)
        m = shard["metrics"]
        rows.append(dict(task=name, seed=m["seed"], arm=m["strategy"], stratum=labels[m["seed"]],
                         ramp_cross=m["ramp_count"], min_risk=m["guard_minimum_risk"], timeouts=m["timeouts"],
                         **{k:m[k] for k in SAFETY}))
    write_csv(out / "short_ramp_regression.csv", rows)
    arms = {}
    for arm in ARMS:
        valid = [r for r in rows if r["arm"] == arm and r["stratum"] == "initially_feasible"]
        arms[arm] = dict(n=len(valid), passes=len(valid)==22 and not any(r[k] for r in valid for k in SAFETY),
                         **{k:sum(r[k] for r in valid) for k in SAFETY})
    return arms


def historical_examples(out):
    cfg = freeze(ROOT / "configs/round5_recovery_dev.yaml")
    exemplars = {s["snapshot_id"]:s for s in read_json(RUNS / "round6-diagnosis/exemplar_snapshots.json")}
    selected = [r for r in csvrows(RUNS / "round5-candidate-mpc/candidate_replay.csv") if r["snapshot_id"] in exemplars]
    checks=[]
    for row in selected:
        _, outcome, _ = replay_candidate((cfg, exemplars[row["snapshot_id"]], row))
        requirements = bool(outcome.get("micro_verified")) if row["verified"]=="True" else (
            outcome.get("qp_solution") and outcome.get("sweep_passed") is False and not outcome.get("micro_committed"))
        checks.append(dict(kind="natural_k_positive" if row["verified"]=="True" else "solved_sweep_rejection",
                           passed=bool(requirements), **outcome))
    assert len(checks)==2
    write_csv(out / "guarded_exemplar_regression.csv", checks)
    return checks


def prepare():
    cfg_path=ROOT/"configs/round7_recovery.yaml"
    cfg=freeze(cfg_path)
    seeds=read_json(RUNS/"round7-diagnosis/seed_registration.json")["reservations"]
    assert cfg["seeds"] == seeds["recovery"]
    demand=read_json(RUNS/"round7-demand/gate_demand.json")
    assert demand["passed"]
    safety=safety_check(DEV)
    exemplar=historical_examples(DEV)
    development=csvrows(DEV/"pilot_seed_metrics.csv")
    paired=defaultdict(set)
    for r in development:
        paired[r["scene"],r["seed"]].add(r["arrival_sha256"])
    assert all(len(s)==1 for s in paired.values())
    path=csvrows(DEV/"pilot_actual_chains.csv")
    near=[r for r in path if r["scene"]=="near_high" and r["arm"] in ("c10","c11") and
          r["path"] in ("early","direct") and all(not int(r[k]) for k in SAFETY)]
    sensitivity=csvrows(DEV/"head_before_stop_replay.csv")
    heads={(r["scene"],r["seed"],r["id"]) for r in sensitivity}
    source=source_files()
    main=read_json(MAIN/"gate_mainline_development.json")
    assert main["source_sha256"] == source
    m_mode = "fixed_zero_margin_diagnostic" if main["status"]!="pass" else "screen_with_calibrated_margin"
    # The supplemental screen may remove service. Its causal effect is measured independently in C11–C10.
    assert cfg.get("round7_delay_margin_s",0.) == (main["margin_s"] if main["status"]=="pass" else 0.)
    gate=dict(status="pass" if near and len(heads)>=10 and all(x["passes"] for x in safety.values()) and
              all(x["passed"] for x in exemplar) else "failed", near_continuing_safe_chains=len(near),
              near_early_chains=sum(r["path"]=="early" for r in near), observed_heads=len(heads),
              short_ramp_by_arm=safety, exemplar_checks={x["kind"]:x["passed"] for x in exemplar},
              mainline_promotion=main["status"], mainline_mode=m_mode, md_margin_s=cfg.get("round7_delay_margin_s",0.),
              mainline_holdout=main["heldout"], source_sha256=source)
    gate["passed"]=gate["status"]=="pass"
    write_json(DEV/"gate_development.json",gate)
    print(f"R7-2 {gate['status']} · {len(near)} near-high development chains · {len(heads)} heads · {m_mode}",flush=True)
    if not gate["passed"]:
        return 1
    manifest=REG/"manifest.json"
    if manifest.exists():
        assert read_json(manifest)["code"]==source
        return 0
    assert not (RUNS/"round7-recovery/manifest.json").exists()
    tasks=[task_id("e3",t) for t in task_matrix("e3",cfg)]
    assert len(tasks)==len(set(tasks))==80
    master={f'{scene["name"]}-{seed}': [asdict(a) for a in arrivals(scene,seed,1020)]
            for scene in cfg["scenarios"] for seed in cfg["seeds"]}
    inputs=(cfg_path, DEV/"gate_development.json", DEV/"early_launch_sensitivity.csv", MAIN/"gate_mainline_development.json",
            RUNS/"round7-demand/gate_demand.json", RUNS/"round7-diagnosis/seed_registration.json", SAFETY_RUN/"manifest.json",
            ROOT/"tools/round7_review.py")
    data=dict(status="registered_before_independent_recovery", code=source, configuration=cfg, tasks=tasks,
              inputs={p.relative_to(ROOT).as_posix():fingerprint(p) for p in inputs},
              arrivals={k:digest(v) for k,v in master.items()},
              prefixes={k:digest([r for r in v if r["time"]<720]) for k,v in master.items()},
              budgets_ms=dict(graph=45,scoring=170,backup=185,whole_cycle=200),
              probes=dict(early_graph_share_ms=18, extra_wait_reserve_m=25), executables=sys.executable,
              numeric_threads={k:os.environ.get(k) for k in ("OPENBLAS_NUM_THREADS","OMP_NUM_THREADS","MKL_NUM_THREADS")},
              rule="Safety, both scene seed thresholds, near-high flow and head-time gains, then low stable service and no loss of main count; prefer lower matched-cohort delay among admissible arms.",
              primary_mechanism="C11-C10; compare restricted delay only with censored fraction separately", seeds=seeds)
    for relative,hash_value in source.items():
        p=REG/"source"/relative
        p.parent.mkdir(parents=True,exist_ok=True)
        copy2(ROOT/relative,p)
        check_hash(p,hash_value)
    write_json(manifest,data)
    print("R7-3 registered 80 independent tasks and twenty full 1020 s arrival tables",flush=True)
    return 0


if __name__=="__main__":
    raise SystemExit(prepare())
