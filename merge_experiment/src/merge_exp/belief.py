"""Continuous-angle quadrature and per-vehicle Bayesian evidence."""

from dataclasses import dataclass, field

import numpy as np
from scipy.special import expit, logsumexp


def angle_prior(step=0.1):
    intervals = round(45 / step)
    if not np.isclose(step * intervals, 45) or intervals < 1:
        raise ValueError("angle step must divide 45 degrees")
    angles = np.linspace(0, 45, intervals + 1)
    weights = np.ones_like(angles)
    weights[[0, -1]] = 0.5
    return angles, weights / weights.sum()


def yield_probability(delta, gain, angles, beta, feasible=(True, True)):
    if not any(feasible):
        raise ValueError("empty feasible response set")
    angles = np.deg2rad(angles)
    if feasible != (True, True):
        return np.full_like(angles, float(feasible[1]), dtype=float)
    return expit(beta * (gain * np.sin(angles) - delta * np.cos(angles)))


def posterior(prior, p_y, log_likelihood):
    with np.errstate(divide="ignore"):
        terms = np.stack((np.log1p(-p_y), np.log(p_y)), axis=-1)
        log_weight = np.log(prior) + logsumexp(terms + log_likelihood, axis=-1)
    normalizer = logsumexp(log_weight)
    if not np.isfinite(normalizer):
        raise ValueError("evidence has zero probability")
    return np.exp(log_weight - normalizer)


def statistics(angles, weights):
    lower, upper = np.interp([0.025, 0.975], np.cumsum(weights), angles)
    positive = weights[weights > 0]
    return {
        "posterior_mean": float(weights @ angles),
        "posterior_entropy": float(-positive @ np.log(positive)),
        "posterior_lower": float(lower),
        "posterior_upper": float(upper),
    }


@dataclass
class Beliefs:
    step: float = 0.1
    masses: dict = field(default_factory=dict, init=False)
    last_tick: dict = field(default_factory=dict, init=False)

    def __post_init__(self):
        self.angles, self.prior = angle_prior(self.step)
        self.prior.flags.writeable = False

    def get(self, rear_id):
        return self.masses.get(rear_id, self.prior)

    def update(self, rear_id, start, end, p_y, log_likelihood):
        if end <= start or start < self.last_tick.get(rear_id, -1):
            return False
        weights = posterior(self.get(rear_id), p_y, log_likelihood)
        weights.flags.writeable = False
        self.masses[rear_id] = weights
        self.last_tick[rear_id] = end
        return True
