"""Same-state empty-search audit from formal D11 decisions."""

import ast
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from time import perf_counter

from merge_exp.cli import fingerprint, freeze, read_json, write_json
from merge_exp.driver import LENGTH
from merge_exp.game import gaps, nominal_direct
from merge_exp.metrics import save_figure, write_csv
from merge_exp.round4_graph import windows
from merge_exp.round5_recovery import recovery_wait, settings_for_arm
from merge_exp.safety import sampled_stop
from merge_exp.sim import arrivals, simulate
from round5_candidate_audit import direct_window, guarded_trial, reconstruct
from round5_review import csvrows
from round6_audit import ROOT, RUNS
from round6_replay import model_at


def targets():
    groups = defaultdict(list)
    restarts = defaultdict(set)
    for r in csvrows(RUNS / "round5-recovery/candidate_audit.csv"):
        if r["arm"] != "d11" or not r["task_id"].startswith("e3-"):
            continue
        tick = int(r["tick"])
        key = (r["scene"], int(r["episode_id"].rsplit("-", 1)[1]), r["ego_id"])
        if r["reason"] == "round5_restart_trigger":
            restarts[key].add(tick)
        if r["reason"] == "round4_search" and not int(r["graph_candidates"]) and tick < 7200:
            groups[key].append(dict(tick=tick, speed=float(r["ego_speed"]), position=float(r["ego_s"]),
                                    acceleration=float(r["ego_accel"]), counts=ast.literal_eval(r["graph_counts"])))
    by_seed = defaultdict(list)
    for (scene, seed, ident), rows in sorted(groups.items()):
        if all(r["tick"] < 1200 for r in rows):
            continue
        by_seed[scene, seed].append((ident, rows))
    selected = defaultdict(dict)
    for scene_seed, heads in sorted(by_seed.items()):
        scene, seed = scene_seed
        ident, rows = max(heads, key=lambda item: (len(item[1]), item[0]))
        active = [r for r in rows if r["tick"] >= 1200]
        first_low = next((r for r in rows if r["speed"] <= 0.25), None)
        before, after = [], []
        if first_low:
            before = [r for r in rows if r["tick"] < first_low["tick"]]
            after = [r for r in rows if r["tick"] >= first_low["tick"] + 250 and r["speed"] <= .25]
        for label, row in (
            ("first_window_empty", active[0]),
            ("last_before_low", before[-1] if before else None), ("first_low", first_low),
            ("long_stop", after[0] if after else None),
            ("moving", next((r for r in rows if r["speed"] > 1), None)),
            ("changed_traffic", next((r for r in active if r["tick"] in restarts[scene, seed, ident]), None)),
        ):
            if row is not None:
                entry = selected[scene_seed].setdefault(row["tick"], dict(scene=scene, seed=seed, vehicle_id=ident,
                                                                          labels=[], **row))
                entry["labels"].append(label)
    return selected


def capture(job):
    cfg, scene, seed, selected = job

    def selector(view, now, trip, controller):
        target = selected.get(view.tick)
        if target is not None:
            return "|".join(target["labels"])
        return None

    # After the last observation no candidate in this audit uses the replayed continuation.
    end = (max(selected) + 2) * cfg["dt_sim"]
    settings = dict(cfg, followup=0, count_time=end - cfg["warmup"], collect_snapshots=0)
    out = simulate(settings, scene, seed, "d11", model_at(cfg["baseline_run"]), snapshot_selector=selector)
    for shot in out["snapshots"]:
        tick = shot["tick"]
        target = selected[tick]
        shot["snapshot_id"] = f'{scene["name"]}-{seed}-{shot["ego"]["id"]}-{tick}'
        shot["requested"] = target
        shot["head_state_matched"] = (shot["ego"]["id"] == target["vehicle_id"]
                                      and abs(shot["ego"]["s"] - target["position"]) <= 1e-7
                                      and abs(shot["ego"]["v"] - target["speed"]) <= 1e-7
                                      and abs(shot["ego"]["a"] - target["acceleration"]) <= 1e-7)
    return out["snapshots"]


def complete_future(shot, cfg):
    finish = cfg["warmup"] + cfg["count_time"]
    scheduled = arrivals(shot["scenario"], shot["seed"], finish)
    full = [asdict(a) for a in scheduled if shot["time"] + 1e-9 < a.time < shot["time"] + 60]
    by_id = {r["id"]: r for r in full}
    assert all(a == by_id[a["id"]] for a in shot["future"])
    return dict(shot, future=full, restored_future_arrivals=len(full) - len(shot["future"]))


def audit_snapshot(job):
    cfg, shot = job
    view = reconstruct(shot, cfg)
    base = settings_for_arm(cfg, "d11")
    dt, control = cfg["dt_sim"], cfg["dt_control"]
    variants = (
        ("formal_d11", base, 45), ("only_uncapped", base, 0),
        ("denser_launch", dict(base, graph_stride=0.2), 0),
        ("wider_beam", dict(base, graph_width=18), 0),
        ("denser_speed", dict(base, graph_action_targets=(-3., -2.5, -2., -1.5, -1., -.5, 0., .5, 1., 1.5, 2., 2.5)), 0),
        ("finite_reference", dict(base, graph_stride=0.4, graph_width=18, graph_candidates=24, graph_horizon=12), 0),
    )
    rows, plans = [], {}
    for label, settings, ms in variants:
        start = perf_counter()
        found, counts = windows(view, dt, control, settings, start + ms / 1000 if ms else None)
        natural = [w for w in found if w.info.required_response == "K"]
        ego = view.ego
        stop = sampled_stop(ego.s, ego.v, ego.a, dt, control, view.road.ramp_end - LENGTH / 2)
        _, remaining, required = recovery_wait(view)
        if found:
            status = "candidate_returned"
        elif counts["budget_exhausted"]:
            status = "search_truncated"
        elif not counts["screened"]:
            status = "finite_search_no_reachable_geometry"
        else:
            status = "finite_search_no_nominal_clearance"
        rows.append(dict(snapshot_id=shot["snapshot_id"], source="D11_reconstructed",
                         head_state_matched=shot["head_state_matched"], scene=shot["scenario"]["name"], seed=shot["seed"],
                         vehicle_id=ego.id, t_s=shot["time"], selection=shot["selection"],
                         visible_ids=[c.id for c in view.main if -160 < c.s-ego.s < 290],
                         position_m=ego.s, speed_mps=ego.v, acceleration_mps2=ego.a,
                         remaining_m=remaining, restart_required_m=required, stop_margin_m=stop.margin,
                         variant=label, returned=len(found), natural_returned=len(natural),
                         candidate_ids=[w.info.candidate_id for w in natural], status=status,
                         wall_ms=(perf_counter()-start)*1000, **counts))
        for w in natural[:1]:
            plans.setdefault(w, []).append(label)
    options = nominal_direct(view, dt, gaps(view))
    directs = [w for o in options if (w := direct_window(view, o, cfg)) is not None]
    rows.append(dict(snapshot_id=shot["snapshot_id"], source="D11_reconstructed", head_state_matched=shot["head_state_matched"],
                     scene=shot["scenario"]["name"], seed=shot["seed"], vehicle_id=view.ego.id,
                     variant="immediate_natural_opening", returned=len(directs), natural_returned=len(directs),
                     status="candidate_returned" if directs else "finite_search_empty"))
    for w in directs[:1]:
        plans.setdefault(w, []).append("immediate_natural_opening")
    verified = []
    if plans:
        model = model_at(cfg["baseline_run"])
        base_run = guarded_trial(cfg, shot, None, model, None)
        for plan, labels in plans.items():
            result = guarded_trial(cfg, shot, plan, model, base_run)
            verified.append(dict(snapshot_id=shot["snapshot_id"], candidate_id=plan.info.candidate_id,
                                 variants="|".join(labels), head_state_matched=shot["head_state_matched"], **result))
    return rows, verified


def audit_search(out, workers):
    cfg = freeze(ROOT / "configs/round5_recovery.yaml")
    scenes = {x["name"]: x for x in cfg["scenarios"]}
    chosen = targets()
    write_csv(out / "d11_snapshot_roster.csv", [r for group in chosen.values() for r in group.values()])
    if (out / "d11_snapshots.json").is_file():
        shots = read_json(out / "d11_snapshots.json")
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            jobs = ((cfg, scenes[name], seed, selected) for (name, seed), selected in chosen.items())
            shots = []
            for i, group in enumerate(pool.map(capture, jobs), 1):
                shots.extend(group)
                print(f"R6-1 reconstructed D11 episode {i}/{len(chosen)}", flush=True)
        write_json(out / "d11_snapshots.json", shots)
    shots = [complete_future(s, cfg) for s in shots]
    if any(s["restored_future_arrivals"] for s in shots):
        write_json(out / "d11_snapshots_full_arrivals.json", shots)
    rows, validated = [], []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for audit_rows, trials in pool.map(audit_snapshot, ((cfg, s) for s in shots)):
            rows.extend(audit_rows)
            validated.extend(trials)
    p1 = csvrows(RUNS / "round5-candidate-mpc/candidate_audit.csv")
    write_csv(out / "empty_search_audit.csv", rows + [dict(source="P1_historical", **r) for r in p1])
    write_csv(out / "empty_search_replay.csv", validated)
    verified = [r for r in validated if r["verified"]]
    matched = [s for s in shots if s["head_state_matched"]]
    heads = {(s["scenario"]["name"], s["seed"], s["ego"]["id"]) for s in matched}
    corridor = read_json(out / "gate_corridor.json")
    uncapped_verified = [r for r in verified if "only_uncapped" in r["variants"].split("|")
                         and "formal_d11" not in r["variants"].split("|") and r["head_state_matched"]]
    write_json(out / "gate_diagnosis.json", dict(
        status="pass" if corridor["passed"] and len(heads) >= 10 else "review_required",
        passed=corridor["passed"] and len(heads) >= 10, corridor=corridor,
        requested_snapshots=sum(map(len, chosen.values())), captured_snapshots=len(shots),
        matched_head_kinematics_snapshots=len(matched), matched_heads=len(heads),
        restored_future_arrivals=sum(s["restored_future_arrivals"] for s in shots),
        full_state_exactness="unknown; historical shards contain ego kinematics and decisions, not mainline state",
        same_state_paired_comparisons=len(rows), search_results=dict(Counter(r["status"] for r in rows)),
        tested_candidates=len(validated), verified_candidates=len(verified),
        budget_only_verified_candidates=len(uncapped_verified), p1_reference_snapshots=116,
        finite_search_conclusion="outside the tested actions, speeds and finite horizon, opportunity remains unknown"))
    plot_funnel(out, shots, rows, validated)


def plot_funnel(out, shots, rows, validated):
    import matplotlib.pyplot as plt

    fig, axis = plt.subplots(figsize=(7, 4))
    axis.barh(("D11 snapshots", "With nominal candidate", "Replayed candidates", "Verified candidates"),
              (len(shots), len({r["snapshot_id"] for r in rows if r["returned"]}), len(validated),
               sum(r["verified"] for r in validated)), color="#2a6f97")
    axis.set(xlabel="Count", title="D11 search and replay")
    save_figure(fig, out / "figures", "candidate_funnel")
