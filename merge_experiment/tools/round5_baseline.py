"""R5-0 baseline integrity, longitudinal fixtures and new seed namespace."""

import argparse
from collections import defaultdict
from dataclasses import asdict
import importlib.metadata
import os
from pathlib import Path
import platform
import shutil
import sys

import yaml

from merge_exp.cli import fingerprint, open_shard, pinned_cvae, read_json, write_json
from merge_exp.driver import Road
from merge_exp.metrics import compare_seed, paired_summary, write_csv
from merge_exp.sim import initial_event

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
ARMS = ("p3", "p1", "m2_g_o")
BASES = ("round4-old-formal", "round4-confirm-formal")
FIELDS = ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation", "unchecked_first_steps", "guard_minimum_risk")
GROUPS = {
    "development": (85001, 85010, ("near_high", "low_high")),
    "recovery": (85101, 85110, ("near_high", "low_high")),
    "interaction": (85201, 85230, ("single_event",)),
    "interaction_extension": (85231, 85260, ("single_event",)),
    "proxy_development": (85301, 85310, ("near_high", "low_high")),
    "proxy_holdout": (85401, 85410, ("near_high", "low_high")),
    "near_high_confirmation": (86001, 86030, ("near_high",)),
}


def stage_sources(output):
    files = [ROOT / n for n in ("README.md", "pyproject.toml", "run.ps1", ".gitignore")]
    for folder in ("src/merge_exp", "tests", "tools", "configs", "data"):
        files.extend(p for p in (ROOT / folder).rglob("*") if p.is_file() and not any(
            part == "__pycache__" for part in p.parts))
    hashes = {}
    for file in sorted(files):
        rel = file.relative_to(ROOT)
        name = rel.as_posix()
        target = output / "source" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
        digest = fingerprint(file)
        if fingerprint(target) != digest:
            raise ValueError(f"source moved while archiving {name}")
        hashes[name] = digest
    return hashes


def seed_reservations():
    known = defaultdict(set)

    def note(values, parent):
        for value in values:
            if isinstance(value, int):
                known[value].add(parent)

    for manifest in RUNS.glob("*/manifest.json"):
        if manifest.parent.name.startswith("round5-"):
            continue
        parent = manifest.parent.name
        data = read_json(manifest)
        note(data.get("seeds", ()), parent)
        records = data.get("tasks", {})
        if isinstance(records, dict):
            for key in records:
                note([int(x) for x in key.split("-") if x.isdecimal()], parent)
        config = manifest.parent / "frozen_config.yaml"
        if config.is_file():
            settings = yaml.safe_load(config.read_text(encoding="utf-8"))
            for key, value in settings.items():
                if key.endswith("seeds") and isinstance(value, list):
                    note(value, parent)
    return {label: dict(seeds=list(range(lo, hi+1)), namespaces=scenes,
                       conflicts={i: sorted(known[i]) for i in range(lo, hi+1) if i in known},
                       status="reserved_not_used") for label, (lo, hi, scenes) in GROUPS.items()}


def recalculate(run):
    manifest = read_json(run / "manifest.json")
    config = yaml.safe_load((run / "frozen_config.yaml").read_text(encoding="utf-8"))
    tasks = manifest["tasks"]
    metrics, paired = [], []
    for seed in config["seeds"]:
        results = {}
        for arm in ARMS:
            key = f"e3-near_high-{seed}-{arm}"
            record = tasks[key]
            if record["status"] != "success" or fingerprint(run / record["path"]) != record["sha256"]:
                raise ValueError(f"invalid formal shard {key}")
            out = open_shard(run, record)
            results[arm] = out
            count = [c for c in out["crossings"] if 120 <= c["time"] < 720]
            if len({r["vehicle_id"] for r in out["crossings"]}) != len(out["crossings"]):
                raise ValueError(f"duplicate crossing ID {key}")
            if count != [c for c in out["crossings"] if c["counted"]]:
                raise ValueError(f"counting window disagreed {key}")
            source_count = {lane: sum(c["source"] == lane for c in count) for lane in ("M", "R")}
            m = out["metrics"]
            assert (m["main_count"], m["ramp_count"]) == (source_count["M"], source_count["R"])
            for field in FIELDS[:3]:
                assert m[field] == sum(h["ramp_related"] and h["type"] == field[5:] for h in out["hazards"])
            vehicles = [v for v in out["vehicles"] if v["source"] == "R" and 120 <= v["scheduled"] < 720]
            def stage(field):
                return sum(v[field] is not None and 120 <= v[field] < 720 for v in vehicles)
            searches = [r for r in out["decisions"] if r["reason"] == "round4_search"]
            inside = [r for r in searches if 120 <= r["tick"] * config["dt_sim"] < 720]
            metrics.append(dict(run=run.name, seed=seed, arm=arm, shard=record["sha256"],
                 arrivals=record["arrival_sha256"], main_count=source_count["M"], ramp_count=source_count["R"],
                 ramp_outside_window=sum(c["source"]=="R" and not c["counted"] for c in out["crossings"]),
                 window_appointments=len(vehicles), window_admitted=stage("admitted"),
                 window_merged=stage("merged"), window_crossed=stage("crossing"),
                 search_window=len(inside), found_window=sum(r["graph_candidates"]>0 for r in inside),
                 search_outside=len(searches)-len(inside),
                 found_outside=sum(r["graph_candidates"]>0 for r in searches)-sum(r["graph_candidates"]>0 for r in inside),
                 **{k:m[k] for k in FIELDS}))
        base = results["p3"]
        for arm in ARMS[1:]:
            test = results[arm]
            if test["arrivals"] != base["arrivals"]:
                raise ValueError(f"unpaired exogenous arrivals for {run.name} {seed}")
            paired.append(compare_seed(test, base, config))
    current = paired_summary(paired, config)
    expected = {}
    import csv
    with (run / "paired_seeds.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["scenario"] == "near_high":
                expected[int(row["seed"]), row["strategy"]] = row
    for row in paired:
        old = expected[row["seed"], row["strategy"]]
        for key in ("delta_total_flow", "delta_main_count", "delta_ramp_count",
                    "delta_main_delay", "pair_censor_fraction"):
            a, b = row[key], old[key]
            if (a is None) != (b=="") or (a is not None and abs(a-float(b)) > 1e-8):
                raise ValueError(f"paired summary disagreed with frozen seeds {key}: {row['seed']}")
    return metrics, [dict(run=run.name, **r) for r in paired], [dict(run=run.name, **r) for r in current]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    output = args.out
    output.mkdir(parents=True, exist_ok=False)
    hashes = stage_sources(output)
    details = dict(python=sys.version, platform=platform.platform(), processor=platform.processor(),
                   logical_cpus=os.cpu_count(), threads={k:os.environ.get(k) for k in
                   ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS")},
                   packages={p: importlib.metadata.version(p) for p in
                    ("numpy","scipy","scikit-learn","PyYAML","torch","osqp","pytest")})
    reservations = seed_reservations()
    write_json(output / "seed_reservations.json", reservations)
    if any(g["conflicts"] for g in reservations.values()):
        raise ValueError("new seed reservation collides with the historical manifest namespace")
    baseline_config = RUNS / "round4-e2-formal" / "frozen_config.yaml"
    s = yaml.safe_load(baseline_config.read_text(encoding="utf-8"))
    donor, cvae_hash = pinned_cvae(s)
    gmm = RUNS / "round4-e2-formal" / "models/calibrated.pkl"
    expected_gmm = read_json(RUNS / "round4-e2-formal" / "manifest.json")["stages"]["calibrate"]["model"]["sha256"]
    assert fingerprint(gmm) == expected_gmm
    frozen = dict(gmm_sha256=expected_gmm, cvae_sha256=cvae_hash, cvae_path=str(donor),
                  formal_config_sha256=fingerprint(baseline_config),
                  e1_manifest_sha256=fingerprint(donor.parents[1]/"manifest.json"))
    historical_data = read_json(donor.parents[1]/"data_split_manifest.json")["splits"]
    for key, item in historical_data.items():
        original = RUNS / s["baseline_run"] / item["path"]
        assert fingerprint(original) == item["sha256"]
    frozen["data_sha256"] = {k:r["sha256"] for k,r in historical_data.items()}
    write_json(output / "input_manifest.json", dict(environment=details, source_files=hashes, inputs=frozen,
               original_plan_sha256=fingerprint(ROOT / "../output/高速公路匝道汇入控制_Codex第五轮实验执行方案.md")))
    groups = [recalculate(RUNS / name) for name in BASES]
    for filename, i in (("baseline_replay",0),("baseline_pairs",1),("baseline_summary",2)):
        write_csv(output / (filename+".csv"), [r for g in groups for r in g[i]])
    snapshots = read_json(RUNS / "round4-start/baseline/opportunity_snapshots.json")
    selected = [r for r in snapshots if r["snapshot_id"] in
                ("near_high-20004-p1-R0001-210", "near_high-20004-p1-R0001-372",
                 "near_high-20006-p1-R0000-290")]
    if len(selected) != 3:
        raise ValueError("missing historical blockage fixtures")
    short = []
    for seed in (21301,21307,21310):
        main, ego = initial_event("short_ramp", seed, Road(**s["road"]))
        short.append(dict(seed=seed, ego=asdict(ego), main=[asdict(car) for car in main]))
    write_json(output / "replay_fixtures.json", dict(blocked=selected, short_ramp=short,
         source_snapshots_sha256=fingerprint(RUNS / "round4-start/baseline/opportunity_snapshots.json"),
         source_runs={k:fingerprint(RUNS/k/"manifest.json") for k in (*BASES,"round4-e2-formal")}))
    write_json(output / "gate_baseline.json", dict(status="artifacts_verified", paired_seeds=60,
               verified_shards=sum(len(g[0]) for g in groups), reference_tests="separate_run",
               seeds_available=True))
    print(f"[R5-0] verified {sum(len(g[0]) for g in groups)} historical shards; froze 3 blockage and 3 short-ramp fixtures", flush=True)


if __name__ == "__main__":
    main()
