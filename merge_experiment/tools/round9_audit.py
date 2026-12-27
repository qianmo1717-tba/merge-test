"""Round 9 historical reconciliation using read-only Round 8 inputs."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import platform
import re
import sys
import yaml

from merge_exp.cli import fingerprint, open_shard, read_json, source_files, write_json
from merge_exp.metrics import write_csv
from merge_exp.round5_stop import SAFETY
from round5_review import csvrows
from round7_develop import load_gzip
from round8_audit import ROOT, RUNS, check_hash, digest
from round8_pilot import focal_outcomes

OUT = RUNS / "round9-diagnosis"
BASE = RUNS / "round8-recovery"
FROZEN = RUNS / "round8-registration"
RANGES = {
    "development": (93001, 93010), "recovery": (93101, 93110),
    "micro_development": (93201, 93210), "micro_holdout": (93301, 93320),
    "continuous_equal_service": (93351, 93360), "interaction": (93401, 93430),
    "interaction_supplement": (93501, 93530), "confirmation": (94001, 94030),
}


def register(out):
    used = defaultdict(list)
    pattern = re.compile(r"(?<![A-Za-z0-9.])(9[234]\d{3})(?![A-Za-z0-9.])")
    names = ("*manifest*.json", "*registr*.json", "*reserv*.json", "frozen_config.yaml")
    files = {p for name in names for p in RUNS.glob(f"*/{name}") if not p.parent.name.startswith("round9-")}
    files.update(p for p in (ROOT / "configs").glob("*.yaml") if not p.name.startswith("round9_"))
    def matching(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from matching(key)
                yield from matching(item)
        elif isinstance(value, list):
            for item in value:
                yield from matching(item)
        elif isinstance(value, int):
            yield value
        elif isinstance(value, str):
            yield from map(int, pattern.findall(value))

    for p in sorted(files):
        payload = yaml.safe_load(p.read_text(encoding="utf-8-sig")) if p.suffix == ".yaml" else read_json(p)
        for seed in set(matching(payload)):
            used[seed].append(p.relative_to(ROOT).as_posix())
    ranges = {name: list(range(lo, hi + 1)) for name, (lo, hi) in RANGES.items()}
    intended = {s for group in ranges.values() for s in group}
    assert len(intended) == sum(map(len, ranges.values()))
    if intended.intersection(used):
        raise ValueError({s: used[s] for s in intended.intersection(used)})
    path = out / "seed_registration.json"
    record = dict(reserved=ranges, historical=list(range(91101, 91111)), checked=len(files),
                  checks={p.relative_to(ROOT).as_posix(): fingerprint(p) for p in sorted(files)},
                  observation="current full-road occupancy; local sensitivity separate",
                  cutoffs_ms=[28, 45, 170, 185, 200], physical_dt=.1, control_dt=.2,
                  count_window=[120, 720], continuous_arrivals_until=1020)
    if path.exists():
        assert read_json(path) == record
    else:
        write_json(path, record)


def is_window(t):
    return t is not None and 120 <= t < 720


def micro_baseline(out):
    folder = RUNS / "round8-equal-service"
    roster = read_json(folder / "service_registration.json")["roster"]
    rows = {r["unit"]: r for r in csvrows(folder / "service_fulfillment.csv")}
    ledger = csvrows(folder / "run_ledger.csv")
    assert {r["unit"] for r in roster} == set(rows)
    holdout = [r for r in rows.values() if r["split"] == "holdout"]
    assert len(holdout) == 20
    assert sum(int(r["candidate_count"]) >= 2 for r in holdout) == 5
    for entry in ledger:
        p = folder / entry["file"]
        check_hash(p, entry["sha256"])
        raw = load_gzip(p)
        assert raw["h0"]["arrivals"] == raw["h1"]["arrivals"]
        assert digest(raw["h0"]["arrivals"]) == entry["arrival_sha256"]
    assert not any(r["comparable"] == "True" for r in holdout)
    write_csv(out / "historical_micro_ledger.csv", ledger)
    return dict(registered=len(roster), hashed_pairs=len(ledger), holdout=len(holdout),
                holdout_two_candidates=5, holdout_equal_service=0)


def audit(out):
    out.mkdir(parents=True, exist_ok=True)
    register(out)
    reg = read_json(FROZEN / "manifest.json")
    manifest = read_json(BASE / "manifest.json")
    assert len(reg["tasks"]) == 80 and set(reg["tasks"]) == set(manifest["tasks"])
    assert reg["source"] == manifest["source_files"]
    for path, sha in reg["source"].items():
        check_hash(FROZEN / "source" / path, sha)
    for item in ("model", "cvae"):
        artifact = manifest["stages"]["calibrate"][item]
        check_hash(BASE / artifact["path"], artifact["sha256"])
    check_hash(BASE / "frozen_config.yaml", manifest["config_sha256"])

    published = {r["task"]: r for r in csvrows(RUNS / "round8-review/seed_metrics.csv")}
    ledgers, counts, booked_rows, relays = [], [], [], []
    pairs = defaultdict(set)
    for task, entry in sorted(manifest["tasks"].items()):
        assert entry["status"] == "success"
        check_hash(BASE / entry["path"], entry["sha256"])
        raw = open_shard(BASE, entry)
        m = raw["metrics"]
        scene, seed, arm = (m[k] for k in ("scenario", "seed", "strategy"))
        sha = digest(raw["arrivals"])
        assert sha == entry["arrival_sha256"] == reg["arrivals"][f"{scene}-{seed}"]
        pairs[scene, seed].add(sha)
        arrivals = {a["id"]: a for a in raw["arrivals"]}
        trips = {r["vehicle_id"]: r for r in raw["vehicles"]}
        assert len(trips) == len(raw["vehicles"]) == len(arrivals) == len(raw["arrivals"])
        assert set(trips) == set(arrivals)
        assert all(trips[k]["scheduled"] == a["time"] for k, a in arrivals.items())
        expected = {(r["vehicle_id"], r["source"], r["crossing"]) for r in trips.values()
                    if r["crossing"] is not None}
        actual = {(r["vehicle_id"], r["source"], r["time"]) for r in raw["crossings"]}
        assert expected == actual and len(actual) == len(raw["crossings"])
        ramp = sorted((r for r in trips.values() if r["source"] == "R"),
                      key=lambda r: (r["scheduled"], r["vehicle_id"]))
        admitted = [i for i,r in enumerate(ramp) if r["admitted"] is not None]
        assert admitted == list(range(len(admitted)))
        assert [ramp[i]["admitted"] for i in admitted] == sorted(ramp[i]["admitted"] for i in admitted)
        paths = focal_outcomes(raw, 1020)
        indexed = {r["ego_id"]: r for r in paths}
        near_window = [r for r in paths if r["proved_relay"] and is_window(r["merge_s"])
                       and is_window(r["next_actual_admission_s"])]
        assert len(near_window) == int(published[task]["true_queued_relay"])
        for i, r in enumerate(ramp):
            if r["admitted"] is not None:
                assert r["scheduled"] <= r["admitted"] + 1e-8
            row = indexed.get(r["vehicle_id"])
            if row is not None:
                assert row["next_id"] == (ramp[i + 1]["vehicle_id"] if i + 1 < len(ramp) else None)
            booked_rows.append(dict(task=task, **r, booking_cohort="pre_window" if r["scheduled"] < 120 else
                                    "window" if is_window(r["scheduled"]) else "continued"))
            if row and row["proved_relay"] and arm in ("w10", "w11"):
                third = ramp[i + 2] if i + 2 < len(ramp) else {}
                second = ramp[i + 1]
                relays.append(dict(task=task, **row, e2_start_s=second["merge_start"], e2_merge_s=second["merged"],
                                   e2_cross_s=second["crossing"], e3_id=third.get("vehicle_id"),
                                   e3_scheduled_s=third.get("scheduled"), e3_entry_s=third.get("admitted")))
        new = [r for r in ramp if is_window(r["scheduled"])]
        crossed = [r for r in ramp if is_window(r["crossing"])]
        full = sum(all(is_window(r[k]) for k in ("scheduled", "admitted", "merged", "crossing")) for r in ramp)
        main = sum(source == "M" and is_window(t) for _, source, t in actual)
        assert len(crossed) == m["ramp_count"] == int(published[task]["ramp_count"])
        assert main == m["main_count"] == int(published[task]["main_count"])
        assert full == int(published[task]["window_chain"])
        counts.append(dict(task=task, scene=scene, seed=seed, arm=arm, new_bookings=len(new),
                           new_admitted=sum(is_window(r["admitted"]) for r in new), full_chain=full, ramp_cross=len(crossed),
                           old_cross=sum(r["scheduled"] < 120 for r in crossed), main_cross=main, relays=len(near_window),
                           **{k: m[k] for k in SAFETY}))
        ledgers.append(dict(task=task, file=entry["path"], sha256=entry["sha256"], arrivals_sha256=sha))
        if (scene, seed, arm) == ("low_high", 91107, "w11"):
            safety = [h for h in raw["hazards"] if h["ramp_related"]]
            assert len(safety) == 1 and safety[0]["vehicle_ids"] == "M0061|R0009"
            assert abs(safety[0]["time"] - 286.7) < 1e-8 and safety[0]["type"] == "gap_violation"
            decisions = [r for r in raw["decisions"] if 2844 <= r["tick"] <= 2867 and r["ego_id"] == "R0009"]
            assert any(r["reason"] == "guard_no_safe_action" and r["tick"] == 2866 for r in decisions)
            write_json(out / "historical_safety_event.json", dict(trip=trips["R0009"], hazard=safety[0],
                                                                  decisions=decisions, source=entry))
        if (scene, seed, arm) == ("near_high", 91105, "w11"):
            chain = [trips[f"R000{i}"] for i in (6, 7, 8)]
            assert chain[0]["merged"] == chain[1]["admitted"] == 529.2
            assert chain[1]["merge_start"] is None and chain[2]["admitted"] is None
            marks = [r for r in raw["decisions"] if r["ego_id"] == "R0007"]
            write_json(out / "historical_minimum_counterexample.json",
                       dict(trips=chain, stop_s=1020, decisions=Counter(r["reason"] for r in marks),
                            opening_decisions=marks[:8], last_decision=marks[-1], source=entry))

    assert all(len(h) == 1 for h in pairs.values()) and len(pairs) == 20
    by_arm = {}
    for arm in ("w00", "w01", "w10", "w11"):
        selected = [r for r in counts if r["scene"] == "near_high" and r["arm"] == arm]
        assert sum(r["new_bookings"] for r in selected) == 661
        assert sum(r["new_admitted"] for r in selected) == 0
        assert sum(r["ramp_cross"] for r in selected) == sum(r["old_cross"] for r in selected)
        by_arm[arm] = {k: sum(r[k] for r in selected) for k in ("new_bookings", "new_admitted", "old_cross", "relays")}
    assert [by_arm[a]["old_cross"] for a in ("w10", "w11")] == [13, 22]
    assert [by_arm[a]["relays"] for a in ("w10", "w11")] == [13, 23]
    micro = micro_baseline(out)
    for name, rows in (("historical_run_ledger", ledgers), ("historical_cohorts", counts),
                       ("historical_ramp_trips", booked_rows), ("historical_relay_chains", relays)):
        write_csv(out / f"{name}.csv", rows)
    write_json(out / "gate_baseline.json",
               dict(status="pass", passed=True, historical_shards=len(ledgers), paired_schedules=len(pairs),
                    historical_near_high=by_arm, micro=micro, source=reg["source"], current_source=source_files(),
                    frozen_config_sha256=manifest["config_sha256"], platform=platform.platform(), python=sys.version))
    print(f"R9-0 passed: {len(ledgers)} verified continuous shards, {micro['hashed_pairs']} micro pairs", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    audit(args.out.resolve())

