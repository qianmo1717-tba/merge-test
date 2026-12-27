"""Recompute the round-six baseline and freeze the round-seven diagnostic matrix."""

import argparse
from collections import defaultdict
from hashlib import sha256
import importlib.metadata
from math import isclose
import os
from pathlib import Path
import platform
import re
from statistics import mean
import sys

import yaml

from merge_exp.cli import encode, fingerprint, open_shard, read_json, source_files, write_json
from merge_exp.metrics import compare_seed, write_csv
from merge_exp.round5_stop import SAFETY, frozen_labels
from round5_review import csvrows
from round6_audit import seeds_in

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
HIST = RUNS / "round6-recovery"
REVIEW = RUNS / "round6-review"
RESERVATIONS = {"development": list(range(89001, 89011)), "recovery": list(range(89101, 89111)),
                "interaction": list(range(89201, 89231)), "interaction_extension": list(range(89231, 89261)),
                "proxy_development": list(range(89301, 89311)), "proxy_holdout": list(range(89401, 89411)),
                "confirmation": list(range(90001, 90031))}


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def check_hash(path, expected):
    actual = fingerprint(path)
    if actual != expected:
        raise ValueError(f"Hash mismatch: {path} ({actual} != {expected})")


def history_seeds():
    found, checked = set(), []
    patterns = ("*/manifest.json", "*/frozen_config.yaml", "*/seed_reservations.json", "*/seed_registration.json")
    for path in sorted({p for pattern in patterns for p in RUNS.glob(pattern) if not p.parent.name.startswith("round7-")}):
        data = read_json(path) if path.suffix == ".json" else yaml.safe_load(path.read_text(encoding="utf8"))
        found.update(seeds_in(data))
        for section in (data.get("reservations", {}), data if "reservations" in path.name else {}):
            if isinstance(section, dict):
                for item in section.values():
                    if isinstance(item, list):
                        found.update(n for n in item if isinstance(n, int))
            found.update(seeds_in(section))
        if isinstance(data.get("tasks"), (list, dict)):
            for task in data["tasks"]:
                if isinstance(task, str):
                    found.update(int(n) for n in re.findall(r"(?<=-)\d{5}(?=-)", task))
        checked.append(path.relative_to(ROOT).as_posix())
    conflicts = sorted(found & {n for group in RESERVATIONS.values() for n in group})
    if conflicts:
        raise ValueError(f"Round-seven reservations overlap existing seeds: {conflicts}")
    return dict(prior_files_checked=checked, reservations=RESERVATIONS, historical_diagnostics=list(range(87101, 87111)),
                low_diagnostic_seeds=[87101, 87106, 87110], unused_recovery_seeds=RESERVATIONS["recovery"])


def baseline(out):
    out.mkdir(parents=True, exist_ok=True)
    for directory in ("round6-registration", "round6-recovery"):
        assert (RUNS / directory / "manifest.json").is_file()
    registration = read_json(RUNS / "round6-registration/manifest.json")
    manifest = read_json(HIST / "manifest.json")
    check_hash(HIST / "frozen_config.yaml", manifest["config_sha256"])
    assert registration["code"] == manifest["source_files"]
    for relative, digest_value in registration["code"].items():
        check_hash(RUNS / "round6-registration/source" / relative, digest_value)
    for key in ("model", "cvae"):
        asset = manifest["stages"]["calibrate"][key]
        check_hash(HIST / asset["path"], asset["sha256"])
    cases = {r["task"]: r for r in csvrows(REVIEW / "recovery_cases.csv")}
    published = {(r["scenario"], int(r["seed"])): r for r in csvrows(REVIEW / "direct_paired_mainline.csv")}
    published_ramp = {(r["task"], r["vehicle_id"]): r for r in csvrows(REVIEW / "ramp_funnel.csv")}
    published_f = {(r["task"], r["vehicle_id"], int(r["tick"])) for r in csvrows(REVIEW / "fallback_funnel.csv")
                   if r["shift_started"] == "True"}
    assert read_json(REVIEW / "gate_recovery.json")["passed"] is False
    assert set(registration["tasks"]) == set(manifest["tasks"]) == set(cases) and len(cases) == 80
    arms, rows, ledger, first_events, main = defaultdict(dict), [], [], [], []
    for task, meta in sorted(manifest["tasks"].items()):
        assert meta["status"] == "success"
        check_hash(HIST / meta["path"], meta["sha256"])
        shard = open_shard(HIST, meta)
        m = shard["metrics"]
        scene, seed, arm = m["scenario"], m["seed"], m["strategy"]
        assert digest(shard["arrivals"]) == meta["arrival_sha256"] == registration["arrival_hashes"][f"{scene}-{seed}"]
        counted = [c for c in shard["crossings"] if 120 <= c["time"] < 720]
        assert len({c["vehicle_id"] for c in counted}) == len(counted)
        assert [c for c in shard["crossings"] if c["counted"]] == counted
        assert m["main_count"] == sum(c["source"] == "M" for c in counted)
        assert m["ramp_count"] == sum(c["source"] == "R" for c in counted)
        ramps = [v for v in shard["vehicles"] if v["source"] == "R"]
        chain = sum(all(v[k] is not None and 120 <= v[k] < 720 for k in ("scheduled", "admitted", "merged", "crossing"))
                    for v in ramps)
        assert chain == int(cases[task]["chain"]) and m["ramp_count"] == int(cases[task]["ramp_count"])
        timed = {(d["ego_id"], d["tick"]): d for d in shard["decisions"] if d["reason"] == "round4_shift" and d["executed"]}
        first = None
        for trip in sorted((v for v in ramps if v["merge_start"] is not None), key=lambda v: v["merge_start"]):
            tick = round(trip["merge_start"] / 0.1)
            event = timed[trip["vehicle_id"], tick]
            path = "direct" if event["candidate"].endswith(":direct_backup") else "graph"
            original = published_ramp[task, trip["vehicle_id"]]
            assert original["path"] == path
            assert (path == "direct") == ((task, trip["vehicle_id"], tick) in published_f)
            if trip["merge_start"] >= 720 and first is None:
                first = dict(scene=scene, seed=seed, arm=arm, vehicle_id=trip["vehicle_id"], path=path,
                             shift_s=trip["merge_start"], merge_s=trip["merged"], crossing_s=trip["crossing"],
                             front=event["front_id"], rear=event["rear_id"], candidate=event["candidate"])
        if first:
            first_events.append(first)
        rows.append(dict(task=task, scene=scene, seed=seed, arm=arm, chain=chain, ramp=m["ramp_count"],
                         main=m["main_count"], window_starts=sum(v["merge_start"] is not None and 120 <= v["merge_start"] < 720 for v in ramps),
                         **{key: m[key] for key in SAFETY}))
        ledger.append(dict(task=task, shard=meta["path"], sha256=meta["sha256"], arrival_sha256=meta["arrival_sha256"]))
        if arm in ("b10", "b11"):
            arms[scene, seed][arm] = shard
    for (scene, seed), pair in sorted(arms.items()):
        assert pair["b11"]["arrivals"] == pair["b10"]["arrivals"]
        result = compare_seed(pair["b11"], pair["b10"], registration["configuration"])
        ref = published[scene, seed]
        assert isclose(float(ref["delta_restricted_main_delay"]), result["delta_restricted_main_delay"], abs_tol=1e-10)
        main.append(result)
    high = [r for r in first_events if r["scene"] == "near_high" and r["arm"] == "b11"]
    low_b11 = [r for r in rows if r["scene"] == "low_high" and r["arm"] == "b11"]
    low_b10 = [r for r in rows if r["scene"] == "low_high" and r["arm"] == "b10"]
    low = {k: sum(r[k] for r in low_b11) - sum(r[k] for r in low_b10) for k in ("chain", "ramp", "main")}
    assert len(high) == 10 and all(r["path"] == "direct" for r in high)
    assert (round(min(r["shift_s"] for r in high), 1), round(max(r["shift_s"] for r in high), 1)) == (732.4, 738.2)
    assert low == dict(chain=23, ramp=68, main=0)
    low_delay = mean(r["delta_restricted_main_delay"] for r in main if r["scenario"] == "low_high")
    labels = frozen_labels(ROOT)
    assert len(labels) == 30 and list(labels.values()).count("initially_feasible") == 22
    exemplars = RUNS / "round6-diagnosis/exemplar_snapshots.json"
    inputs = [HIST / "manifest.json", HIST / "frozen_config.yaml", RUNS / "round6-registration/manifest.json", exemplars,
              RUNS / "round6-diagnosis/gate_corridor.json", RUNS / "round6-alignment/handoff_regression.csv", ROOT / "run.ps1"]
    inputs.extend(REVIEW / f for f in ("recovery_cases.csv", "ramp_funnel.csv", "fallback_funnel.csv",
                                      "direct_paired_mainline.csv", "gate_recovery.json"))
    for name, data in (("historical_shards", ledger), ("historical_seed_counts", rows),
                       ("historical_first_service", first_events), ("historical_mainline_pairs", main),
                       ("safety_roster", [dict(seed=k, stratum=v) for k, v in labels.items()])):
        write_csv(out / f"{name}.csv", data)
    write_json(out / "seed_registration.json", history_seeds())
    write_json(out / "gate_baseline.json", dict(status="pass", passed=True, shards=80,
               near_followup_first_direct_seeds=len(high), near_followup_first_range_s=[732.4, 738.2],
               low_high_b11_minus_b10=low, low_high_restricted_delay_delta_s=low_delay,
               short_ramp_initially_feasible=22, short_ramp_strata=8, handoff_seeds=[85006, 85009],
               source_sha256=registration["code"], current_source=source_files(),
               files={p.relative_to(ROOT).as_posix(): fingerprint(p) for p in inputs}, interpreter=sys.version,
               platform=platform.platform(), python=sys.executable,
               packages={k: importlib.metadata.version(k) for k in ("numpy", "scipy", "osqp", "scikit-learn")},
               threads={k: os.environ.get(k) for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")},
               budgets_ms=[45, 170, 185, 200]))
    print(f"R7-0 verified 80 shards; first near-high direct starts 732.4–738.2 s, low delay {low_delay:.6f} s", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", default=RUNS / "round7-diagnosis", type=Path)
    baseline(p.parse_args().out)
