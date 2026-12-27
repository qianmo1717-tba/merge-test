"""Round 11 read-only baseline check. Standard library only, no simulation."""
import csv
import json
from pathlib import Path
from collections import Counter
from statistics import mean, median

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "merge_experiment"
R = ROOT / "runs" / "round10-review"
P = json.loads((HERE / "round11_protocol.json").read_text(encoding="utf-8-sig"))


def read(name):
    with (R / name).open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def check(tag, got, expected):
    if got != expected:
        raise ValueError(f"{tag}: got {got!r}, expected {expected!r}")
    print(f"OK {tag} = {got}")


def window(v):
    return bool(v) and 120 <= float(v) < 720


def plan():
    blocks = {k: set(range(a, b + 1)) for k, (a, b) in P["seed_ranges_inclusive"].items()}
    check("internal seed overlap", sum(map(len, blocks.values())) - len(set().union(*blocks.values())), 0)
    for stage, spec in P["design"].items():
        if "arms" in spec:
            multiple = 2 if stage in ("recovery", "develop", "continuous") else len(spec.get("conditions", [1]))
            block = "development" if stage == "develop" else stage
            check(stage, len(blocks[block]) * multiple * len(spec["arms"]), spec["tasks"])
    check("reserved F pairs", len(blocks["confirm"]), P["stats"]["confirm_pairs"])
    check("historical links", [n for n in range(2, 11) if not (ROOT / "runs" / f"round{n}-review" / "report.md").is_file()], [])


def baseline():
    jobs = {f"{s}-{n}-{a}": [] for s in ("near_high", "low_high")
            for n in range(103001, 103011) for a in ("A1", "AP")}
    for r in read("vehicle_funnel.csv"):
        if r["task"] in jobs and r["source"] == "R":
            jobs[r["task"]].append(r)
    totals = {}
    heads = {}
    for task, rows in jobs.items():
        scene, seed, arm = task.split("-")
        check_ids = {r["id"] for r in rows}
        if not rows or len(check_ids) != len(rows):
            raise ValueError(f"missing or duplicate IDs: {task}")
        new = [v for v in rows if window(v["scheduled"])]
        c = totals.setdefault((scene, arm), Counter())
        c["booked"] += len(new)
        for field in ("admitted", "head", "merged", "crossing"):
            c[field] += sum(window(v[field]) for v in new)
        completed = sum(all(window(v[k]) for k in ("admitted", "start", "merged", "crossing")) for v in new)
        c["chain"] += completed
        c["seeds"] += int(completed > 0)
        c["all_cross"] += sum(window(v["crossing"]) for v in rows)
        x = [min(300, float(v["merged"] or 1020) - float(v["head"])) for v in rows if window(v["head"])]
        if x:
            heads[scene, seed, arm] = mean(x)
    fields = ("booked", "admitted", "head", "merged", "crossing", "chain", "seeds", "all_cross")
    check("R10 near_high AP " + "/".join(fields), [totals["near_high", "AP"][k] for k in fields],
          [697, 72, 0, 0, 0, 0, 0, 5])
    check("R10 near_high A1", [totals["near_high", "A1"][k] for k in fields], [697, 0, 0, 0, 0, 0, 0, 5])
    for arm, ref in (("A1", [59, 8, 110]), ("AP", [48, 8, 99])):
        check(f"R10 low_high {arm} chain/seeds/all_cross", [totals["low_high", arm][k] for k in fields[-3:]], ref)
    for s, ref in (("near_high", [4, 0.0]), ("low_high", [10, 2.03])):
        pairs = [v - heads[t, n, "A1"] for (t, n, a), v in heads.items()
                 if t == s and a == "AP" and (t, n, "A1") in heads]
        check("R10 " + s + " head pairs/median", [len(pairs), round(median(pairs), 3)], ref)
    near = [v for v in read("service_intervals.csv") if v["stage"] == "admission" and
            v["scene"] == "near_high" and v["arm"] == "AP"]
    check("R10 launch checks/empty/order/dynamic/launch", [sum(int(v[k]) for v in near) for k in
          ("launch_checks", "empty_band", "order", "dynamic", "launch")], [663, 457, 106, 90, 10])
    pairs = [v for v in read("event_pairs.csv") if v["contrast"] == "C4-C3"]
    losses = [v for v in pairs if float(v["completion_delta"]) < 0]
    check("R10 C4-C3 pairs/losses/net", [len(pairs), len(losses), sum(float(v["completion_delta"]) for v in pairs)], [180, 13, -13])
    check("R10 loss class", sorted({r["scenario"] for r in losses}), ["switch_gap"])
    print("DEVELOPMENT ONLY: " + ",".join(v["seed"] for v in losses))
    branches = [v for v in read("branch_paths.csv") if v["arm"] == "C4"]
    check("R10 C4 combinations", len(branches), 1822)
    check("R10 C4 split flags", {v["differentiated"].lower() for v in branches}, {"false"})


if __name__ == "__main__":
    plan()
    baseline()
    print("PASS: plan arithmetic and selected R10 tables only. No R11 trial has run.")
