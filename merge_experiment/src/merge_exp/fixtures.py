"""Numerical regression for the supplied worked example."""

import numpy as np

from .belief import angle_prior, posterior, yield_probability
from .driver import LENGTH, advance


def verify():
    checks = {}

    def check(name, actual, expected, tolerance=1e-5):
        actual = np.asarray(actual)
        passed = bool(np.allclose(actual, expected, atol=tolerance, rtol=0))
        checks[name] = dict(actual=actual.tolist(), expected=expected,
                            absolute_tolerance=tolerance, passed=passed)

    design = np.column_stack((np.ones(3), [0, 0.5, 1]))
    coefficients = np.linalg.lstsq(design, [0.2, 0.2, -0.3], rcond=None)[0]
    check("least_squares", coefficients, [0.283333, -0.5])
    check("single_angle", yield_probability(0.20, 0.50, 30, 5), 0.594831)
    check("only_k", yield_probability(0.20, 0.50, 30, 5, (True, False)), 0)
    check("only_y", yield_probability(0.20, 0.50, 30, 5, (False, True)), 1)
    critical = np.rad2deg(np.arctan(0.20 / 0.50))
    check("critical_angle", yield_probability(0.20, 0.50, critical, 5), 0.5)
    angles, prior = angle_prior()
    curves = [yield_probability(delta, 0.40, angles, 8) for delta in (0.15, 0.30)]
    p_y = np.array([prior @ curve for curve in curves])
    check("quadrature_mass", prior.sum(), 1.0)
    check("response_mass", (np.column_stack((1 - p_y, p_y))).sum(axis=1), [1, 1])
    check("integrated_yield", p_y, [0.524790, 0.304051])
    evidence = 0.2 * (1 - p_y) + 0.8 * p_y
    check("branch_mass", evidence, [0.514874, 0.382431])
    check("expected_value", evidence * [0.70, 0.40] + (1 - evidence) * [0.15, 0.22],
          [0.433181, 0.288838])
    updated = posterior(prior, curves[0], np.log([0.2, 0.8]))
    check("posterior_mean", updated @ angles, 25.156930, 1e-4)
    check("posterior_prediction", updated @ yield_probability(0.12, 0.32, angles, 8), 0.550312)
    locations = [advance(100, 24, 0, 2)[0], advance(87, 20, 2, 2)[0],
                 advance(65, 25, -1.5, 2)[0]]
    check("center_positions", locations, [148, 131, 112])
    check("bumper_gaps", [locations[0] - locations[1] - LENGTH,
                          locations[1] - locations[2] - LENGTH], [12.2, 14.2])
    return {"passed": all(item["passed"] for item in checks.values()), "checks": checks}
