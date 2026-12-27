"""K/Y trajectory forecasts, Gaussian-mixture regression and calibration."""

from dataclasses import dataclass

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.special import logsumexp
from scipy.stats import norm
from sklearn.mixture import GaussianMixture

from .driver import LENGTH, REFERENCE, Road, Vehicle, advance, idm, pulse


@dataclass(frozen=True)
class Context:
    ego: Vehicle
    rear: Vehicle
    leader: Vehicle | None
    follower: Vehicle | None
    signal: float
    road: Road

    def features(self):
        b, e, a, c = self.rear, self.ego, self.leader, self.follower
        return np.array([
            b.v, min(120, a.s - b.s - LENGTH) if a else 120,
            b.v - a.v if a else 0, min(120, b.s - c.s - LENGTH) if c else 120,
            c.v - b.v if c else 0, e.s - b.s, e.v - b.v, self.signal,
            self.road.ramp_end - e.s, float(a is None), float(c is None),
        ])


@dataclass
class Nominal:
    a: np.ndarray
    s: np.ndarray
    v: np.ndarray
    delta: float
    gain: float
    feasible: tuple[bool, bool]


def basis(dt):
    time = np.arange(round(4 / dt)) * dt / 4
    return np.column_stack((np.ones_like(time), time, time ** 2))


def roll(ctx, dt, steps, action, params=REFERENCE, delay=0.0, peak=0.8, onset=0.0):
    b, a, c = ctx.rear, ctx.leader, ctx.follower
    s, v, ac = b.s, b.v, b.a
    pos, vel, acceleration = np.empty((3, steps))
    safe = True
    for h in range(steps):
        t = h * dt
        lead_s, lead_v = advance(a.s, a.v, min(0, a.a), min(t, 1)) if a else (0, 0)
        if a and t > 1:
            lead_s += lead_v * (t - 1)
        target = idm(v, lead_v, lead_s - s - LENGTH, params) if a else idm(v, params=params)
        if action:
            target -= pulse(t - onset, delay, peak)
        ac = min(2.5, max(-3.0, ac + min(2.5 * dt, max(-2.5 * dt, target - ac))))
        s, v = advance(s, v, ac, dt)
        pos[h], vel[h], acceleration[h] = s, v, ac
        if a and lead_s + lead_v * dt - s - LENGTH < 1:
            safe = False
        if c and t < 1.5:
            # Rear car can respond after a short perception interval.
            cs, cv = advance(c.s, c.v, 0, min(t + dt, 0.6))
            cs, cv = advance(cs, cv, -2, max(0, t + dt - 0.6))
            stopping_gap = 2 + max(0, (cv * cv - v * v) / 8)
            if action and s - cs - LENGTH < stopping_gap:
                safe = False
    return acceleration, pos, vel, safe


def earliest_merge(ctx, bs, bv, dt):
    """Geometric local estimate used only for the SVO response cost."""
    e, road, a = ctx.ego, ctx.road, ctx.leader
    times = np.arange(1, len(bs) + 1) * dt
    ev = np.maximum(0, e.v + ctx.signal * np.minimum(1, times))
    es = e.s + e.v * times + ctx.signal * np.minimum(1, times) * (
        times - np.minimum(1, times) / 2
    )
    rear = es - bs - LENGTH - 2 - road.reaction_time * bv
    rear -= np.maximum(0, (bv * bv - ev * ev) / (2 * road.brake))
    valid = (rear >= 0) & (es + LENGTH / 2 <= road.ramp_end)
    if a:
        front = a.s + a.v * times - es - LENGTH - 2 - road.reaction_time * ev
        front -= np.maximum(0, (ev * ev - a.v * a.v) / (2 * road.brake))
        valid &= front >= 0
    # A 3 s shift overlaps the target lane in its latter portion.
    invalid = np.concatenate(([0], np.cumsum(~valid)))
    end_times = []
    for duration in (3.0, 3.5, 4.0, 4.5):
        completion = np.arange(round(duration / dt) - 1, len(bs), max(1, round(0.2 / dt)))
        start = completion - round(0.4 * duration / dt)
        good = completion[invalid[completion + 1] == invalid[start]]
        if len(good):
            end_times.append(times[good[0]])
    return float(min(end_times) / 4) if end_times else float(times[-1] / 4 + 1)


def nominal(ctx, dt, local=6.0, cache=None):
    key = (ctx.rear.id, ctx.leader.id if ctx.leader else None,
           ctx.follower.id if ctx.follower else None)
    existing = cache.get(key) if cache is not None else None
    if existing is None:
        steps = round(local / dt)
        k = roll(ctx, dt, steps, 0)
        y = roll(ctx, dt, steps, 1)
        a, s, v = (np.stack((k[i], y[i])) for i in range(3))
        distance = np.maximum(0, v[0] - v[1]).sum() * dt
        effort = (np.maximum(0, a[0] - a[1]) ** 2).sum() * dt
        safe_y = y[3] and (ctx.follower is None or
                           ctx.rear.s - ctx.follower.s - LENGTH >= 2 + 0.55 * ctx.follower.v)
        existing = a, s, v, float(0.5 * (distance / 10 + effort / 2.5)), (k[3], safe_y)
        if cache is not None:
            cache[key] = existing
    a, s, v, delta, mask = existing
    gain = earliest_merge(ctx, s[0], v[0], dt) - earliest_merge(ctx, s[1], v[1], dt)
    return Nominal(a, s, v, delta, gain, mask)


@dataclass(frozen=True)
class Conditional:
    weights: np.ndarray
    means: np.ndarray
    covariances: np.ndarray

    def logpdf(self, r):
        from scipy.stats import multivariate_normal

        return logsumexp([
            np.log(w) + multivariate_normal.logpdf(r, mean=m, cov=c, allow_singular=False)
            for w, m, c in zip(self.weights, self.means, self.covariances) if w > 0
        ])

    def likelihood(self, z, reference_accel, phi, dt, sigma):
        projection = phi.sum(axis=0) * dt
        means = reference_accel.sum() * dt + self.means @ projection
        sd = np.sqrt(np.einsum("i,nij,j->n", projection, self.covariances, projection) + sigma ** 2)
        p = np.asarray(z)[..., None]
        with np.errstate(divide="ignore"):
            return logsumexp(np.log(self.weights) + norm.logpdf(p, means, sd), axis=-1)

    def samples(self, count, rng):
        count = max(count, len(self.weights))
        ideal = (count - len(self.weights)) * self.weights
        quotas = ideal.astype(int) + 1
        quotas[np.argsort(-(ideal - np.floor(ideal)))[:count - quotas.sum()]] += 1
        draws, weights = [], []
        for weight, mean, covariance, quota in zip(
            self.weights, self.means, self.covariances, quotas,
        ):
            draws.append(rng.multivariate_normal(mean, covariance, size=quota))
            weights.extend(np.full(quota, weight / quota))
        return np.vstack(draws), np.array(weights)


class JointMixture:
    def __init__(self, x, r, components, seed):
        values = np.column_stack((x, r))
        self.feature_count = x.shape[1]
        self.center = values.mean(axis=0)
        self.scale = values.std(axis=0)
        self.scale[self.scale < 1e-9] = 1
        self.model = GaussianMixture(
            n_components=components, covariance_type="full", reg_covar=1e-5,
            random_state=seed, n_init=2, max_iter=250,
        ).fit((values - self.center) / self.scale)
        self.blocks = []
        n = self.feature_count
        for mean, covariance in zip(self.model.means_, self.model.covariances_):
            xx = covariance[:n, :n]
            factor = cho_factor(xx, lower=True)
            inv = cho_solve(factor, np.eye(n))
            slope = cho_solve(factor, covariance[:n, n:]).T
            cond_cov = covariance[n:, n:] - slope @ covariance[:n, n:]
            cond_cov = cond_cov * np.outer(self.scale[n:], self.scale[n:])
            self.blocks.append((mean[:n], mean[n:], inv, slope,
                                np.log(np.diag(factor[0])).sum(), cond_cov))

    def condition(self, x):
        n = self.feature_count
        standardized = (x - self.center[:n]) / self.scale[:n]
        log_weight, means, covariances = [], [], []
        for w, (mx, mr, precision, slope, log_scale, cov) in zip(self.model.weights_, self.blocks):
            delta = standardized - mx
            log_weight.append(np.log(w) - 0.5 * delta @ precision @ delta - log_scale)
            means.append(self.center[n:] + self.scale[n:] * (mr + slope @ delta))
            covariances.append(cov)
        return Conditional(np.exp(log_weight - logsumexp(log_weight)), np.array(means),
                           np.array(covariances))

    def bic(self, x, r):
        values = (np.column_stack((x, r)) - self.center) / self.scale
        return float(self.model.bic(values))


def sample_context(rng, scenario, road=Road()):
    main_v = rng.uniform(17, 27)
    s = rng.uniform(365, 480) if scenario != "short_ramp" else rng.uniform(485, 510)
    b = Vehicle("B", "M", s - rng.uniform(15, 40), main_v, rng.uniform(-0.2, 0.3))
    a = None if rng.random() < 0.12 else Vehicle(
        "A", "M", s + rng.uniform(22, 70), main_v + rng.uniform(-4, 4),
        -rng.uniform(1, 3.2) if scenario == "front_brake" else 0,
    )
    tail_gap = rng.uniform(4, 10) if scenario == "no_yield" else rng.uniform(22, 70)
    c = None if scenario != "no_yield" and rng.random() < 0.14 else Vehicle(
        "C", "M", b.s - LENGTH - tail_gap, main_v + rng.uniform(-2, 2),
    )
    e = Vehicle("E", "R", s, main_v + rng.uniform(-5, 3), 0, -3.5)
    return Context(e, b, a, c, rng.uniform(-1, 1.7), road)
