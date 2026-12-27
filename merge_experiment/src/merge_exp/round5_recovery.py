"""Deterministic candidate and restart factorial for round five."""

import numpy as np

from .driver import LENGTH, Vehicle, clip
from .game import Gap

ARMS = ("d00", "d10", "d01", "d11", "d11f")
CELL = dict(d00=(False, False), d10=(True, False), d01=(False, True), d11=(True, True), d11f=(True, True))
FRONT = "@front_visibility"
REAR = "@rear_visibility"
EVENTS = ("natural_gap", "no_yield", "restart", "switch_gap", "short_ramp", "outlet_blocked")
SAFETY = ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation", "unchecked_first_steps")


def settings_for_arm(settings, arm):
    candidate, restart = CELL[arm]
    out = dict(settings, round4_arm="m2_det", round3_monitor=True,
               parking_model="sampled_graph", improved_candidates=candidate, restart_control=restart,
               round5_direct_backup=arm == "d11f")
    if candidate:
        out["graph_stride"] = out["recovery_graph_stride"]
    return out


def visible_main(view):
    return sorted((c for c in view.main if -160 < c.s - view.ego.s < 290), key=lambda c: (-c.s, c.id))


def observed_and_bounds(view):
    """Represent unknown traffic at the visibility limits using conservative states."""
    low = max(0.0, view.ego.s - 160)
    high = min(view.road.outlet, view.ego.s + 290)
    return [Vehicle(FRONT, "boundary", high, 0.0), *visible_main(view),
            Vehicle(REAR, "boundary", low, 31.0)]


def recovery_pairs(view):
    cars = observed_and_bounds(view)
    return {(a.id,b.id): Gap(a, b, cars[i+2] if i+2 < len(cars) else None)
            for i, (a,b) in enumerate(zip(cars,cars[1:]))}


def restart_status(view):
    cars = visible_main(view)
    anchor = view.ego.s + min(52, 2.0 * view.ego.v)
    ahead = next((c for c in reversed(cars) if c.s > anchor), None)
    rear = next((c for c in cars if c.s <= anchor), None)
    opened = bool(ahead and rear and ahead.s-rear.s >= 40)
    return ahead.id if ahead else "", rear.id if rear else "", opened


def recovery_wait(view):
    cars = sorted(visible_main(view), key=lambda car: abs(car.s-view.ego.s))[:4]
    match = clip(float(np.median([car.v for car in cars])) if cars else 22.0, 7, 25)
    speed = 0.82 * match
    align = speed**2/(2*2.1) + 0.4*speed
    required = clip(align + 2.8*speed + 8, 62, 160)
    remaining = view.road.ramp_end - LENGTH / 2 - view.ego.s
    target = min(match, np.sqrt(max(0., 2.6*(remaining-required))))
    return clip(0.8*(target-view.ego.v), -3.0, 1.8), remaining, required


def event_tasks(settings):
    for event in settings["round5_recovery_events"]:
        scene = dict(name=event,main_rate=0,ramp_rate=0)
        if event == "outlet_blocked":
            scene.update(main_rate=1450,supply=1200)
        for seed in settings["recovery_short_seeds"] if event == "short_ramp" else settings["event_seeds"]:
            for arm in settings["e2_arms"]:
                yield scene, seed, arm, event



def summarize(path, config, manifest, metrics, pairs):
    from collections import defaultdict

    from .cli import ROOT, open_shard, read_json, write_json
    from .metrics import interval, write_csv
    from .report import table
    from .round2 import trip_funnel
    from .round5_stop import frozen_labels

    grouped = defaultdict(dict)
    funnel, head, events, safety = [], [], [], []
    labels = frozen_labels(ROOT)
    for task, item in sorted(manifest["tasks"].items()):
        if item.get("status") != "success":
            continue
        out = open_shard(path, item)
        m = out["metrics"]
        scene, seed, arm = (m[k] for k in ("scenario", "seed", "strategy"))
        begin = 0 if m["event"] else config["warmup"]
        duration = config["event_duration"] if m["event"] else config["count_time"]
        end = begin + duration
        ramp = sorted((v for v in out["vehicles"] if v["source"] == "R"), key=lambda v: v["scheduled"])
        cohort = [r for r in ramp if begin <= r["scheduled"] < end]
        succeeded = sum(all(r[k] is not None and begin <= r[k] < end
                            for k in ("admitted","merged","crossing")) for r in cohort)
        g = dict(task_id=task, scene=scene, seed=seed, arm=arm, successes=succeeded,
                 ramp_count=m["ramp_count"], head_window_s=m["head_window_s"],
                 longest_head_s=m["head_longest_window_s"], total_flow=m["total_flow"],
                 main_count=m["main_count"], safety=sum(m[k] for k in SAFETY),
                 minimum_risk=m["guard_minimum_risk"], timeouts=m["timeouts"])
        grouped[scene, seed][arm] = g
        funnel.append(dict(**trip_funnel(out, task, dict(config,warmup=begin,count_time=duration,
                               followup=0 if m["event"] else config["followup"])), full_chain=succeeded))
        if m["event"] == "short_ramp":
            safety.append(dict(**g, initial_class=labels[seed], **{k:m[k] for k in SAFETY}))
        triggers, waits = defaultdict(list), defaultdict(list)
        for d in out["decisions"]:
            if d["reason"] in ("round4_search","round5_restart_trigger","round4_plan","round4_shift",
                               "round4_shift_rejected","round4_window_lost","round4_deadline"):
                events.append(dict(task_id=task, arm=arm, scene=scene, **d))
            if d["reason"] == "round5_restart_trigger" and d["ego_speed"] <= 1.0:
                triggers[d["ego_id"]].append(d)
            if d["reason"] == "round5_hold":
                waits[d["ego_id"]].append(d)
        for i, trip in enumerate(ramp):
            if trip["admitted"] is None:
                continue
            key = trip["vehicle_id"]
            restart = any(trip["merged"] is not None and trip["merged"] > d["tick"]*config["dt_sim"]
                          for d in triggers[key]) and trip["merged"] - trip["admitted"] >= 15
            next_entry = ramp[i+1]["admitted"] if i+1 < len(ramp) else None
            all_chain = bool(restart and next_entry is not None and next_entry >= trip["merged"])
            hold = waits[key][-1] if waits[key] else {}
            head.append(dict(task_id=task, scene=scene, seed=seed, arm=arm, **trip,
                        low_speed_rescan=len(triggers[key]), restart_and_merge=restart,
                        restart_and_next_entry=all_chain, next_admitted=next_entry,
                        last_remaining_m=hold.get("remaining_m"), last_required_m=hold.get("required_m")))
    effects = (("candidate", {"d10":1,"d00":-1}), ("restart", {"d01":1,"d00":-1}),
               ("combined", {"d11":1,"d00":-1}), ("interaction", {"d11":1,"d10":-1,"d01":-1,"d00":1}),
               ("direct_backup", {"d11f":1,"d11":-1}))
    details, pools = [], defaultdict(list)
    for (scene, seed), cells in sorted(grouped.items()):
        for label, weights in effects:
            if not weights.keys() <= cells.keys():
                continue
            for k in ("successes","ramp_count","head_window_s","longest_head_s","total_flow","main_count",
                      "safety","minimum_risk","timeouts"):
                difference = sum(cells[a][k]*value for a,value in weights.items())
                details.append(dict(scene=scene, seed=seed, contrast=label, metric=k, difference=difference))
                pools[scene,label,k].append(difference)
    rng = np.random.default_rng(config["bootstrap_seed"])
    estimates = [dict(scene=s,contrast=c,metric=k,**interval(v,rng,config["bootstrap_draws"]))
                 for (s,c,k),v in sorted(pools.items())]
    for name, records in (("recovery_factorial",details),("recovery_effects",estimates),("ramp_funnel",funnel),
                          ("head_recovery",head),("candidate_audit",events),("short_recovery",safety)):
        write_csv(path/(name+".csv"),records)
    stats = {}
    for scene in ("near_high","low_high"):
        same = [g for (s,_),g in grouped.items() if s == scene and {"d00","d11"} <= g.keys()]
        if same:
            stats[scene] = dict(pairs=len(same), chain_seeds=sum(g["d11"]["successes"]>0 for g in same),
                chain_delta=sum(g["d11"]["successes"]-g["d00"]["successes"] for g in same),
                ramp_count_delta=sum(g["d11"]["ramp_count"]-g["d00"]["ramp_count"] for g in same),
                head_median_delta=float(np.median([g["d11"]["head_window_s"]-g["d00"]["head_window_s"] for g in same])),
                safety=sum(g["d11"]["safety"] for g in same))
    complete = len(stats)==2 and all(r["pairs"]==10 for r in stats.values())
    formal = config["name"]=="round5-recovery"
    traffic = complete and all(r["chain_seeds"]>=5 and r["chain_delta"]>0 and r["ramp_count_delta"]>0
                and r["head_median_delta"]<0 and r["safety"]==0 for r in stats.values())
    full_restarts = sum(r["restart_and_next_entry"] for r in head if r["arm"]=="d11")
    support = read_json(path/"recovery_support.json") if (path/"recovery_support.json").is_file() else {}
    safety_ok = support.get("short_ramp_passed") is True
    passed = bool(formal and traffic and full_restarts and support.get("verified_natural_ks") and safety_ok)
    status = ("pass" if passed else "failed" if formal and complete and
              (not traffic or support and not passed) else "awaiting_support" if formal and complete else "diagnostic_only")
    write_json(path/"gate_recovery.json",dict(status=status,passed=passed,formal=formal,traffic_criteria=bool(traffic),
               requirements=stats,restart_through_next_entry=full_restarts,support=support,
               interaction_and_confirmation="allowed" if passed else "not_started"))
    lines = ["# 第五轮 R5-2 队首恢复", "",
             f"运行 {manifest['run_id']}，工程闸门状态为 **{status}**。","",
             *table(["场景","配对","D11 当窗全链路种子","预约全链路差","匝道过线差","队首时长中位配对差（秒）","D11 安全项"],
             [(s,r["pairs"],r["chain_seeds"],r["chain_delta"],r["ramp_count_delta"],
               f'{r["head_median_delta"]:.3f}',r["safety"]) for s,r in stats.items()]),"",
             f"D11 低速重搜后汇入并有后车实际入网的记录 {full_restarts} 条。"
             "D00、D10、D01 与 D11 使用相同到车和判据。D11F 作为开发中的直接汇入备选对照。",""]
    (path/"report.md").write_text("\n".join(lines),encoding="utf-8")
