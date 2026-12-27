"""Execution-bound equality and A1 handoff regressions for the alignment gate."""

from concurrent.futures import ProcessPoolExecutor

import numpy as np

from merge_exp import round4_control as ctl
from merge_exp.cli import read_json
from merge_exp.corridor import adverse_corridor
from merge_exp.game import Gap, Option
from merge_exp.planner import LongitudinalMPC
from merge_exp.round5_recovery import recovery_pairs
from merge_exp.round6 import settings_for_arm
from merge_exp.sim import Controller, simulate
from round5_candidate_audit import reconstruct
from round5_review import csvrows
from round6_audit import POSITIVE, RUNS
from round6_replay import candidate, model_at


def same_state_alignment(cfg):
    directory = RUNS / "round6-diagnosis"
    history = RUNS / "round5-candidate-mpc"
    snapshot = next(s for s in read_json(directory / "exemplar_snapshots.json") if s["snapshot_id"] == POSITIVE)
    row = next(r for r in csvrows(history / "candidate_replay.csv") if r["verified"] == "True")
    view = reconstruct(snapshot, cfg)
    w = candidate(view, row, cfg)
    pair = recovery_pairs(view)[w.info.front_id, w.info.rear_id]
    dt, period = cfg["dt_sim"], cfg["dt_control"]
    screen = adverse_corridor(view, w, pair, dt, period, forecast_launch=w.shift_step * period)[0]
    controller = Controller(settings_for_arm(cfg, "b11"), None, "b11", snapshot["seed"], "alignment")
    captured, orig = {}, LongitudinalMPC.solve

    def witness(mpc, ego, ps, pv, lower, upper):
        captured.update(times=mpc.times, lower=lower, upper=upper, positions=ps, speeds=pv)
        return orig(mpc, ego, ps, pv, lower, upper)

    LongitudinalMPC.solve = witness
    try:
        solution = ctl.recovery_shift(controller, view, w, pair)
    finally:
        LongitudinalMPC.solve = orig
    tolerance = 1e-8
    arrays = (screen.times, screen.lower, screen.upper, screen.position, screen.speed)
    passed = solution is not None and all(np.allclose(a, b, rtol=0., atol=tolerance)
                                         for a, b in zip(arrays, captured.values()))
    rows = [dict(snapshot_id=POSITIVE, t_screen=t, t_execution=captured["times"][i],
                 screen_lower=screen.lower[i], executed_lower=captured["lower"][i],
                 screen_upper=screen.upper[i], executed_upper=captured["upper"][i],
                 screen_position=screen.position[i], executed_position=captured["positions"][i],
                 screen_speed=screen.speed[i], executed_speed=captured["speeds"][i], overlap=screen.overlap[i])
            for i, t in enumerate(screen.times)]
    # The new head must never inherit a lateral phase at an off-grid physical step.
    old = snapshot["ego"]["id"]
    controller.reset_for(view.ego)
    controller.merge = Option(Gap(None, None, None), "merge", 0., 3.)
    controller.merge_started = 1
    controller.jerk = 1.8
    from dataclasses import replace

    swapped = replace(view, tick=41, ego=replace(view.ego, id=f"{old}-next"))
    controller.timed_step(swapped)
    admission = controller.events[-1]
    reset = (controller.merge is None and controller.merge_started is None and controller.vehicle_id == swapped.ego.id
             and admission["reason"] == "round5_admission_handoff" and admission["certified"])
    return rows, dict(passed=passed and reset, direct_positive_safe=solution is not None,
                      equality=passed, pairs=len(rows), tolerance_m=tolerance, off_grid_reset=reset)


def handoff_case(job):
    cfg, scene, seed, arm = job
    shard = simulate(cfg, scene, seed, arm, model_at(cfg["baseline_run"]))
    m = shard["metrics"]
    skipped = sum(r["source"] == "R" and r["merged"] is not None and
                  (r["merge_start"] is None or r["merged"] <= r["merge_start"])
                  for r in shard["vehicles"])
    checks = [r["certified"] for r in shard["decisions"] if r["reason"] == "round5_admission_handoff"]
    return dict(source="replay", seed=seed, arm=arm, collision=m["ramp_collision"], skipped_lateral=skipped,
                checked_admission=len(checks), actual_merges=m["ramp_merged"], group="historical_handoff_seed",
                passed=not m["ramp_collision"] and not skipped and all(checks))


def handoff_tests(cfg, historical):
    replay_cfg = dict(cfg, warmup=0, count_time=125, followup=0)
    scene = next(s for s in cfg["scenarios"] if s["name"] == "low_high")
    seeds = {int(r["seed"]) for r in historical}
    jobs = [(replay_cfg, scene, seed, arm) for seed in sorted(seeds) for arm in ("b01", "b11")]
    with ProcessPoolExecutor(max_workers=2) as pool:
        return list(pool.map(handoff_case, jobs))
