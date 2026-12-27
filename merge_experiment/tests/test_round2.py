from pathlib import Path
from types import SimpleNamespace

import numpy as np

from merge_exp.belief import Beliefs, yield_probability
from merge_exp.cli import baseline_artifacts, freeze, task_matrix
from merge_exp.driver import ObservableState, RAMP_D, Road, Vehicle
from merge_exp.game import (
    Gap, Option, branch_posterior, branch_response, continuation_set,
)
from merge_exp.planner import time_axis
from merge_exp.response import Conditional
from merge_exp.safety import EMERGENCY_A, EMERGENCY_J, check_first_step, emergency_jerk, stop_end


def test_round2_profiles_and_frozen_seed_contract():
    e2 = freeze(Path("configs/round2_e2.yaml"))
    e3 = freeze(Path("configs/round2_e3.yaml"))
    safety = freeze(Path("configs/round2_safety.yaml"))
    assert safety["safety_guard"] and not safety["branch_reforecast"]
    assert e2["branch_reforecast"] and e2["branch_holdout"]
    assert len(list(task_matrix("e2", e2))) == 300
    assert len(list(task_matrix("e2", safety))) == 240
    assert len(list(task_matrix("e3", e3))) == 720
    assert e3["seeds"] == list(range(20001, 20031))
    assert (e3["warmup"], e3["count_time"], e3["followup"]) == (120, 600, 300)
    assert baseline_artifacts(e3)[1]["run_id"] == e3["baseline_run"]


def test_shared_step_guard_with_stopping_and_lateral_failures():
    road = Road()
    severe = Vehicle("E", "R", 495, 29.55, 0, RAMP_D)
    view = ObservableState(0, road, severe, ())
    result = check_first_step(view, emergency_jerk(severe, 0.2), 0.1, 0.2, emergency=True)
    assert not result.safe and result.reason == "lost_stopping_reserve"
    assert stop_end(severe.s, severe.v, severe.a, EMERGENCY_A, EMERGENCY_J) > road.ramp_end
    tail = Vehicle("E", "R", 547.5, 7, 0, RAMP_D)
    v_tail = ObservableState(0, road, tail, ())
    assert check_first_step(v_tail, 0, 0.1, 0.2).reason == "ramp_front_edge"
    # A moving follower is unsafe during an already-committed lateral phase.
    shifting = Vehicle("E", "R", 415, 19, 0, -2.0)
    rear = Vehicle("B", "M", 406, 21)
    v_shift = ObservableState(0, road, shifting, (rear,))
    assert check_first_step(v_shift, 0, 0.1, 0.2, merge=3, elapsed=1.6).reason == "target_lane_margin"
    # At the same position a standstill with available tail room remains a valid stop.
    stopped = Vehicle("E", "R", 545, 0, 0, RAMP_D)
    assert check_first_step(ObservableState(0, road, stopped, (rear,)), 0, 0.1, 0.2).safe


def test_branch_weights_reach_reforecast_without_writing_real_belief():
    beliefs = Beliefs()
    prior = beliefs.get("B")
    p = yield_probability(0.2, 0.5, beliefs.angles, 8)
    low, low_prob = branch_posterior(prior, p, 0.85, 0.15)
    high, high_prob = branch_posterior(prior, p, 0.15, 0.85)
    np.testing.assert_allclose(low_prob + high_prob, 1.0)
    expected, _ = branch_posterior(prior, p, 0.7, 0.7)
    np.testing.assert_allclose(expected, prior)
    only_k, mass = branch_posterior(prior, np.zeros_like(p), 0.8, 0)
    assert np.isclose(mass, .8)
    np.testing.assert_allclose(only_k, prior)

    gap = Gap(Vehicle("A", "M", 488, 22), Vehicle("B", "M", 392, 21), None)
    e = Vehicle("E", "R", 410, 19, 0, RAMP_D)
    view = ObservableState(0, Road(), e, (gap.front, gap.rear))
    option = Option(gap, "observe", 0.8)
    cond = Conditional(np.array([1.0]), np.zeros((1, 3)), np.eye(3)[None] * 0.01)
    model = SimpleNamespace(beta=8, gmm=(SimpleNamespace(condition=lambda _: cond),) * 2)
    times = time_axis(0.1)
    rear = gap.rear.s + gap.rear.v * times, np.full(len(times), gap.rear.v)
    forecasts = [branch_response(view, option, gap, rear, np.array([True]), np.array([1.0]),
                                 weights, beliefs, model, times) for weights in (low, high)]
    assert forecasts[0][1] < forecasts[1][1]
    assert forecasts[0][2] < forecasts[1][2]
    front = gap.front.s + gap.front.v * times, np.full(len(times), gap.front.v)
    braking = np.minimum(times, 3)
    wider_rear = (gap.rear.s + gap.rear.v * times - 1.1 * braking ** 2
                  - 6.6 * np.maximum(0, times - 3),
                  gap.rear.v - 2.2 * braking)
    assert not list(continuation_set(view, option, gap, front, rear, times, "original"))
    assert list(continuation_set(view, option, gap, front, rear, times, "wait"))
    assert list(continuation_set(view, option, gap, front, wider_rear, times, "original"))
    np.testing.assert_allclose(beliefs.get("B"), prior)
    assert not beliefs.masses
