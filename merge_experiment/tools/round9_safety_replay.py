"""Repeat the recorded Round 8 direct merge with frozen code and arrivals."""
import argparse
from collections import defaultdict
from copy import copy
from dataclasses import asdict
import gzip
import pickle
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runs/round8-registration/source/src"))

import yaml

from merge_exp import round4_control as control
from merge_exp.cli import atomic, fingerprint, load_model, read_json, write_json
from merge_exp.corridor import adverse_corridor
from merge_exp.driver import Driver, LENGTH, WIDTH, safety_distance
from merge_exp.metrics import write_csv
from merge_exp.planner import lane_position
from merge_exp.round5_stop import SAFETY
from merge_exp.sim import Arrival, Controller, simulate
from round7_audit import digest

HIST = ROOT / "runs/round8-recovery"
OUT = ROOT / "runs/round9-diagnosis"
SEED = 91107
EGO, CONFLICT = "R0009", "M0061"
TARGET = 2844
WATCH = range(2780, 3010)


def front_margin(ego, car, road):
    return car.s - ego.s - LENGTH - safety_distance(ego.v, car.v, road)


def rear_margin(ego, car, road):
    return ego.s - car.s - LENGTH - safety_distance(car.v, ego.v, road)


def read_inputs(out):
    recorded = read_json(out / "historical_safety_event.json")
    entry = recorded["source"]
    assert fingerprint(HIST / entry["path"]) == entry["sha256"]
    with gzip.open(HIST / entry["path"], "rt", encoding="utf8") as stream:
        import json

        historical = json.load(stream)
    schedule = [Arrival(**dict(row, driver=Driver(**row["driver"]))) for row in historical["arrivals"]]
    assert digest([asdict(row) for row in schedule]) == entry["arrival_sha256"]
    cfg = yaml.safe_load((HIST / "frozen_config.yaml").read_text(encoding="utf8"))
    return recorded, cfg, next(s for s in cfg["scenarios"] if s["name"] == "low_high"), schedule


def replay(cfg, scene, schedule, model, *, mode, checkpoint=None):
    timeline, checks, solves = [], defaultdict(list), []
    retained = {}
    base_trace = Controller.trace_stop_check
    base_solve = control.recovery_shift

    def capture_guard(ctrl, view, jerk, result, role, wait_cycles=0):
        if view.tick in WATCH and view.ego.id == EGO:
            checks[view.tick].append(dict(role=role, jerk=jerk, **asdict(result)))
        return base_trace(ctrl, view, jerk, result, role, wait_cycles)

    def capture_solve(ctrl, view, window, pair, elapsed=0.):
        focus = view.tick in WATCH and view.ego.id == EGO
        if (focus and mode == "designated_front_ahead" and not elapsed
                and window.info.candidate_id.endswith(":direct_backup")
                and pair.front is not None and pair.front.source != "V" and pair.front.s < view.ego.s):
            solves.append((view, window, pair, elapsed, False, "designated_front_behind_ego"))
            return None
        res = base_solve(ctrl, view, window, pair, elapsed)
        if focus:
            solves.append((view, window, pair, elapsed, res is not None, None))
        return res

    def observe(view, ctrl, _low):
        if view.tick not in WATCH or view.ego.id != EGO:
            return
        ego = view.ego
        other = next((v for v in view.main if v.id == CONFLICT), None)
        active = ctrl.merge
        elapsed = (view.tick - ctrl.merge_started) * .1 if active else None
        actual_front = min((v for v in view.main if v.s >= ego.s), key=lambda v: v.s, default=None)
        actual_rear = max((v for v in view.main if v.s < ego.s), key=lambda v: v.s, default=None)
        timeline.append(dict(mode=mode, tick=view.tick, time_s=view.tick * .1, ego=ego.id, ego_s=ego.s, ego_v=ego.v,
                             ego_a=ego.a, ego_d=ego.d, overlap=abs(ego.d) <= WIDTH,
                             conflict_id=other.id if other else None, conflict_s=other.s if other else None,
                             conflict_v=other.v if other else None, conflict_a=other.a if other else None,
                             conflict_as_front_margin_m=front_margin(ego, other, view.road) if other else None,
                             conflict_as_rear_margin_m=rear_margin(ego, other, view.road) if other else None,
                             actual_front=actual_front.id if actual_front else None,
                             actual_rear=actual_rear.id if actual_rear else None,
                             front_margin_m=front_margin(ego, actual_front, view.road) if actual_front else None,
                             rear_margin_m=rear_margin(ego, actual_rear, view.road) if actual_rear else None,
                             tail_room_m=view.road.ramp_end-LENGTH/2-ego.s, applied_jerk=ctrl.jerk,
                             merge_elapsed_s=elapsed, merge_duration_s=active.duration if active else None,
                             designated_front=active.gap.key[0] if active else None,
                             designated_rear=active.gap.key[1] if active else None))

    def select(tick, ego, waiting, ctrl):
        if tick == TARGET or (tick in WATCH and tick % 2 == 0 and ego is not None and ego.id == EGO and ctrl.merge is None):
            return str(tick)
        return None

    Controller.trace_stop_check = capture_guard
    control.recovery_shift = capture_solve
    try:
        raw = simulate(cfg, scene, SEED, "w11", model, arrival_table=schedule,
                       checkpoint_selector=select if checkpoint is None else None,
                       resume_state=checkpoint, stop_at_tick=3010, observe_step=observe)
    finally:
        Controller.trace_stop_check = base_trace
        control.recovery_shift = base_solve
    retained.update((state["tick"], state) for _, state in raw.pop("checkpoints", []))
    bands = []
    for view, window, pair, elapsed, solved, refused in solves:
        band, pf, pr = adverse_corridor(view, window, pair, .1, .2, elapsed)
        for i, t in enumerate(band.times):
            def scalar(x):
                return float(x) if abs(x) != float("inf") else None
            bands.append(dict(mode=mode, tick=view.tick, time_s=view.tick*.1, candidate=window.info.candidate_id,
                              elapsed_s=elapsed, lookahead_s=float(t), lateral_d=lane_position(elapsed+t, window.info.lateral_duration),
                              overlap=bool(band.overlap[i]), designated_front=pair.key[0], designated_rear=pair.key[1],
                              front_pred_s=pf[0][i] if pf else None, front_pred_v=pf[1][i] if pf else None,
                              rear_pred_s=pr[0][i] if pr else None, rear_pred_v=pr[1][i] if pr else None,
                              lower=scalar(band.lower[i]), upper=scalar(band.upper[i]), width=scalar(band.width[i]),
                              front_upper=scalar(band.front_upper[i]), road_upper=scalar(band.road_upper[i]),
                              predicted_front_slack=scalar(band.front_upper[i]-band.position[i]),
                              predicted_rear_slack=scalar(band.position[i]-band.lower[i]), reference_s=band.position[i],
                              qp_returned_command=solved, intervention_refusal=refused))
    decisions = [d for d in raw["decisions"] if d["tick"] in WATCH and d["ego_id"] == EGO
                 and (checkpoint is None or d["tick"] >= checkpoint["tick"])]
    trip = next(v for v in raw["vehicles"] if v["vehicle_id"] == EGO)
    harm = [h for h in raw["hazards"] if h["ramp_related"] and EGO in h["vehicle_ids"].split("|")]
    shifts = [d for d in decisions if d["reason"] == "round4_shift" and d["executed"]]
    summary = dict(mode=mode, start_tick=checkpoint["tick"] if checkpoint else 0, trip=trip,
                   shifts=shifts, hazards=harm, unsafe_actions=[d for d in decisions if d["reason"]=="guard_no_safe_action"],
                   safety={k: raw["metrics"][k] for k in SAFETY},
                   no_safe_action=raw["metrics"].get("guard_no_safe_action", 0))
    guard = [dict(mode=mode,tick=tick,time_s=tick*.1,**{k:(v if v not in (float("inf"),-float("inf")) else None)
                     for k,v in check.items()}) for tick, records in checks.items() for check in records]
    return summary, timeline, guard, bands, decisions, retained


def run(out):
    historical, cfg, scene, schedule = read_inputs(out)
    model = load_model(HIST)
    original = replay(cfg, scene, schedule, model, mode="frozen_continuous")
    print(f"R9-0 frozen replay: {original[0]['trip']['merge_start']}, hazards={len(original[0]['hazards'])}", flush=True)
    runs = [original]
    original_shift = original[0]["shifts"][0] if original[0]["shifts"] else None
    historical_shift = next(r for r in historical["decisions"] if r["reason"] == "round4_shift")
    matched = (original_shift is not None and all(original_shift[k] == historical_shift[k] for k in (
        "tick", "candidate", "front_id", "rear_id", "ego_id", "lateral_duration_s"))
        and all(abs(original_shift[k]-historical_shift[k])<1e-6 for k in ("ego_s", "ego_speed", "ego_accel", "jerk_executed")))
    hazard_matched = any(abs(h["time"]-286.7)<1e-8 and h["vehicle_ids"]=="M0061|R0009" for h in original[0]["hazards"])
    checkpoint = original[-1].get(original_shift["tick"] if original_shift else TARGET)
    if checkpoint is not None:
        play = replay(cfg, scene, schedule, model, mode="same_checkpoint_origin", checkpoint=checkpoint)
        alternate = replay(cfg, scene, schedule, model, mode="designated_front_ahead", checkpoint=checkpoint)
        runs.extend((play, alternate))
        portable = dict(checkpoint, controller=copy(checkpoint["controller"]))
        portable["controller"].models = None
        atomic(out/"safety_checkpoint.pkl.gz", gzip.compress(pickle.dumps(portable,protocol=5),mtime=0))
        write_json(out/"safety_checkpoint.json", dict(tick=checkpoint["tick"], historical_launch_matched=bool(matched),
                   prefix=digest([asdict(a) for a in checkpoint["prefix"]]),
                   file_sha256=fingerprint(out/"safety_checkpoint.pkl.gz")))
    for stem, i in (("safety_timeline", 1), ("safety_guard_actions", 2), ("safety_predicted_corridor", 3),
                    ("safety_replay_decisions", 4)):
        write_csv(out/f"{stem}.csv", [row for item in runs for row in item[i]])
    write_csv(out/"safety_replay.csv", [dict(mode=r[0]["mode"], start_tick=r[0]["start_tick"],
              ego=r[0]["trip"]["vehicle_id"], actual_shift_s=r[0]["trip"]["merge_start"], merged_s=r[0]["trip"]["merged"],
              first_guard_failure_tick=next((d["tick"] for d in r[0]["unsafe_actions"]),None),
              hazards=len(r[0]["hazards"]), **r[0]["safety"]) for r in runs])
    write_json(out/"safety_replay_details.json", dict(historical=historical, launch_matched=bool(matched),
               hazard_matched=hazard_matched, matched_tolerance=1e-6, trials=[r[0] for r in runs]))
    write_json(out/"gate_safety.json", dict(status="in_diagnosis", passed=False, historical_verified=True,
               exact_launch=bool(matched), historical_hazard_reproduced=hazard_matched,
               common_repair_frozen=False, regression_passed=False))
    print(f"R9-0 safety diagnostic: exact launch={bool(matched)}, historical hazard reproduced={hazard_matched}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    run(parser.parse_args().out.resolve())

