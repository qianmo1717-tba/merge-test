import numpy as np
from scipy.stats import norm

from merge_exp.belief import Beliefs, yield_probability
from merge_exp.driver import ObservableState, Road, Vehicle, advance
from merge_exp.fixtures import verify
from merge_exp.game import allowed_delays
from merge_exp.metrics import compare_seed
from merge_exp.planner import bounded_jerk, integrate, lane_position, merge_safety, mpc, projected_ego, time_axis
from merge_exp.response import Conditional, JointMixture
from merge_exp.sim import arrivals, simulate


def test_supplied_worked_example():
    result = verify()
    assert result["passed"], result["checks"]


def test_per_vehicle_evidence_is_applied_once_and_no_information_is_neutral():
    beliefs = Beliefs()
    p = yield_probability(0.2, 0.5, beliefs.angles, 8)
    assert beliefs.update("B", 0, 10, p, np.log([0.2, 0.2]))
    np.testing.assert_allclose(beliefs.get("B"), beliefs.prior, atol=1e-14)
    assert beliefs.update("B", 10, 20, p, np.log([0.2, 0.8]))
    assert beliefs.get("B") @ beliefs.angles > 22.5
    assert not beliefs.update("B", 15, 25, p, np.log([0.2, 0.8]))
    np.testing.assert_allclose(beliefs.get("C"), beliefs.prior, atol=1e-14)


def test_projected_likelihood():
    c = Conditional(np.array([1]), np.array([[2.0]]), np.array([[[0.25]]]))
    phi = np.array([[1], [1]])
    assert np.isclose(c.likelihood(1.5, np.array([1, 2]), phi, 0.2, 0.1),
                      norm.logpdf(1.5, 1.4, np.sqrt(0.4 ** 2 * 0.25 + 0.1 ** 2)))


def test_conditional_joint_gaussian():
    x = np.array([[-3], [-2], [-1], [0], [1], [2], [3.0]])
    r = 2 * x + np.array([[0], [1], [-1], [0], [1], [-1], [0]])
    model = JointMixture(x, r, 1, 12)
    fit = np.cov(np.column_stack((x, r)), rowvar=False, ddof=0)
    cond = model.condition(np.array([1.7]))
    np.testing.assert_allclose(cond.means[0, 0], 1.7 * fit[1, 0] / fit[0, 0], atol=1e-4)
    np.testing.assert_allclose(cond.covariances[0, 0, 0],
                               fit[1, 1] - fit[1, 0] ** 2 / fit[0, 0], atol=0.001)


def test_stop_lateral_and_strict_safety():
    assert np.allclose(advance(0, 2, -4, 1), (0.5, 0))
    assert np.allclose(integrate(0, 2, -4, 0, 1), (0.5, 0, 0))
    assert integrate(10.0, 0.0, 0.0, -1e-13, 0.1) == (10.0, 0.0, 0.0)
    assert lane_position(0, 3) == -3.5
    assert lane_position(3, 3) == 0
    assert abs(lane_position(0.001, 3) - lane_position(0, 3)) < 1e-7
    t = time_axis(0.1, 4.8)
    s, v = 400 + 20 * t, np.full(len(t), 20)
    rear = np.array([s - 40, s - 20]), np.array([v, v])
    ok, _, back = merge_safety(s, v, None, rear, t, 0, 3, Road())
    assert list(ok) == [True, False]
    assert back[1] < 0


def test_mpc_respects_jerk_and_resolves_receding_state():
    solver = mpc(0.2)
    start = Vehicle("E", "R", 385, 20, 0, -3.5)
    goal = start.s + 21 * solver.times
    low = np.full(solver.n, -np.inf)
    upper = np.full(solver.n, 560.0)
    j = solver.solve(start, goal, 21, low, upper)
    assert j is not None and np.max(np.abs(j)) <= 2.5 + 1e-8
    s, v, a = integrate(start.s, start.v, start.a, j[0], 0.2)
    next_state = Vehicle("E", "R", s, v, a, -3.5)
    assert s > start.s and v >= 0
    assert solver.solve(next_state, goal + 4, 21, low, upper) is not None


def test_vector_rollout_matches_physical_steps_through_stop_and_restart():
    ego = Vehicle("E", "R", 400, 1.0, -2, -3.5)
    dt = 0.1
    for change in (4, 20):
        reference = []
        s, v, a = ego.s, ego.v, ego.a
        for step in range(40):
            j = bounded_jerk(a, -2.6 if step < change else 1.5, dt)
            s, v, a = integrate(s, v, a, j, dt)
            reference.append((s, v, a, j))
        np.testing.assert_allclose(projected_ego(ego, -2.6, dt, 40, 1.5, change),
                                   np.array(reference).T, atol=1e-10)


def test_zero_probability_safety_case_is_still_required():
    ego = Vehicle("E", "R", 385, 20, 0, -3.5)
    view = ObservableState(0, Road(), ego, ())
    # The second trajectory is a mandatory safety check and carries zero sample mass.
    checks = [(3.0, 15, 1.0, np.array([True, False]), np.ones(2), np.array([1.0, -0.5]))]
    candidate = allowed_delays(checks, np.array([True, True]), view, (0, 0, np.array([])),
                                np.array([1.0, 0.0]), np.zeros(2), "B", "original", ("A", "B"))
    assert candidate is None


def test_pair_schedule_replay_and_unique_section_count():
    s = dict(dt_sim=0.1, dt_control=0.2, angle_step=0.1, samples_per_response=12,
             warmup=2, count_time=35, followup=40, wait_recheck_s=0.6)
    scene = dict(name="test", main_rate=1350, ramp_rate=0, svo="high")
    assert arrivals(scene, 3, 35) == arrivals(scene, 3, 35)
    a = simulate(s, scene, 3, "deterministic", None)
    b = simulate(s, scene, 3, "deterministic", None)
    assert a["crossings"] == b["crossings"] and len(a["crossings"]) > 0
    assert len({c["vehicle_id"] for c in a["crossings"]}) == len(a["crossings"])
    pair = compare_seed(a, b, s)
    assert pair["delta_total_flow"] == pair["delta_main_count"] == pair["delta_main_delay"] == 0
