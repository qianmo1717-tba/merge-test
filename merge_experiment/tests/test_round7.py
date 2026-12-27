"""Checkpoint, physical-prefix and finite controller checks for round seven."""

from merge_exp.cli import ROOT, freeze
from merge_exp.driver import ObservableState, RAMP_D, Road, Vehicle
from merge_exp.planner import integrate
from merge_exp.round4_proxy import disturbance
from merge_exp.round5_recovery import recovery_pairs
from merge_exp.round7 import ARMS, early_windows, settings_for_arm
from merge_exp.sim import arrivals, simulate


def test_checkpoint_reuses_physical_and_controller_prefix():
    cfg = freeze(ROOT / "configs/round6_recovery.yaml")
    cfg.update(warmup=0, count_time=4, followup=6, enforce_deadline=False, graph_budget_ms=0)
    scene = dict(name="checkpoint_test", main_rate=1450, ramp_rate=900, svo="high")
    master = arrivals(scene, 87101, 10.)
    truncated = tuple(a for a in master if a.time < 4.)
    assert truncated and len(master) > len(truncated)
    stopped = simulate(cfg, scene, 87101, "p3", None, arrival_table=truncated, checkpoint_at=40)
    checkpoint = stopped.pop("checkpoint")
    resumed = simulate(cfg, scene, 87101, "p3", None, arrival_table=master, resume_state=checkpoint)
    full = simulate(cfg, scene, 87101, "p3", None, arrival_table=master)
    for key in ("arrivals", "vehicles", "crossings", "hazards"):
        assert resumed[key] == full[key]
    assert resumed["arrivals"][:len(truncated)] == stopped["arrivals"]


def test_causal_approach_prefix_and_factorial_flags():
    cfg = freeze(ROOT / "configs/round7_development.yaml")
    changes = {k: settings_for_arm(cfg,k) for k in ARMS}
    assert {k for k in ARMS if changes[k]["round7_early"]} == {"c10", "c11"}
    assert {k for k in ARMS if changes[k]["round7_protection"]} == {"c01", "c11"}
    assert all(c["round6_screen_corridor"] and c["round6_direct_backup"] for c in changes.values())
    e = Vehicle("E", "R", 325, 17, d=RAMP_D)
    view = ObservableState(0, Road(), e, (Vehicle("F", "M", 495, 21), Vehicle("B", "M", 275, 16)))
    windows, counts = early_windows(view, .1, .2, cfg, recovery_pairs(view))
    assert windows and counts["early_certified"] >= len(windows)
    w = windows[0]
    assert w.info.required_response == "K" and w.comfort_stop_status == "safe"
    state = e.s, e.v, e.a
    for jerk in w.info.prefix:
        state = integrate(*integrate(*state, jerk, .1), jerk, .1)
    assert abs(state[0] - w.info.s_align) < 1e-7
    assert abs(state[1] - w.info.v_align) < 1e-7
    assert disturbance(view, (tuple(j*.1 for j in range(1,len(w.s)+1)), w.s, w.v,
                              w.info.t_lateral_window[0], w.info.lateral_duration))["observed_cohort"] == 2
