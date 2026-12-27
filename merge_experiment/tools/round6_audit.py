"""Read-only verification and same-state diagnostics for the round-six experiments."""

import argparse
import ast
from collections import Counter, defaultdict
from pathlib import Path
import platform
import sys

from merge_exp.cli import fingerprint, read_json, source_files, write_json
from merge_exp.metrics import write_csv
from round5_review import actual_results, csvrows, decide

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
POSITIVE = "low_high-85009-R0010-1216"
SWEEP_FAILURE = "low_high-85004-R0000-156"
ROSTER = {
    "development": range(87001, 87011),
    "recovery": range(87101, 87111),
    "interaction": range(87201, 87231),
    "interaction_extension": range(87231, 87261),
    "proxy_development": range(87301, 87311),
    "proxy_holdout": range(87401, 87411),
    "confirmation": range(88001, 88031),
}


def check_hash(path, expected):
    actual = fingerprint(path)
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {path}: {actual} != {expected}")


def history_searches():
    events = csvrows(RUNS / "round5-recovery/candidate_audit.csv")
    groups = defaultdict(Counter)
    for row in events:
        tick = int(row["tick"])
        if not row["task_id"].startswith("e3-") or not 1200 <= tick < 7200:
            continue
        counts = groups[row["scene"], row["arm"]]
        if row["reason"] == "round4_search":
            n = int(row["graph_candidates"])
            cut = ast.literal_eval(row["graph_counts"])["budget_exhausted"]
            counts.update(dict(searches=1, nonempty=int(n > 0), empty=int(n == 0), candidates=n,
                               budget_exhausted=int(cut), empty_budget_exhausted=int(cut and n == 0)))
        if row["reason"] in ("round4_plan", "round4_shift", "round4_shift_rejected", "round4_deadline"):
            counts[row["reason"]] += 1
    keys = sorted(set().union(*groups.values()))
    return [dict(scene=scene, arm=arm, **{k: counts[k] for k in keys})
            for (scene, arm), counts in sorted(groups.items())]


def seeds_in(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "seed" and isinstance(item, int):
                yield item
            if key.endswith("seeds") and isinstance(item, list):
                yield from (n for n in item if isinstance(n, int))
            yield from seeds_in(item)
    if isinstance(value, list):
        for item in value:
            yield from seeds_in(item)


def register_seeds():
    import yaml

    requested = set().union(*ROSTER.values())
    found = defaultdict(list)
    paths = sorted(p for pattern in ("*/manifest.json", "*/frozen_config.yaml", "*/seed_reservations.json")
                   for p in RUNS.glob(pattern) if not p.parent.name.startswith("round6-"))
    for path in paths:
        data = read_json(path) if path.suffix == ".json" else yaml.safe_load(path.read_text(encoding="utf8"))
        seeds = set(seeds_in(data))
        tasks = data.get("tasks")
        if isinstance(tasks, dict):
            for task in tasks:
                seeds.update(int(part) for part in task.split("-") if part.isdigit())
        for overlap in requested & seeds:
            found[overlap].append(path.relative_to(ROOT).as_posix())
    if found:
        raise ValueError(f"proposed seeds conflict with history: {dict(found)}")
    return dict(checked_files=[p.relative_to(ROOT).as_posix() for p in paths],
                reservations={key: list(value) for key, value in ROSTER.items()},
                retained_round5_confirmation=list(range(86001, 86031)),
                recovery_namespaces=["near_high", "low_high"], used_round6_seeds=[])


def candidate_roster():
    lookup = {}
    batches = {name: RUNS / ("round5-candidate-" + name) for name in ("guarded", "mpc")}
    for name, folder in batches.items():
        manifest = read_json(folder / "manifest.json")
        for artifact, digest in manifest["artifacts"].items():
            check_hash(folder / artifact, digest)
        for row in csvrows(folder / "candidate_replay.csv"):
            key = (row["snapshot_id"], row["candidate_id"])
            lookup.setdefault(key, {})[name] = row
    rows = []
    for (shot, candidate), entry in sorted(lookup.items()):
        src = entry.get("mpc") or entry["guarded"]
        rows.append(dict(snapshot_id=shot, candidate_id=candidate, guarded="guarded" in entry,
                         mpc="mpc" in entry, origin=src["origin"], qp_status=src.get("qp_status"),
                         verified=src["verified"] == "True", positive=shot == POSITIVE,
                         sweep_failure=src.get("physical_path_passed") == "False" and src.get("qp_status") == "solved",
                         actual_rear_margin_m=src.get("actual_rear_margin_m")))
    assert sum(row["guarded"] for row in rows) == 68
    assert sum(row["mpc"] for row in rows) == 69
    assert sum(row["qp_status"] == "inconsistent_bounds" for row in rows) == 52
    assert sum(row["verified"] for row in rows) == 1
    shots = read_json(batches["mpc"] / "snapshots.json")
    assert len(shots) == 116
    return rows, [s for s in shots if s["snapshot_id"] in (POSITIVE, SWEEP_FAILURE)]


def baseline(out):
    out.mkdir(parents=True, exist_ok=True)
    reg = read_json(RUNS / "round5-recovery-registration/manifest.json")
    stop = read_json(RUNS / "round5-stop/source_archive.json")
    provenance = []
    for run, archive in (("round5-recovery-registration", reg["code"]), ("round5-stop", stop["source_files"])):
        for rel, digest in archive.items():
            check_hash(RUNS / run / "source" / rel, digest)
            provenance.append(dict(run=run, file=rel, sha256=digest))
    for run in ("round5-stop", "round5-recovery"):
        manifest = read_json(RUNS / run / "manifest.json")
        check_hash(RUNS / run / "frozen_config.yaml", manifest["config_sha256"])
    ledger = csvrows(RUNS / "round5-review/run_ledger.csv")
    shards = [r for r in ledger if r["status"] == "success"]
    for row in shards:
        check_hash(RUNS / row["run"] / row["shard"], row["sha256"])
    audit = read_json(RUNS / reg["candidate_audit_run"] / "manifest.json")
    cases, safety, restart, arrivals, mains = actual_results(RUNS / "round5-recovery", reg)
    gate, pairs = decide(cases, safety, restart, audit)
    assert gate == read_json(RUNS / "round5-review/gate_recovery.json")
    searches = history_searches()
    d11 = [row for row in searches if row["arm"] == "d11"]
    assert sum(r["empty"] for r in d11) == 11305
    assert sum(r["empty_budget_exhausted"] for r in d11) == 3091
    roster, exemplars = candidate_roster()
    short = [r for r in csvrows(RUNS / "round5-stop/stop_replay.csv") if r["arm"] == "l2"]
    assert len(short) == 30 and sum(r["frozen_initial_class"] == "initially_feasible" for r in short) == 22
    for name, rows in (("archive_sources", provenance), ("verified_historical_shards", shards),
                       ("historical_searches", searches), ("historical_recovery_cases", cases),
                       ("historical_recovery_pairs", pairs), ("historical_arrival_pairs", arrivals),
                       ("historical_mainline_pairs", mains), ("specialist_candidates", roster),
                       ("short_ramp_roster", short)):
        write_csv(out / f"{name}.csv", rows)
    write_csv(out / "historical_handoff_cases.csv",
              csvrows(RUNS / "round5-recovery-registration/admission_handoff_replay.csv"))
    write_json(out / "exemplar_snapshots.json", exemplars)
    write_json(out / "historical_recovery_gate.json", gate)
    write_json(out / "seed_registration.json", register_seeds())
    write_json(out / "baseline_manifest.json", dict(
        status="pass", shards_verified=len(shards), registered_sources=len(provenance),
        current_source=source_files(), current_matches_formal=source_files() == reg["code"],
        python=sys.version, interpreter=sys.executable, platform=platform.platform(),
        packages=(RUNS / "round5-recovery/requirements-lock.txt").read_text(encoding="utf8"),
        frozen_config=reg["configuration_sha256"],
        replay_order=[dict(snapshot_id=r["snapshot_id"], candidate_id=r["candidate_id"])
                      for r in sorted(roster, key=lambda x: (not x["verified"], not x["sweep_failure"],
                                                            x["snapshot_id"], x["candidate_id"])) if r["mpc"]],
        inputs={p.relative_to(ROOT).as_posix(): fingerprint(p) for p in (
            RUNS / "round5-candidate-mpc/snapshots.json", RUNS / "round5-candidate-guarded/snapshots.json",
            RUNS / "round5-recovery-registration/manifest.json", RUNS / "round5-stop/gate_stop.json")}))
    print(f"R6-0 verified {len(shards)} historical shards, {len(provenance)} archived source files and {len(roster)} candidate keys",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--phase", choices=("baseline", "corridor", "search", "all"), default="all")
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.phase in ("baseline", "all"):
        baseline(args.out)
    if args.phase in ("corridor", "search", "all"):
        from round6_replay import run_corridor, run_search

        if args.phase in ("corridor", "all"):
            run_corridor(args.out, args.workers)
        if args.phase in ("search", "all"):
            run_search(args.out, args.workers)


if __name__ == "__main__":
    main()
