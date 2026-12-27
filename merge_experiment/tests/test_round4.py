"""Checks for round-four prediction deployment and nominal reachability."""

import numpy as np
import pytest

from merge_exp.belief import angle_prior, yield_probability
from merge_exp.cli import ROOT, dataset, freeze, load_model
from merge_exp.driver import LENGTH, RAMP_D, ObservableState, Road, Vehicle
from merge_exp.planner import ACC, merge_window, margins
from merge_exp.response import Context, basis, nominal
from merge_exp.spacetime import Node, forecast_main, move, search


def test_cvae_predicts_distribution_from_features_and_action():
    torch = pytest.importorskip("torch")
    from merge_exp.cvae import ResidualPredictor, train

    torch.set_num_threads(1)
    config = freeze(ROOT / "configs/round4_e1.yaml")
    source = ROOT / "runs" / config["baseline_run"]
    gmm = load_model(source)
    train_data = {key: value[:64] for key, value in dataset(source, "train").items()}
    valid = {key: value[:40] for key, value in dataset(source, "validation").items()}
    state, history = train(train_data, valid, 29, epochs=2)
    cvae = ResidualPredictor(state)
    np.testing.assert_allclose(cvae.x_center, train_data["x"].mean(axis=0))
    assert len(history) == 2
    e = Vehicle("E", "R", 367, 20, d=RAMP_D)
    b, a = Vehicle("B", "M", 320, 22), Vehicle("A", "M", 437, 22)
    ctx = Context(e, b, a, None, 0.8, Road())
    ref = nominal(ctx, 0.1)
    angles, prior = angle_prior()
    expected_probability = prior @ yield_probability(ref.delta, ref.gain, angles, gmm.beta, ref.feasible)
    draws = []
    likelihood = []
    for action in (0, 1):
        predictors = (gmm.gmm[action].condition(ctx.features()),
                      cvae.condition(ctx.features(), action, np.random.default_rng(9), 64))
        for condition in predictors:
            samples, weights = condition.samples(64, np.random.default_rng(25))
            assert samples.shape == (64, 3)
            assert np.isfinite(samples).all() and weights.sum() == pytest.approx(1)
            ll = condition.likelihood(np.array([-0.8, 0.2]), ref.a[action, :10], basis(0.1)[:10], 0.1, gmm.sigma)
            assert ll.shape == (2,) and np.isfinite(ll).all()
            assert prior @ yield_probability(ref.delta, ref.gain, angles, gmm.beta, ref.feasible) == expected_probability
            draws.append(samples)
            likelihood.append(ll)
    assert not np.allclose(draws[0], draws[1])
    assert not np.allclose(likelihood[2], likelihood[3])


def test_spacetime_window_can_be_reintegrated():
    road = Road()
    ego = Vehicle("E", "R", 350, 20, d=RAMP_D)
    main = (Vehicle("A", "M", 414, 21), Vehicle("B", "M", 290, 21))
    view = ObservableState(0, road, ego, main)
    windows, counts = search(view, 0.1, 0.2, horizon=7.0, stride=0.6, beam=8)
    assert counts["feasible"] > 0
    assert all((c.front_id, c.rear_id, c.required_response) == ("A", "B", "K") for c in windows)
    candidate = next(c for c in windows if c.t_lateral_window[0] > 0 and c.lateral_duration == 3)
    assert len(candidate.prefix) == round(candidate.t_lateral_window[0] / 0.2)
    assert candidate.fallback
    tail = road.ramp_end - LENGTH / 2
    p, s, v = move(Node(candidate.s_align, candidate.v_align, _prefix_accel(ego, candidate.prefix)),
                   candidate.target_accel, 16, 0.2, 0.1, np.inf)
    assert p.v <= 31
    assert s[29] <= tail
    t = candidate.t_lateral_window[0]
    shared, _, _, _ = merge_window(0.1, 7.0, t, 3.0)
    start = round(t / 0.1)
    sliced = slice(shared.start - start, shared.stop - start)
    ps, vs = forecast_main(main, 0.1, 70)
    front, rear = margins(s[sliced], v[sliced], (ps[0, shared], vs[0, shared]),
                         (ps[1, shared], vs[1, shared]), road)
    assert min(front.min(), rear.min()) >= -1e-7
    assert ACC[0] <= p.a <= ACC[1]


def _prefix_accel(ego, jerk_prefix):
    from merge_exp.planner import integrate

    s, v, a = ego.s, ego.v, ego.a
    for jerk in jerk_prefix:
        for _ in range(2):
            s, v, a = integrate(s, v, a, jerk, 0.1)
    return a



def test_online_graph_keeps_adjacent_natural_gap_and_control_lattice():
    from merge_exp.round4_graph import windows

    config = freeze(ROOT / "configs/round4_smoke.yaml")
    ego = Vehicle("E", "R", 346, 19.0, d=RAMP_D)
    main = (Vehicle("A", "M", 430, 22), Vehicle("B", "M", 408, 22),
            Vehicle("C", "M", 260, 22))
    candidates, counts = windows(ObservableState(0, Road(), ego, main), 0.1, 0.2, config)
    assert counts["natural"] > 0
    assert any((w.info.front_id, w.info.rear_id) == ("B", "C") for w in candidates)
    assert not any((w.info.front_id, w.info.rear_id) == ("A", "B") for w in candidates)
    for w in candidates:
        assert len(w.info.prefix) == w.shift_step
        assert w.info.t_lateral_window[0] == pytest.approx(w.shift_step * 0.2)
        assert max(map(abs, w.jerk)) <= 2.5 + 1e-9


def test_round4_response_masks_and_id_handoff():
    from merge_exp.response import Nominal
    from merge_exp.round4_control import action_probabilities, all_gaps, fallback, variants
    from merge_exp.round4_graph import windows
    from merge_exp.round4_proxy import forecast, vehicle_effects

    model = load_model(ROOT / "runs/round2-e3-formal")
    e = Vehicle("E", "R", 350, 19, d=RAMP_D)
    main = (Vehicle("A", "M", 440, 22), Vehicle("B", "M", 320, 22), Vehicle("C", "M", 205, 22))
    view = ObservableState(0, Road(), e, main)
    angles, _ = angle_prior()
    ctx = Context(e, main[1], main[0], main[2], 0.5, view.road)
    nominal_ref = nominal(ctx, 0.1)
    k_only = Nominal(nominal_ref.a, nominal_ref.s, nominal_ref.v,
                     nominal_ref.delta, nominal_ref.gain, (True, False))
    for mode in ("online", "fixed", "logit", "deterministic"):
        assert not action_probabilities(k_only, ctx, model, angles, mode).any()
    with pytest.raises(ValueError, match="no feasible response"):
        action_probabilities(Nominal(None, None, None, 0, 0, (False, False)), ctx, model, angles, "online")

    settings = freeze(ROOT / "configs/round4_smoke.yaml")
    candidates, _ = windows(view, 0.1, 0.2, settings)
    base = next(w for w in candidates if (w.info.front_id, w.info.rear_id) == ("A", "B"))
    menu = variants([], all_gaps(view), base, min(5, base.shift_step))
    switched = next(w for w in menu if (w.info.front_id, w.info.rear_id) == ("B", "C"))
    assert switched.jerk[:5] == base.jerk[:5]
    assert switched.info.front_id == base.info.rear_id
    effects = vehicle_effects("B", 0.9, "C", 0.6)
    assert set(effects) == {"B", "C"} and effects["B"][0][:2] == (0.0, 1.5)
    base_times = forecast(view)[2]
    changed = forecast(view, effects=effects)[2]
    assert changed["A"] == pytest.approx(base_times["A"])
    assert changed["B"] > base_times["B"] and changed["C"] > base_times["C"]
    stopped = ObservableState(0, Road(), Vehicle("E", "R", 488, 0.1, d=RAMP_D), main)
    assert fallback(stopped, 0.1, 0.2, "legacy") > fallback(stopped, 0.1, 0.2, "recovery")


def test_round4_deadline_cancels_late_merge_and_audits_checked_step(monkeypatch):
    from merge_exp.game import Gap, Option
    from merge_exp.sim import Controller

    settings = freeze(ROOT / "configs/round4_smoke.yaml")
    settings["deadline_ms"] = -1.0  # Force the clock check without relying on wall time jitter.
    control = Controller(settings, None, "deterministic", 5, "deadline")
    e = Vehicle("E", "R", 330, 14, d=RAMP_D)
    view = ObservableState(0, Road(), e, ())

    def late(v):
        control.reset_for(e)
        control.merge = Option(Gap(None, None, None), "merge", 0.0, 3.0)
        control.merge_started = 0
        control.record(v, control.merge, "merge")
        return 2.5

    monkeypatch.setattr(control, "calculate", late)
    jerk = control.timed_step(view)
    assert control.merge is None and control.merge_started is None
    assert jerk != 2.5 and control.counts["guard_validated"] == 1
    assert control.counts["timeouts"] == 1
    assert any(r.get("deadline_rejected") and not r["executed"] for r in control.events)


def test_round4_formal_matrices_use_reserved_common_seeds():
    from merge_exp.cli import task_id, task_matrix

    old = freeze(ROOT / "configs/round4_old.yaml")
    new = freeze(ROOT / "configs/round4_confirm.yaml")
    event_settings = freeze(ROOT / "configs/round4_e2.yaml")
    for cfg, phase, planned in ((old, "e3", 540), (new, "e3", 240), (event_settings, "e2", 4320)):
        keys = [task_id(phase, t) for t in task_matrix(phase, cfg)]
        assert len(keys) == len(set(keys)) == planned
    assert {s for _,s,_,_ in task_matrix("e3", new)} == set(range(82001, 82031))
    assert new["enforce_deadline"] and new["deadline_ms"] == 200



def test_round4_loss_aborts_observation_without_posterior_update():
    from merge_exp.game import Option
    from merge_exp.round4_control import Active, all_gaps, prefix_evidence
    from merge_exp.round4_graph import windows
    from merge_exp.sim import Controller

    cfg = freeze(ROOT / "configs/round4_smoke.yaml")
    cfg["round4_arm"] = "m2_g_o"
    model = load_model(ROOT / "runs/round2-e3-formal")
    control = Controller(cfg, model, "m2_g_o", 12, "loss")
    ego = Vehicle("E", "R", 346, 19.0, d=RAMP_D)
    front, rear = Vehicle("A", "M", 450, 22), Vehicle("B", "M", 310, 22)
    before = ObservableState(0, Road(), ego, (front, rear))
    control.reset_for(ego)
    runtime = control.round4_runtime
    plans, _ = windows(before, 0.1, 0.2, cfg)
    plan = next(p for p in plans if p.shift_step >= 5)
    gap = all_gaps(before)[("A", "B")]
    evidence = prefix_evidence(control, before, gap, plan.jerk[:5], runtime.config)[0]
    option = Option(gap, "observe", plan.info.target_accel, evidence=evidence)
    control.option = option
    control.observed(before, option)
    runtime.active = Active(plan, 0, {}, True)
    after = ObservableState(2, Road(), ego, (front,))
    assert runtime.command(control, after, all_gaps(after)) is None
    assert control.observation is None and runtime.active is None
    assert not control.beliefs.masses
    assert control.counts["observation_aborted"] == 1
    assert control.events[-1]["reason"] == "round4_window_lost"
