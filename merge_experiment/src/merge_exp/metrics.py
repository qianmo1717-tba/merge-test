"""Paired outcomes, censoring, bootstrap intervals and experiment figures."""

import csv
import json
from collections import defaultdict
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from .belief import yield_probability
from .offline import loss


def write_csv(path, rows):
    rows = list(rows)
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def finite(values):
    return np.asarray([v for v in values if v is not None and np.isfinite(v)], dtype=float)


def interval(values, rng, draws, family=3):
    vals = finite(values)
    row = dict(n=len(vals), estimate=float(vals.mean()) if len(vals) else None)
    if len(vals) < 2:
        return dict(row, lower=None, upper=None, lower_one_sided=None, upper_one_sided=None)
    means = vals[rng.integers(0, len(vals), size=(draws, len(vals)))].mean(axis=1)
    q = np.quantile(means, [0.025, 0.975, 0.05 / family, 1 - 0.05 / family])
    return dict(row, lower=q[0], upper=q[1], lower_one_sided=q[2], upper_one_sided=q[3])


def compare_seed(test, base, settings):
    begin = settings["warmup"]
    end = begin + settings["count_time"]
    follow_end = end + settings["followup"]
    m, b = test["metrics"], base["metrics"]
    cohort = [{r["vehicle_id"]: r for r in out["vehicles"] if r["source"] == "M"
               and begin <= r["scheduled"] < end} for out in (test, base)]
    assert cohort[0].keys() == cohort[1].keys()
    uncensored, restricted, end_to_end, entrance = [], [], [], []
    for a, z in zip(cohort[0].values(), cohort[1].values()):
        assert a["vehicle_id"] == z["vehicle_id"] and a["scheduled"] == z["scheduled"]
        if a["crossing"] is not None and z["crossing"] is not None:
            uncensored.append((a["crossing"] - a["admitted"]) - (z["crossing"] - z["admitted"]))
            end_to_end.append(a["crossing"] - z["crossing"])
        entrances = [row["admitted"] if row["admitted"] is not None else follow_end for row in (a, z)]
        times = [row["crossing"] if row["crossing"] is not None else follow_end for row in (a, z)]
        restricted.append((times[0] - entrances[0]) - (times[1] - entrances[1]))
        entrance.append(entrances[0] - entrances[1])
    n = len(cohort[0])
    mean = lambda a: float(np.mean(a)) if a else None
    return dict(
        scenario=m["scenario"], seed=m["seed"], strategy=m["strategy"],
        delta_total_flow=m["total_flow"] - b["total_flow"], delta_main_count=m["main_count"] - b["main_count"],
        delta_ramp_count=m["ramp_count"] - b["ramp_count"],
        delta_main_delay=mean(uncensored) if n and len(uncensored) == n else None,
        delta_main_delay_completers=mean(uncensored), delta_restricted_main_delay=mean(restricted),
        delta_main_entrance_wait=mean(entrance), delta_end_to_end=mean(end_to_end),
        pair_censor_fraction=(n - len(uncensored)) / n if n else None, main_cohort=n,
        delta_hard_brake=m["hard_brake"] - b["hard_brake"],
        ramp_collision=m["ramp_collision"], ramp_out_of_bounds=m["ramp_out_of_bounds"],
        ramp_gap_violation=m["ramp_gap_violation"],
        unchecked_first_steps=m["unchecked_first_steps"],
    )


def paired_summary(rows, settings):
    rng = np.random.default_rng(settings["bootstrap_seed"])
    groups = defaultdict(list)
    for row in rows:
        groups[row["scenario"], row["strategy"]].append(row)
    result = []
    for (scenario, strategy), group in sorted(groups.items()):
        for key in ("delta_total_flow", "delta_main_count", "delta_ramp_count", "delta_main_delay",
                    "delta_main_delay_completers", "delta_restricted_main_delay",
                    "delta_main_entrance_wait", "delta_end_to_end", "pair_censor_fraction",
                    "delta_hard_brake"):
            result.append(dict(scenario=scenario, strategy=strategy, metric=key,
                               **interval([r[key] for r in group], rng, settings["bootstrap_draws"])))
    return result


def e1_summary(records):
    groups = defaultdict(list)
    for r in records:
        groups[r["generator"], r["model"]].append(r)
    summary = []
    for (generator, model), group in sorted(groups.items()):
        p, y = (np.array([row[key] for row in group]) for key in ("p_y", "action"))
        row = dict(generator=generator, model=model, n=len(group), nll=loss(p, y),
                   brier=float(np.mean((p - y) ** 2)),
                   **{key: float(np.mean([r[key] for r in group]))
                      for key in ("ade", "fde", "trajectory_coverage")})
        if model == "continuous":
            last = {r["driver"]: r for r in group}
            row["angle_n"] = len(last)
            row["angle_mae"] = float(np.mean([abs(r["true_angle"] - r["posterior_mean"])
                                              for r in last.values()]))
            row["angle_coverage"] = float(np.mean([
                r["posterior_lower"] <= r["true_angle"] <= r["posterior_upper"]
                for r in last.values()
            ]))
        summary.append(row)
    return summary


def save_figure(figure, directory, key):
    directory.mkdir(exist_ok=True)
    figure.tight_layout()
    figure.savefig(directory / (key + ".png"), dpi=155, bbox_inches="tight")
    plt.close(figure)


def draw_e1(records, traces, model, directory):
    theta = np.linspace(0, 45, 451)
    fig, ax = plt.subplots(figsize=(7.4, 4.0))
    for delta in (0.12, 0.15, 0.20, 0.30):
        critical = np.rad2deg(np.arctan(delta / 0.40))
        line, = ax.plot(theta, yield_probability(delta, 0.40, theta, model.beta),
                        label=f"Cost difference {delta:.2f} (critical {critical:.1f}°)")
        ax.plot(critical, 0.5, "o", color=line.get_color())
    ax.axhline(0.5, color="0.65", linestyle=":")
    ax.set(xlabel="SVO angle (deg)", ylabel="P(yield)", title="SVO cost difference and yield probability")
    ax.legend()
    save_figure(fig, directory, "e1_critical_angle")
    df = pd.DataFrame(records)
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.2), sharex=True, sharey=True)
    for ax, (generator, data) in zip(axes, df.groupby("generator")):
        ax.plot([0, 1], [0, 1], color="0.65", linestyle=":")
        for label, group in data.groupby("model"):
            bins = np.minimum(9, np.floor(group["p_y"] * 10).astype(int))
            points = group.groupby(bins)[["p_y", "action"]].mean()
            ax.plot(points["p_y"], points["action"], "o-", label=f"{label}, n={len(group)}")
        ax.set(xlabel="Predicted P(yield)", title=generator)
        ax.legend()
    axes[0].set_ylabel("Observed yield fraction")
    save_figure(fig, directory, "e1_calibration")
    td = pd.DataFrame(traces)
    fig, axes = plt.subplots(1, 2, figsize=(10, 4), sharey=True)
    for ax, (generator, data) in zip(axes, td.groupby("generator")):
        trace = next(iter(data.groupby("event")))[1]
        x = trace["time"].to_numpy()
        origin = trace["observed_s"].iloc[0]
        ax.fill_between(x, trace["low"].to_numpy() - origin, trace["high"].to_numpy() - origin,
                        alpha=0.25, label="95% predictive interval")
        ax.plot(x, trace["predicted_s"] - origin, label="Predicted mean")
        ax.plot(x, trace["observed_s"] - origin, "--", label="Synthetic observation")
        ax.set(xlabel="Time (s)", title=f"{generator}, one example")
        ax.legend()
    axes[0].set_ylabel("Position relative to first sample (m)")
    save_figure(fig, directory, "e1_trajectory")


def draw_showcase(out, directory):
    df = pd.DataFrame(out["trace"])
    if df.empty:
        return
    figs, ax = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    for ident, group in df.groupby("vehicle_id"):
        ax[0].plot(group["time"], group["s"], label=ident)
        ax[1].plot(group["time"], group["d"], label=ident)
    ax[0].axhline(800, color="0.6", ls=":", label="Downstream section")
    ax[0].set(ylabel="Road position (m)", title="E0 observed closed-loop replay, one scenario")
    ax[0].legend(ncol=6, fontsize=8)
    ax[1].set(xlabel="Time (s)", ylabel="Frenet offset (m)")
    save_figure(figs, directory, "e0_space_time")
    rows = [r for r in out["decisions"] if r["reason"] in ("observation_start", "posterior_update")]
    if rows:
        fig, ax = plt.subplots(figsize=(7.2, 3.6))
        x = [r["tick"] * 0.1 for r in rows]
        ax.plot(x, [r["posterior_mean"] for r in rows], "o-", label="Posterior mean")
        ax.fill_between(x, [r["posterior_lower"] for r in rows], [r["posterior_upper"] for r in rows],
                        alpha=0.25, label="95% credible interval")
        ax.set(xlabel="Time (s)", ylabel="SVO angle (deg)", title="E0 per-vehicle posterior")
        ax.legend()
        save_figure(fig, directory, "e0_posterior")
    fig, ax = plt.subplots(figsize=(7.6, 4))
    for ident, group in df.query("source == 'M' and time <= 12").groupby("vehicle_id"):
        ax.plot(group["time"], group["acceleration"], label=ident)
    ax.set(title="E0 mainline acceleration along the following chain", xlabel="Time (s)",
           ylabel="Acceleration (m/s²)")
    ax.legend()
    save_figure(fig, directory, "e0_disturbance")


def draw_e3(summary, directory):
    rows = [r for r in summary if r["strategy"] == "two_stage" and r["metric"] == "delta_total_flow"]
    if not rows:
        return
    fig, ax = plt.subplots(figsize=(8.4, 4.4))
    for i, row in enumerate(rows):
        value = row["estimate"]
        if row["lower"] is not None:
            ax.plot([row["lower"], row["upper"]], [i, i], lw=2, color="#24668b")
        ax.plot(value, i, "o", color="#194664")
    ax.axvline(0, color="0.55", ls=":")
    ax.set(yticks=np.arange(len(rows)), yticklabels=[f"{r['scenario']} (n={r['n']})" for r in rows],
           xlabel="Two-stage − deterministic flow (vehicles/h)",
           title="E3 paired seed differences and 95% bootstrap intervals")
    save_figure(fig, directory, "e3_throughput")
