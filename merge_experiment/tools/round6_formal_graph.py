"""Aggregate the formal graph search denominator and B00 historical comparison."""

import ast
from collections import Counter, defaultdict

import numpy as np

from merge_exp.cli import open_shard, read_json
from merge_exp.metrics import compare_seed, interval, write_csv
from round5_review import csvrows
from round6_audit import RUNS


def summarize(out):
    rows = defaultdict(Counter)
    for r in csvrows(RUNS / "round6-recovery/candidate_audit.csv"):
        if not r["task_id"].startswith("e3-") or not 1200 <= int(r["tick"]) < 7200:
            continue
        group = rows[r["scene"], r["arm"]]
        if r["reason"] == "round4_search":
            details = ast.literal_eval(r["graph_counts"])
            group.update(searches=1, nonempty=int(int(r["graph_candidates"]) > 0),
                         candidate_count=int(r["graph_candidates"]), budget_exhausted=int(details["budget_exhausted"]),
                         checked=details.get("corridor_checked", 0), corridor_rejected=details.get("corridor_conflict", 0),
                         pending_qp=details.get("corridor_pending_mpc", 0))
        if r["reason"] == "round4_plan":
            group["plans"] += 1
        if r["reason"] == "round4_deadline":
            group["deadlines"] += 1
        if r["reason"] in ("round4_shift", "round4_shift_rejected"):
            route = "direct" if r["candidate"].endswith(":direct_backup") else "graph"
            group[f'{route}_starts' if r["reason"] == "round4_shift" and r["executed"] == "True"
                  else f'{route}_rejected'] += 1
    metrics = ("searches", "nonempty", "candidate_count", "budget_exhausted", "checked", "corridor_rejected", "pending_qp",
               "plans", "deadlines", "graph_starts", "graph_rejected", "direct_starts", "direct_rejected")
    result = [dict(scene=s, arm=a, **{k: group[k] for k in metrics}) for (s, a), group in sorted(rows.items())]
    write_csv(out / "formal_search_funnel.csv", result)
    return result


def compare_direct_mainline(out):
    path = RUNS / "round6-recovery"
    reg = read_json(RUNS / "round6-registration/manifest.json")
    cfg = reg["configuration"]
    tasks = read_json(path / "manifest.json")["tasks"]
    pairs, grouped = [], defaultdict(list)
    for label in sorted(reg["arrival_hashes"]):
        conditional = open_shard(path, tasks[f"e3-{label}-b11"])
        baseline = open_shard(path, tasks[f"e3-{label}-b10"])
        row = compare_seed(conditional, baseline, cfg)
        pairs.append(dict(contrast="B11-B10", **row))
        grouped[row["scenario"]].append(row)
    rng = np.random.default_rng(cfg["bootstrap_seed"])
    metrics = ("delta_main_count", "delta_main_delay", "delta_restricted_main_delay", "delta_main_entrance_wait",
               "delta_end_to_end", "pair_censor_fraction")
    summary = [dict(scene=scene, contrast="B11-B10", metric=k,
                    **interval([r[k] for r in rows], rng, cfg["bootstrap_draws"]))
               for scene, rows in sorted(grouped.items()) for k in metrics]
    write_csv(out / "direct_paired_mainline.csv", pairs)
    write_csv(out / "direct_mainline_effects.csv", summary)
    return summary
