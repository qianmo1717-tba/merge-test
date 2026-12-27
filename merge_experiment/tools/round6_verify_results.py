"""Independent calculation of counts, safety and paired delay from raw shards."""

from collections import Counter
from gzip import open as open_gzip
import json
from math import isclose
from statistics import mean

from merge_exp.cli import fingerprint, read_json, write_json
from merge_exp.metrics import write_csv
from round5_review import csvrows
from round6_audit import RUNS


def verify(out):
    run = RUNS / "round6-recovery"
    manifest = read_json(run / "manifest.json")
    registered = read_json(RUNS / "round6-registration/manifest.json")
    expected = tuple(registered["tasks"])
    assert len(expected) == len(set(expected)) == 80
    assert set(expected) == set(manifest["tasks"])
    summary = {(r["scenario"], int(r["seed"]), r["strategy"]): r for r in csvrows(out / "paired_mainline.csv")}
    rows = []
    for scene, seed in (("near_high", 87101), ("low_high", 87110)):
        arms = {}
        for arm in ("b00", "b01", "b10", "b11"):
            task = f"e3-{scene}-{seed}-{arm}"
            entry = manifest["tasks"][task]
            path = run / entry["path"]
            assert fingerprint(path) == entry["sha256"]
            with open_gzip(path, "rt", encoding="utf8") as file:
                shard = json.load(file)
            vehicles = {r["vehicle_id"]: r for r in shard["vehicles"]}
            arrivals = {a["id"]: a for a in shard["arrivals"]}
            assert len(vehicles) == len(shard["vehicles"]) == len(arrivals)
            assert set(arrivals) == set(vehicles)
            for ident, a in arrivals.items():
                row = vehicles[ident]
                assert a["time"] == row["scheduled"] and a["source"] == row["source"]
            cross = Counter()
            for row in vehicles.values():
                if row["crossing"] is not None and 120 <= row["crossing"] < 720:
                    cross[row["source"]] += 1
            hazards = Counter(h["type"] for h in shard["hazards"] if h["ramp_related"])
            m = shard["metrics"]
            assert m["ramp_count"] == cross["R"] and m["main_count"] == cross["M"]
            assert all(m[f"ramp_{k}"] == hazards[k] for k in ("collision", "out_of_bounds", "gap_violation"))
            unchecked = sum(r["reason"] == "unchecked_first_step" for r in shard["decisions"])
            assert unchecked == m["unchecked_first_steps"]
            arms[arm] = (arrivals, vehicles, cross, hazards, unchecked)
        a0, v0, c0, _, _ = arms["b00"]
        cohort = sorted(ident for ident, a in a0.items() if a["source"] == "M" and 120 <= a["time"] < 720)

        def delay(row):
            return (row["crossing"] if row["crossing"] is not None else 1020) - (
                row["admitted"] if row["admitted"] is not None else 1020)

        for arm, (arrivals, vehicles, cross, hazards, unchecked) in arms.items():
            assert arrivals == a0
            uncensored = [i for i in cohort if vehicles[i]["crossing"] is not None and v0[i]["crossing"] is not None]
            restricted = mean(delay(vehicles[i]) - delay(v0[i]) for i in cohort)
            if arm != "b00":
                row = summary[scene, seed, arm]
                assert isclose(float(row["delta_restricted_main_delay"]), restricted, abs_tol=1e-10)
                assert isclose(float(row["pair_censor_fraction"]), 1 - len(uncensored) / len(cohort), abs_tol=1e-10)
                assert int(row["delta_main_count"]) == cross["M"] - c0["M"]
            rows.append(dict(scene=scene, seed=seed, arm=arm, arrivals=len(arrivals), main_count=cross["M"], ramp_count=cross["R"],
                             main_cohort=len(cohort), main_pair_censored=len(cohort) - len(uncensored),
                             restricted_paired_delay_s=restricted, unchecked_first_steps=unchecked,
                             **{k: hazards[k] for k in ("collision", "out_of_bounds", "gap_violation")}))
    write_csv(out / "independent_seed_checks.csv", rows)
    write_json(out / "gate_verification.json", dict(passed=True, status="pass", tasks=len(expected),
               independent_seed_pairs=2, shards_rescanned=len(rows)))


if __name__ == "__main__":
    verify(RUNS / "round6-review")
