"""Isolated training and held-out evaluation for E1."""

from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.special import expit
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .belief import angle_prior, posterior, statistics, yield_probability
from .driver import Driver
from .response import JointMixture, basis, nominal, roll, sample_context

EVENTS = ("match_speed", "front_brake", "no_yield", "short_ramp")


@dataclass
class Models:
    gmm: tuple
    beta: float
    fixed_angle: float
    sigma: float
    logit: object


def generate(count, seed, dt, independent=False):
    rng = np.random.default_rng(seed)
    phi = basis(dt)
    steps = len(phi)
    window = round(1 / dt)
    inverse = np.linalg.lstsq(phi, np.eye(steps), rcond=None)[0]
    rows = defaultdict(list)
    angle = 0.0
    for idx in range(count):
        if idx % 5 == 0:
            angle = rng.uniform(0, 45)
        scene = EVENTS[idx % len(EVENTS)]
        ctx = sample_context(rng, scene)
        ref = nominal(ctx, dt)
        if not any(ref.feasible):
            continue
        params = Driver(
            rng.normal(27.3 if independent else 27, 1.8),
            rng.uniform(1.0, 1.9), rng.uniform(1.4, 2.7),
            rng.uniform(1.1, 1.65), rng.uniform(1.5, 2.6),
        )
        delay = rng.uniform(0.2, 0.8) if independent else rng.uniform(0, 0.4)
        peak = rng.uniform(0.4, 1.2) if independent else rng.uniform(0.55, 1.05)
        actual_y = roll(ctx, dt, steps, 1, params, delay, peak)
        feasible = (ref.feasible[0], ref.feasible[1] and actual_y[3])
        if not any(feasible):
            continue
        if independent and all(feasible):
            theta = np.deg2rad(angle)
            difference = ref.delta * np.cos(theta) - ref.gain * np.sin(1.25 * theta)
            action = int(difference + rng.logistic(scale=0.18) < 0)
        else:
            action = int(rng.random() < yield_probability(ref.delta, ref.gain, angle, 8, feasible))
        series = actual_y if action else roll(ctx, dt, steps, 0, params)
        noise = rng.normal(0, 0.025, steps) + phi @ rng.normal(0, [0.037, 0.05, 0.04])
        measured = series[0] + noise
        for key, value in {
            "x": ctx.features(), "r": inverse @ (measured - ref.a[action, :steps]),
            "initial": (ctx.rear.s, ctx.rear.v, ctx.rear.a),
            "positions": series[1], "a": measured, "reference": ref.a[:, :steps],
            "z": measured[:window].sum() * dt, "feasible": ref.feasible,
            "delta": ref.delta, "gain": ref.gain, "angle": angle, "action": action,
            "driver": f"{seed}-{idx // 5}", "event": f"{seed}-{idx}", "scene": scene,
            "snapshot": [[car.s, car.v, car.a, car.d] if car else [np.nan] * 4
                         for car in (ctx.ego, ctx.rear, ctx.leader, ctx.follower)],
        }.items():
            rows[key].append(value)
    return {key: np.asarray(value) for key, value in rows.items()}


def loss(p, y):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return float(-np.mean(np.where(y, np.log(p), np.log1p(-p))))


def probability(data, theta, beta):
    p = yield_probability(data["delta"], data["gain"], theta, beta)
    k, y = data["feasible"].T
    return np.where(k, np.where(y, p, 0), 1)


def fit(train, validate, max_components, dt, seed):
    diagnostics, models = [], []
    for action in (0, 1):
        subsets = [[d[key][d["action"] == action] for key in ("x", "r")] for d in (train, validate)]
        (x, r), (xv, rv) = subsets
        if len(x) < 5 or len(xv) < 2:
            raise ValueError(f"insufficient samples for response {action}: {len(x)}, {len(xv)}")
        scores = []
        for components in range(1, max_components + 1):
            model = JointMixture(x, r, components, seed)
            conditions = [model.condition(f) for f in xv]
            nll = -np.mean([c.logpdf(target) for c, target in zip(conditions, rv)])
            if not np.isfinite(nll):
                continue
            mean = np.array([c.weights @ c.means for c in conditions])
            second = np.array([c.weights @ (
                np.diagonal(c.covariances, axis1=1, axis2=2) + c.means ** 2
            ) for c in conditions])
            coverage = np.mean(np.abs(rv - mean) <= 1.96 * np.sqrt(np.maximum(0, second - mean ** 2)))
            bic = model.bic(x, r)
            record = dict(action=action, components=components, train=len(x), validation=len(xv),
                          conditional_nll=float(nll), bic=bic, coefficient_coverage=float(coverage),
                          converged=bool(model.model.converged_))
            diagnostics.append(record)
            scores.append(((not record["converged"], nll, abs(coverage - 0.95), bic), model))
        _, best = min(scores, key=lambda row: row[0])
        models.append(best)
    beta = minimize_scalar(
        lambda b: loss(probability(validate, validate["angle"], b), validate["action"]),
        bounds=(0.2, 25), method="bounded",
    ).x
    fixed = minimize_scalar(
        lambda t: loss(probability(validate, t, beta), validate["action"]),
        bounds=(0, 45), method="bounded",
    ).x
    logit = make_pipeline(StandardScaler(), LogisticRegression(C=1, max_iter=1000))
    logit.fit(train["x"], train["action"])
    phi = basis(dt)[:round(1 / dt)]
    targets = validate["action"]
    conditionals = [models[b].condition(x) for b, x in zip(targets, validate["x"])]

    def observation_nll(sigma):
        return -np.mean([
            c.likelihood(z, refs[b, :len(phi)], phi, dt, sigma)
            for c, z, refs, b in zip(conditionals, validate["z"], validate["reference"], targets)
        ])

    sigmas = [0.15, 0.2, 0.25, 0.35, 0.5]
    candidates = [float(observation_nll(s)) for s in sigmas]
    sigma = sigmas[int(np.argmin(candidates))]
    summary = dict(beta=float(beta), fixed_angle=float(fixed), sigma_z=sigma, candidates=diagnostics,
                   selected_components=[m.model.n_components for m in models],
                   sigma_validation=dict(zip(sigmas, candidates)),
                   logit_parameters=int(logit[-1].coef_.size + logit[-1].intercept_.size))
    return Models(tuple(models), float(beta), float(fixed), sigma, logit), summary


def evaluate(data, models, dt, label, angle_step, seed):
    angles, prior = angle_prior(angle_step)
    phi = basis(dt)
    window = round(1 / dt)
    beliefs = {}
    baseline_logit = models.logit.predict_proba(data["x"])[:, 1]
    rng = np.random.default_rng(seed)
    records, traces = [], []
    for i, (x, refs, observed, action, feasible, delta, gain, driver, angle, initial, truth) in enumerate(
        zip(*(data[key] for key in ("x", "reference", "z", "action", "feasible", "delta",
                                    "gain", "driver", "angle", "initial", "positions"))),
    ):
        feasible = tuple(feasible)
        weights = beliefs.get(driver, prior)
        p_y = yield_probability(delta, gain, angles, models.beta, feasible)
        fixed = yield_probability(delta, gain, models.fixed_angle, models.beta, feasible).item()
        logit = baseline_logit[i] if all(feasible) else float(feasible[1])
        conditions = [model.condition(x) for model in models.gmm]
        likelihood = np.array([
            c.likelihood(observed, ref[:window], phi[:window], dt, models.sigma)
            for c, ref in zip(conditions, refs)
        ])
        updated = posterior(weights, p_y, likelihood)
        beliefs[driver] = updated
        p = float(weights @ p_y)
        # Reuse the same draws for every comparator, then mix with its predicted action mass.
        draws, draw_mass = [], []
        for c, ref in zip(conditions, refs):
            coefficients, mass = c.samples(32, rng)
            acceleration = ref + coefficients @ phi.T
            v = np.maximum(0, initial[1] + np.cumsum(acceleration, axis=1) * dt)
            v0 = np.column_stack((np.full(len(v), initial[1]), v[:, :-1]))
            draws.append(initial[0] + np.cumsum((v0 + v) * dt / 2, axis=1))
            draw_mass.extend(mass)
        samples = np.vstack(draws)
        order = np.argsort(samples, axis=0)
        ordered_samples = np.take_along_axis(samples, order, axis=0)
        stats = statistics(angles, updated)
        for comparator, py in (("continuous", p), ("fixed", fixed), ("logit", logit)):
            mass = np.array(draw_mass) * np.repeat([1 - py, py], [len(d) for d in draws])
            pred = mass @ samples
            cdf = np.cumsum(mass[order], axis=0)
            low = ordered_samples[np.argmax(cdf >= 0.025, axis=0), np.arange(len(phi))]
            high = ordered_samples[np.argmax(cdf >= 0.975, axis=0), np.arange(len(phi))]
            error = np.abs(truth - pred)
            records.append(dict(generator=label, event=data["event"][i], driver=driver,
                                scene=data["scene"][i], model=comparator, action=int(action), p_y=py,
                                ade=float(error.mean()), fde=float(error[-1]),
                                trajectory_coverage=float(np.mean((low <= truth) & (truth <= high))),
                                true_angle=angle, **(stats if comparator == "continuous" else {})))
            if comparator == "continuous" and i < 4:
                for time, observed_s, predicted, lo, hi in zip(
                    (np.arange(len(phi)) + 1) * dt, truth, pred, low, high,
                ):
                    traces.append(dict(generator=label, event=data["event"][i], time=time,
                                       observed_s=observed_s, predicted_s=predicted, low=lo, high=hi))
    return records, traces
