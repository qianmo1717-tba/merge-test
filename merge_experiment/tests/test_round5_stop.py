"""Regressions for the actual sampled stopping controller and historical compatibility."""

import pytest

from merge_exp.cli import ROOT, freeze, task_id, task_matrix
from merge_exp.driver import LENGTH, RAMP_D, ObservableState, Road, Vehicle
from merge_exp.game import Gap, Option
from merge_exp.planner import integrate
from merge_exp.round5_stop import frozen_labels, settings_for_arm
from merge_exp.safety import check_first_step, sampled_stop, stop_end
from merge_exp.sim import Controller


def test_sampled_stop_matches_execution_with_positive_acceleration_and_crossing_zero():
    s, v, a = 450.0, 20.0, 0.7
    for mode in ("comfort", "emergency"):
        cert = sampled_stop(s, v, a, 0.1, 0.2, 550, mode=mode, keep_commands=True)
        assert cert.status == "safe"
        now = s, v, a
        for j in cert.jerks:
            for _ in range(2):
                now = integrate(*now, j, 0.1)
        assert now[0] == cert.position and now[1] == 0
        assert max(map(abs, cert.jerks)) <= (2.5 if mode == "comfort" else 10)
        assert cert.steps == len(cert.jerks) * 2
    near_zero = sampled_stop(100, 0.03, -3.0, 0.1, 0.2, 102, mode="comfort", keep_commands=True)
    assert near_zero.position == pytest.approx(100 + 0.03**2/6)
    assert near_zero.jerks == (0.0,)
    almost_static = sampled_stop(100, 0.0, 2.0, 0.1, 0.2, 103, mode="comfort")
    assert almost_static.position > 100


def test_sampled_boundary_catches_optimistic_continuous_margin():
    state = 400.0, 20.0, 0.7
    dt, control = 0.1, 0.2
    first = integrate(*integrate(*state, 0.0, dt), 0.0, dt)
    legacy = stop_end(*first, -6.0, 10.0)
    discrete = sampled_stop(*first, dt, control).position
    assert discrete > legacy
    limit = (legacy + discrete) / 2
    e = Vehicle("E","R",*state,RAMP_D)
    view = ObservableState(0, Road(ramp_end=limit + LENGTH / 2), e, ())
    assert check_first_step(view, 0.0, dt, control).safe
    actual = check_first_step(view, 0.0, dt, control, sampled=True)
    assert not actual.safe and actual.stop_status == "unsafe"
    assert actual.reason == "lost_sampled_stopping_reserve"
    assert actual.tail == pytest.approx(limit - discrete)
    boundary = ObservableState(0, Road(ramp_end=discrete + LENGTH / 2), e, ())
    assert check_first_step(boundary, 0.0, dt, control, sampled=True).safe


def test_actual_held_prefix_and_stop_budget_unknown():
    state = 400.0, 18.0, 0.4
    period, dt = 0.2, 0.1
    view = ObservableState(0,Road(),Vehicle("E","R",*state,RAMP_D),())
    commands = (-1.0, -0.7, 1.1)
    check = check_first_step(view, commands[0], dt, period, sampled=True, continuation=commands[1:])
    for j in commands:
        for _ in range(2):
            state = integrate(*state,j,dt)
    assert check.safe
    assert check.stop_position == sampled_stop(*state, 0.1, 0.2).position
    unknown = sampled_stop(400.0, 12.0, 0.0, 0.1, 0.2, 548.0, max_cycles=0)
    assert unknown.status == "unknown" and unknown.position is None


def test_round5_arms_separate_execution_graph_and_deadline():
    cfg = freeze(ROOT/"configs/round5_stop.yaml")
    task_keys = [task_id("e2", st) for st in task_matrix("e2",cfg)]
    assert len(task_keys) == len(set(task_keys)) == 180
    assert tuple(frozen_labels(ROOT).values()).count("initially_feasible") == 22
    assert settings_for_arm(cfg,"l0")["parking_model"] == "legacy"
    assert settings_for_arm(cfg,"l1")["parking_model"] == "sampled_guard"
    assert settings_for_arm(cfg,"l2")["parking_model"] == "sampled_graph"
    assert settings_for_arm(cfg,"l2")["enforce_deadline"]
    assert not settings_for_arm(cfg,"l2_uncapped")["enforce_deadline"]


def test_late_candidate_cancels_and_records_sampled_fallback(monkeypatch):
    cfg = freeze(ROOT/"configs/round5_stop_smoke.yaml")
    cfg = settings_for_arm(cfg,"l2_stress")
    cfg["deadline_ms"] = -1
    e = Vehicle("E","R",340,14,0.3,RAMP_D)
    view = ObservableState(0,Road(),e,())
    controller = Controller(cfg,None,"m2_g_o",21301,"round5_test")

    def delayed(v):
        controller.reset_for(e)
        controller.merge = Option(Gap(None,None,None),"merge",0.0,3.0)
        controller.merge_started = v.tick
        controller.record(v,controller.merge,"round4_shift")
        return 2.5

    monkeypatch.setattr(controller,"calculate",delayed)
    cmd = controller.timed_step(view)
    assert controller.merge is None and cmd != 2.5
    assert controller.events[-1]["reason"] == "round5_applied_step"
    assert controller.events[-1]["deadline_fallback"] and controller.events[-1]["certified"]
    assert controller.events[-1]["stop_kind"] == "emergency"
