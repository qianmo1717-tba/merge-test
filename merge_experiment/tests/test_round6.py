"""Regressions for open observations and the independent factorial."""

from dataclasses import replace

from merge_exp.cli import ROOT, freeze, task_id, task_matrix
from merge_exp.driver import ObservableState, RAMP_D, Road, Vehicle
from merge_exp.round5_recovery import FRONT, REAR
from merge_exp.round6 import ARMS, direct_gap, settings_for_arm


def test_direct_edge_uses_only_current_coverage_and_a_conservative_ingress():
    ego = Vehicle("E", "R", 500, 18, d=RAMP_D)
    lead = Vehicle("lead", "M", 550, 20)
    view = ObservableState(0, Road(), ego, (lead,))
    confirmed = direct_gap(view, (lead.id, ""))
    assert confirmed.rear.id == REAR and confirmed.rear.s == 0 and confirmed.rear.v == 31

    behind_view = Vehicle("behind", "M", 300, 25)
    view = replace(view, main=(lead, behind_view))
    partial = direct_gap(view, (lead.id, ""))
    assert partial.rear.id == REAR and partial.rear.s == ego.s - 160
    assert direct_gap(view, (lead.id, behind_view.id)) is None
    assert direct_gap(view, ("vehicle-no-longer-visible", "")) is None

    beyond_view = Vehicle("ahead", "M", 850, 20)
    view = replace(view, main=(lead, beyond_view))
    assert direct_gap(view, ("", lead.id)).front.id == FRONT
    assert direct_gap(replace(view, main=(lead,)), ("", lead.id)).front is None


def test_recovery_arms_only_change_the_registered_factors():
    cfg = freeze(ROOT / "configs/round6_recovery.yaml")
    tasks = list(task_matrix("e3", cfg))
    assert len({task_id("e3", task) for task in tasks}) == len(tasks) == 80
    assert {task[1] for task in tasks} == set(range(87101, 87111))
    arms = {arm: settings_for_arm(cfg, arm) for arm in ARMS}
    assert [arm for arm, cell in arms.items() if cell["round6_screen_corridor"]] == ["b10", "b11"]
    assert [arm for arm, cell in arms.items() if cell["round6_direct_backup"]] == ["b01", "b11"]
    factors = {"round6_screen_corridor", "round6_direct_backup"}
    shared = {k: v for k, v in arms["b00"].items() if k not in factors}
    assert all({k: v for k, v in cell.items() if k not in factors} == shared for cell in arms.values())
