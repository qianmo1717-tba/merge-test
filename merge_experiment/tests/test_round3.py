from pathlib import Path

import numpy as np

from merge_exp.cli import freeze, task_matrix
from merge_exp.driver import Driver, ObservableState, RAMP_D, Road, Vehicle
from merge_exp.game import Gap
from merge_exp.round3 import follower_entry_speed, policy, step_ramp_follower
from merge_exp.safety import check_first_step
from merge_exp.upstream import reachable_gaps, retained_reserve_accel, search


def test_round_three_matrix_and_isolated_controls():
    s = freeze(Path("configs/round3_main.yaml"))
    a = freeze(Path("configs/round3_admission.yaml"))
    confirmation = freeze(Path("configs/round3_confirm.yaml"))
    assert len(list(task_matrix("e3", s))) == 726
    assert len(list(task_matrix("e3", a))) == 120
    assert len(list(task_matrix("e3", confirmation))) == 120
    assert min(confirmation["seeds"]) == 70001
    assert policy(a, "p0")[0]["upstream_gap_search"] is False
    assert policy(a, "p1_a2")[0]["ramp_admission_limit"] == 2
    assert policy(a, "p1")[0]["ramp_admission_limit"] == 1
    assert policy(a, "p1_frozen")[0]["branch_posterior_mode"] == "frozen"
    assert policy(a, "p2")[1] == "single_stage"


def test_upstream_preview_can_match_an_adjacent_gap_and_keep_the_current_lane():
    road = Road()
    ego = Vehicle("E", "R", 310, 18, 0, RAMP_D)
    view = ObservableState(0, road, ego,
                           (Vehicle("A", "M", 381, 21), Vehicle("B", "M", 273, 21)))
    chosen, pool, direct, counts = search(view, 0.1, 10.0, 0.5, 45, 1.2)
    assert len(pool) <= 3 and chosen is not None
    assert chosen.target_s + 2.4 <= road.ramp_end
    assert chosen.margin >= 0 and counts["feasible"] > 0
    assert ego.d == RAMP_D and np.isfinite(chosen.speed_ref)
    assert check_first_step(view, 0.1, 0.1, 0.2).safe
    assert all(candidate.start == 0 for candidate in direct)


def test_fast_closing_rear_tail_and_early_reserve():
    road = Road()
    main = tuple(Vehicle(str(k), "M", 580 - 55*k, 27) for k in range(7))
    e = Vehicle("E", "R", 545, 0, 0, RAMP_D)
    view = ObservableState(0, road, e, main)
    chosen, _, _, counts = search(view, 0.1, 10.0, 0.5, 45, 1.2)
    assert chosen is None and counts["rear"] > 0 and counts["tail"] > 0
    moving = ObservableState(0, road, Vehicle("E", "R", 500, 20, 0, RAMP_D), main)
    assert retained_reserve_accel(moving, 45) < 0


def test_upstream_front_brake_and_reachable_target_change():
    road = Road()
    e = Vehicle("E", "R", 389, 20, 0, RAMP_D)
    hard_brake = Vehicle("A", "M", 398, 12, -3.0)
    rear = Vehicle("B", "M", 357, 22)
    view = ObservableState(0, road, e, (hard_brake, rear))
    _, pool, _, counts = search(view, 0.1, 10.0, 0.5, 45, 1.2)
    assert counts["front"] > 0
    assert {g.key for g in pool} == {g.key for g in reachable_gaps(view, 10)}
    assert any(g.key != Gap(hard_brake, rear, None).key for g in pool)


def test_two_vehicle_entry_is_spaced_and_follower_does_not_teleport():
    road = Road()
    near = Vehicle("E", "R", 305, 19, 0, RAMP_D)
    head = Vehicle("E", "R", 338, 19, 0, RAMP_D)
    assert follower_entry_speed(near, 19, road) is None
    assert follower_entry_speed(head, 19, road) == 19
    follower = Vehicle("F", "R", 300, 19, 0, RAMP_D)
    advanced = Vehicle("E", "R", 339.9, 19, 0, RAMP_D)
    car, margin = step_ramp_follower(follower, head, advanced, Driver(), road, 0.1)
    assert follower.s < car.s < advanced.s - 4.8 and car.d == RAMP_D
    assert margin >= 0
