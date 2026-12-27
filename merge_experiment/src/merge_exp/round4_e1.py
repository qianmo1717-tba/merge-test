"""Round-four held-out comparison under the shared K/Y observation protocol."""

import platform
from time import perf_counter

import matplotlib.pyplot as plt
import numpy as np

from .belief import angle_prior, statistics, yield_probability, posterior
from .metrics import interval, save_figure, write_csv
from .planner import predict_vehicle
from .driver import LENGTH, Vehicle
from .response import basis

SCORES = ("obs_nll", "ade_m", "fde_m", "coverage", "band_m", "physical_invalid",
          "brier_online", "nll_online", "angle_error", "angle_width", "angle_covered")


def trace_scores(condition, initial, snapshot, reference, truth, phi, dt, samples, rng):
    draws, weight = condition.samples(samples, rng)
    acc = reference + draws @ phi.T
    speed, pos = np.full(len(weight), initial[1]), np.full(len(weight), initial[0])
    trajectory = np.empty_like(acc)
    invalid = ((acc < -3) | (acc > 2.5)).any(axis=1)
    for i, a in enumerate(acc.T):
        raw_speed = speed + a * dt
        duration = np.full(len(a), dt)
        crosses = raw_speed < 0
        np.divide(-speed, a, out=duration, where=crosses)
        pos = pos + speed * duration + 0.5 * a * duration ** 2
        speed = np.maximum(0, raw_speed)
        trajectory[:, i] = pos
    if np.isfinite(snapshot[2, 0]):
        front = Vehicle("front", "M", *snapshot[2])
        front_s, _ = predict_vehicle(front, np.arange(1, len(phi) + 1) * dt)
        invalid |= (front_s - trajectory < LENGTH).any(axis=1)
    order = trajectory.argsort(axis=0)
    ordered = np.take_along_axis(trajectory, order, axis=0)
    cdf = np.cumsum(weight[order], axis=0)
    low, high = (ordered[(cdf >= q).argmax(axis=0), np.arange(len(phi))] for q in (0.025, 0.975))
    error = np.abs(weight @ trajectory - truth)
    return dict(ade_m=error.mean(), fde_m=error[-1], coverage=((low <= truth) & (truth <= high)).mean(),
                band_m=(high - low).mean(), physical_invalid=weight @ invalid)


def assess(data, models, cvae, generator, dt, step, count, seed):
    rng = np.random.default_rng(seed)
    angles, prior = angle_prior(step)
    beliefs = {"gmm": {}, "cvae": {}}
    phi = basis(dt)
    window = round(1 / dt)
    rows = []
    logit_probs = models.logit.predict_proba(data["x"])[:, 1]
    for start in range(0, len(data["x"]), 128):
        stop = min(start + 128, len(data["x"]))
        checkpoint = perf_counter()
        conditions = [cvae.conditions(data["x"][start:stop], b, rng, count) for b in (0, 1)]
        cvae_ms = (perf_counter() - checkpoint) * 1000 / (stop - start)
        for i in range(start, stop):
            x, action, driver = data["x"][i], int(data["action"][i]), data["driver"][i]
            mask = tuple(bool(value) for value in data["feasible"][i])
            p_y = yield_probability(data["delta"][i], data["gain"][i], angles, models.beta, mask)
            fixed = float(yield_probability(data["delta"][i], data["gain"][i],
                                            models.fixed_angle, models.beta, mask))
            logit = logit_probs[i] if all(mask) else float(mask[1])
            row = dict(generator=generator, event=data["event"][i], driver=driver,
                       scene=data["scene"][i], action=action, action_set="KY" if all(mask) else
                       "K" if mask[0] else "Y", true_angle=data["angle"][i],
                       weak_signal=abs(float(p_y[-1] - p_y[0])) < 0.1)
            common_seed = int(rng.integers(2**63))
            for model_name in ("gmm", "cvae"):
                tick = perf_counter()
                conds = ([m.condition(x) for m in models.gmm] if model_name == "gmm"
                         else [c[i - start] for c in conditions])
                z, reference = data["z"][i], data["reference"][i]
                logs = np.array([cond.likelihood(z, a[:window], phi[:window], dt, models.sigma)
                                 for cond, a in zip(conds, reference)])
                previous = beliefs[model_name].get(driver, prior)
                online = float(previous @ p_y)
                updated = posterior(previous, p_y, logs)
                beliefs[model_name][driver] = updated
                stats = statistics(angles, updated)
                a, b = stats["posterior_lower"], stats["posterior_upper"]
                scored = trace_scores(conds[action], data["initial"][i], data["snapshot"][i],
                                      reference[action], data["positions"][i], phi, dt, count,
                                      np.random.default_rng(common_seed))
                probs = {}
                for name, p in (("online", online), ("fixed", fixed), ("logit", logit)):
                    probs.update({f"p_y_{name}": p, f"brier_{name}": (p - action) ** 2,
                                  f"nll_{name}": -np.log(max(1e-12, p if action else 1 - p))})
                elapsed = (perf_counter() - tick) * 1000 + (cvae_ms if model_name == "cvae" else 0)
                rows.append(dict(**row, model=model_name, **probs, **scored, obs_nll=-logs[action],
                                 angle_error=abs(stats["posterior_mean"] - row["true_angle"]),
                                 angle_width=b - a, angle_covered=a <= row["true_angle"] <= b,
                                 evaluation_ms=elapsed))
    return rows


def summarize(path, rows, settings):
    import pandas as pd

    frame = pd.DataFrame(rows)
    columns = [*SCORES, "brier_fixed", "brier_logit", "nll_fixed", "nll_logit", "evaluation_ms"]
    group_masks = {"all": np.ones(len(frame), dtype=bool),
                   "K-only": frame.action_set == "K", "KY": frame.action_set == "KY",
                   "front_brake": frame.scene == "front_brake", "weak_signal": frame.weak_signal}
    for scene in sorted(set(frame.scene) - {"front_brake"}):
        group_masks[scene] = frame.scene == scene
    summaries, pairs = [], []
    rng = np.random.default_rng(settings["bootstrap_seed"])
    for group_name, mask in group_masks.items():
        for generator, group in frame[mask].groupby("generator"):
            for model, part in group.groupby("model"):
                summaries.append(dict(generator=generator, subgroup=group_name, model=model,
                                      events=len(part), drivers=part.driver.nunique(),
                                      **{col: part[col].mean() for col in columns}))
            indexed = group.set_index(["model", "driver", "event"])[list(SCORES)].astype(float)
            driver_delta = (indexed.loc["cvae"] - indexed.loc["gmm"]).groupby("driver").mean()
            for metric in SCORES:
                pairs.append(dict(generator=generator, subgroup=group_name, metric=metric,
                                  events=len(group) // 2,
                                  **interval(driver_delta[metric], rng, settings["bootstrap_draws"])))
    write_csv(path / "e1_summary.csv", summaries)
    write_csv(path / "e1_paired_summary.csv", pairs)
    calibration = []
    fig, axes = plt.subplots(1, 2, figsize=(9, 4), sharey=True)
    for (generator, group), ax in zip(frame.groupby("generator"), axes):
        ax.plot([0, 1], [0, 1], "--", color="0.6")
        for model, part in group[group.action_set == "KY"].groupby("model"):
            buckets = np.minimum(9, (part.p_y_online * 10).astype(int))
            points = [dict(generator=generator, model=model, bin=int(k), events=len(items),
                           predicted=items.p_y_online.mean(), observed=items.action.mean())
                      for k, items in part.groupby(buckets)]
            ax.plot([p["predicted"] for p in points], [p["observed"] for p in points],
                    marker="o", label=model.upper())
            calibration.extend(points)
        ax.set(title=generator, xlabel="Predicted yield probability", xlim=(0, 1), ylim=(0, 1))
        ax.legend()
    axes[0].set_ylabel("Observed yield frequency (K/Y feasible)")
    save_figure(fig, path / "figures", "e1_probability_calibration")
    write_csv(path / "e1_calibration.csv", calibration)
    return summaries


def run(path, settings, models, source):
    import torch

    from .cli import dataset, fingerprint, read_json, write_json
    from .cvae import ResidualPredictor, train

    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    splits = read_json(source / "manifest.json")["stages"]["data"]
    train_data, valid = (dataset(source, label) for label in ("train", "validation"))
    for label in ("train", "validation", "test_same", "test_independent"):
        item = splits[label]
        if fingerprint(source / item["path"]) != item["sha256"]:
            raise ValueError(f"changed frozen split: {label}")
    history, states = [], []
    for seed in settings["cvae_seeds"]:
        state, records = train(train_data, valid, seed, epochs=settings["cvae_epochs"])
        checkpoint = path / "models" / f"cvae-{seed}.pt"
        torch.save(state, checkpoint)
        states.append((state, checkpoint))
        history.extend(records)
        print(f"[e1] CVAE seed={seed} best_epoch={state['best_epoch']} "
              f"validation={state['validation_objective']:.4f}", flush=True)
    best, checkpoint = min(states, key=lambda candidate: candidate[0]["validation_objective"])
    torch.save(best, path / "models" / "cvae.pt")
    deployed = ResidualPredictor.load(path / "models" / "cvae.pt")
    if set(train_data["driver"]) & set(valid["driver"]):
        raise ValueError("training and validation drivers overlap")
    used_drivers = set(train_data["driver"]) | set(valid["driver"])
    count = settings["samples_per_response"]
    predictions = []
    for index, generator in enumerate(("same", "independent")):
        held = dataset(source, f"test_{generator}")
        if used_drivers.intersection(held["driver"]):
            raise ValueError(f"driver overlap in {generator} test")
        used_drivers.update(held["driver"])
        predictions.extend(assess(held, models, deployed, generator, settings["dt_sim"],
                                  settings["angle_step"], count, settings["data_seed"] + 70 + index))
    write_csv(path / "training_history.csv", history)
    write_csv(path / "e1_predictions.csv", predictions)
    summary = summarize(path, predictions, settings)
    frozen = dict(source=source.name, splits={k: splits[k] for k in
                  ("train", "validation", "test_same", "test_independent")},
                  action_budget=count, observation_s=1.0, sigma_z=models.sigma,
                  beta=models.beta, fixed_angle=models.fixed_angle,
                  selected_training_seed=best["seed"], selected_checkpoint=checkpoint.name,
                  device="cpu", cpu=platform.processor(), torch=torch.__version__,
                  threads=torch.get_num_threads(), interop_threads=torch.get_num_interop_threads(),
                  deterministic=True)
    write_json(path / "data_split_manifest.json", frozen)
    artifacts = {}
    for filename in ("models/cvae.pt", "training_history.csv", "e1_predictions.csv", "e1_summary.csv",
                     "e1_paired_summary.csv", "e1_calibration.csv", "data_split_manifest.json",
                     *(f"models/cvae-{state['seed']}.pt" for state, _ in states)):
        artifacts[filename] = dict(path=filename, sha256=fingerprint(path / filename))
    artifacts["e1_calibration_figure"] = dict(path="figures/e1_probability_calibration.png",
                      sha256=fingerprint(path / "figures/e1_probability_calibration.png"))
    return dict(summary=summary, **artifacts)


def write_report(path, manifest):
    from .report import table

    stage = manifest["stages"]["e1"]
    lines = ["# 第四轮 E1 响应预测", "", f"运行 {manifest['run_id']}，阶段状态 {stage['status']}。", ""]
    summary = [r for r in stage.get("summary", []) if r["subgroup"] == "all"]
    if summary:
        lines.extend(table(["留出来源", "预测器", "事件", "观测 NLL", "ADE（米）", "FDE（米）",
                            "覆盖率", "平均带宽（米）", "物理无效率", "在线 SVO Brier"],
                           [(r["generator"], r["model"], r["events"],
                             *(f"{r[k]:.4f}" for k in ("obs_nll", "ade_m", "fde_m", "coverage",
                                                      "band_m", "physical_invalid", "brier_online")))
                            for r in summary]))
        lines.extend(["", "轨迹指标以真实 K/Y 动作为条件。观测 NLL 共用 1 秒速度增量和冻结噪声。",
                      "K/Y Brier 来自按驾驶员历史顺序更新前的概率。配对区间按独立驾驶员抽样。",
                      "物理无效率核查加速度边界和名义前车保险杠距离。未据此重加权预测及似然。",
                      "本报告只涵盖合成留出数据。平均耗时含评分，CVAE 条件预测使用 CPU 批量推理。",
                      "E2 闭环和 E3 联合验收需要各自的运行分片。"])
    (path / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
