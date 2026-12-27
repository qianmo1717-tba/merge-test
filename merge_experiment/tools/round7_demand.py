"""Branch the simulated traffic from one exact 720 s checkpoint per seed and arm."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
import gzip
from pathlib import Path
from time import perf_counter

import numpy as np

from merge_exp.cli import atomic, encode, fingerprint, load_model, read_json, source_files, write_json
from merge_exp.corridor import adverse_corridor
from merge_exp.driver import LENGTH
from merge_exp.metrics import interval, save_figure, write_csv
from merge_exp.round5_recovery import recovery_wait
from merge_exp.safety import sampled_stop
from merge_exp.sim import arrivals, simulate
from round7_audit import HIST, ROOT, RUNS, digest

STOP, END = 720, 1020
SCENARIOS = dict(s00=(False, False), s10=(True, False), s01=(False, True), s11=(True, True))


def schedule_for(master, switches):
    return tuple(a for a in master if a.time < STOP or switches[a.source == "R"])


def snapshot_picker(limit=12):
    labels = defaultdict(set)
    captured = 0

    def select(view, now, trip, controller):
        nonlocal captured
        if captured >= limit or controller.merge is not None:
            return None
        ident, age = view.ego.id, now - trip["admitted"]
        _, remaining, need = recovery_wait(view)
        candidates = (('entry', age <= .25), ('moving', age >= 2 and view.ego.v > 4),
                      ('last_restart_room', view.ego.v > .25 and need < remaining < need + 25),
                      ('braking', view.ego.a < -.25 and view.ego.v > 1), ('first_low', view.ego.v <= .25))
        phase = [label for label, flag in candidates if flag and label not in labels[ident]]
        if phase:
            labels[ident].update(phase)
            captured += 1
            return "|".join(phase)
        return None

    return select


def observe_trace(dt, control):
    trace, envelope = [], []
    first = None

    def capture(view, controller, low_since):
        nonlocal first
        tick = view.tick
        now = tick * dt
        if now < STOP:
            return
        started = controller.merge is not None and controller.merge_started == tick
        if started and first is None:
            first = now
        if tick % (2 if now < STOP + 30 else 10) and not started:
            return
        e = view.ego
        x = view.road.ramp_end - 52.
        rear = max((v for v in view.main if v.s <= x), key=lambda v: v.s, default=None)
        front = min((v for v in view.main if v.s > x), key=lambda v: v.s, default=None)
        trace.append(dict(t_s=now, ego_id=e.id, ego_s=e.s, ego_v=e.v, ego_a=e.a, ego_d=e.d,
                          head_low_since_s=low_since[1] if low_since else None, new_lateral=started,
                          main_present=len(view.main), upstream_of_ego=sum(v.s <= e.s for v in view.main),
                          reference_x_m=x, front_id=front.id if front else None, rear_id=rear.id if rear else None,
                          front_s=front.s if front else None, rear_s=rear.s if rear else None,
                          front_v=front.v if front else None, rear_v=rear.v if rear else None,
                          gap_m=front.s-rear.s-LENGTH if front and rear else None))
        if started and now == first:
            pair = controller.merge.gap
            plan = controller.round4_runtime.merge_window
            if plan is None:
                return
            band = adverse_corridor(view, plan, pair, dt, control)[0]
            for i, t in enumerate(band.times):
                front_s, front_v = (p[i] for p in band.front) if band.front is not None else (None, None)
                rear_s, rear_v = (p[i] for p in band.rear) if band.rear is not None else (None, None)
                finite = lambda value: float(value) if np.isfinite(value) else None
                envelope.append(dict(ego_id=e.id, t_s=now + t, from_start_s=t, plan=plan.info.candidate_id,
                                     front=pair.key[0], rear=pair.key[1], front_s=front_s, front_v=front_v,
                                     rear_s=rear_s, rear_v=rear_v, lower_m=finite(band.lower[i]), upper_m=finite(band.upper[i]),
                                     width_m=finite(band.width[i]), rear_initial_s=pair.rear.s if pair.rear else None,
                                     front_evidence="observed_vehicle" if pair.front and pair.front.source != "boundary"
                                                    else "open_to_outlet" if pair.front is None else "unknown_boundary",
                                     rear_evidence="observed_vehicle" if pair.rear and pair.rear.source != "boundary"
                                                   else "currently_empty_to_ingress" if pair.rear and pair.rear.s == 0 else "unknown_boundary"))
    return capture, trace, envelope


def state_id(state):
    controller = state["controller"]
    queue = {lane: [v.id for v in entries] for lane, entries in state["waiting"].items()}
    vehicle = lambda v: asdict(v) if v is not None else None
    active = controller.round4_runtime.active
    body = dict(tick=state["tick"], head=vehicle(state["ego"]), main=[vehicle(v) for v in state["cars"].values()],
                waiting=queue, last_release=state["last_release"], controller_head=controller.vehicle_id,
                held_jerk=controller.jerk, merge_started=controller.merge_started, signal=controller.last_signal,
                active=active.window.info.candidate_id if active else None,
                next_search=controller.round4_runtime.next_search, last_search=controller.round4_runtime.last_search_tick)
    return digest(body), body


def observed_outcomes(run, checkpoint, trace, envelope, arm, scene, seed, switch):
    steps = [v for v in run["vehicles"] if v["source"] == "R"]
    steps.sort(key=lambda v: (v["scheduled"], v["vehicle_id"]))
    index = {r["vehicle_id"]: i for i, r in enumerate(steps)}
    begun = sorted((v for v in steps if v["merge_start"] is not None and STOP <= v["merge_start"] < END), key=lambda v: v["merge_start"])
    first = begun[0] if begun else {}
    successor = steps[index[first["vehicle_id"]] + 1] if first and index[first["vehicle_id"]] + 1 < len(steps) else {}
    events = [e for e in run["decisions"] if STOP <= e["tick"] * .1 < END]
    decision = next((e for e in events if first and e["reason"] == "round4_shift" and e["executed"] and
                     e["tick"] == round(first["merge_start"] / .1) and e["ego_id"] == first["vehicle_id"]), {})
    first_nominal = next((e for e in events if (e["reason"] == "round6_fallback_attempt" and e.get("options_scored", 0) > 0)
                         or (e["reason"] == "round4_search" and e["graph_counts"]["natural"] > 0)), None)
    approved = next((e for e in events if e["reason"] == "round6_fallback_attempt" and e["fallback_status"] == "execution_pending"), None)
    head = checkpoint["ego"]
    cp_cfg = checkpoint["controller"].settings
    road_end = cp_cfg["road"]["ramp_end"] - LENGTH / 2
    cert = sampled_stop(head.s, head.v, head.a, .1, .2, road_end) if head else None
    first_path = decision.get("candidate", "")
    return dict(scene=scene, seed=seed, arm=arm, demand=switch, checkpoint_sha256=state_id(checkpoint)[0],
                head_720=head.id if head else None, head_s_720=head.s if head else None, head_speed_720=head.v if head else None,
                head_low_since_720=checkpoint["low_since"][1] if checkpoint["low_since"] else None,
                stop_margin_720=cert.margin if cert else None, first_nominal_s=first_nominal["tick"]*.1 if first_nominal else None,
                first_backup_approval_s=approved["tick"]*.1 if approved else None,
                first_shift_s=first.get("merge_start"), first_id=first.get("vehicle_id"), first_merge_s=first.get("merged"),
                next_id=successor.get("vehicle_id"), next_admitted_s=successor.get("admitted"), first_cross_s=first.get("crossing"),
                first_path=("direct" if first_path.endswith(":direct_backup") else "graph") if first_path else None,
                rear_evidence=envelope[0]["rear_evidence"] if envelope else None,
                first_qp_min_width_m=min((r["width_m"] for r in envelope if r["width_m"] is not None), default=None),
                censor_shift_s=END if not first else None, shifts=len(begun),
                merges=sum(v["merged"] is not None and STOP <= v["merged"] < END for v in steps),
                ramp_cross=sum(c["source"] == "R" and STOP <= c["time"] < END for c in run["crossings"]),
                main_cross=sum(c["source"] == "M" and STOP <= c["time"] < END for c in run["crossings"]),
                ramp_scheduled_after_stop=sum(a["source"] == "R" and a["time"] >= STOP for a in run["arrivals"]),
                main_scheduled_after_stop=sum(a["source"] == "M" and a["time"] >= STOP for a in run["arrivals"]),
                safety=sum(run["metrics"][k] for k in ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation", "unchecked_first_steps")))


def worker(job):
    cfg, scene, seed, arm, out = job
    group = f'{scene["name"]}-{seed}-{arm}'
    folder = out / "shards"
    result_path = folder / f"{group}-summary.json"
    if result_path.exists():
        saved = read_json(result_path)
        assert all(fingerprint(out / r["path"]) == r["sha256"] for r in saved["ledger"])
        return saved
    before = perf_counter()
    model = load_model(HIST)
    master = arrivals(scene, seed, END)
    summaries, audits, ledger = [], [], []
    cp = None
    prefix_hash = None
    for switch, flags in SCENARIOS.items():
        observe, trace, band = observe_trace(cfg["dt_sim"], cfg["dt_control"])
        table = schedule_for(master, flags)
        options = dict(arrival_table=table, observe_step=observe)
        if cp is None:
            options.update(checkpoint_at=round(STOP / cfg["dt_sim"]), snapshot_selector=snapshot_picker() if arm == "b11" else None)
        else:
            options["resume_state"] = cp
        run = simulate(cfg, scene, seed, arm, model, **options)
        if cp is None:
            cp = run.pop("checkpoint")
            prefix_hash = digest([v for v in run["vehicles"] if v["scheduled"] < STOP])
        prefix = [r for r in run["arrivals"] if r["time"] < STOP]
        assert prefix == [asdict(a) for a in cp["prefix"]]
        actual_prefix = {v["vehicle_id"]: (v["admitted"] if v["admitted"] is not None and v["admitted"] < STOP else None,
                                           v["merge_start"] if v["merge_start"] is not None and v["merge_start"] < STOP else None,
                                           v["crossing"] if v["crossing"] is not None and v["crossing"] < STOP else None)
                         for v in run["vehicles"] if v["scheduled"] < STOP}
        hist = read_json(RUNS / "round6-registration/manifest.json")["arrival_hashes"].get(f'{scene["name"]}-{seed}')
        if hist:
            assert digest(prefix) == hist
        path = folder / f"{group}-{switch}.json.gz"
        out_data = dict(run, monitor=trace, first_envelope=band, checkpoint_id=state_id(cp)[0],
                        demand=switch, arrivals_sha256=digest(run["arrivals"]))
        atomic(path, gzip.compress(encode(out_data).encode(), compresslevel=4, mtime=0))
        ledger.append(dict(group=group, scenario=switch, status="success", path=path.relative_to(out).as_posix(),
                           sha256=fingerprint(path), arrival_sha256=out_data["arrivals_sha256"]))
        audits.append(dict(scene=scene["name"], seed=seed, arm=arm, scenario=switch, prefix_entries=len(prefix),
                           prefix_main=sum(v["source"] == "M" for v in prefix), prefix_ramp=sum(v["source"] == "R" for v in prefix),
                           prefix_sha256=digest(prefix), historical_prefix_sha256=hist,
                           checkpoint_sha256=out_data["checkpoint_id"], simulated_prefix_sha256=digest(actual_prefix)))
        summaries.append(observed_outcomes(run, cp, trace, band, arm, scene["name"], seed, switch))
    assert len({r["simulated_prefix_sha256"] for r in audits}) == 1
    result = dict(group=group, summaries=summaries, audits=audits, ledger=ledger,
                  state=state_id(cp)[1], wall_s=perf_counter()-before)
    write_json(result_path, result)
    return result


def summarize(out, results, cfg):
    firsts = [item for job in results for item in job["summaries"]]
    ledger = [item for job in results for item in job["ledger"]]
    for name, rows in (("arrival_prefix_audit", [row for job in results for row in job["audits"]]),
                       ("first_service_events", firsts), ("run_ledger", ledger)):
        write_csv(out / f"{name}.csv", rows)
    write_json(out / "checkpoints.json", {job["group"]:job["state"] for job in results})
    matrices = defaultdict(dict)
    for r in firsts:
        matrices[r["scene"],r["arm"],r["seed"]][r["demand"]] = r
    pools = defaultdict(list)
    rows = []
    effects = {"main_when_ramp_stops": ("s10", "s00"), "main_when_ramp_continues": ("s11", "s01"),
               "ramp_when_main_stops": ("s01", "s00"), "ramp_when_main_continues": ("s11", "s10")}
    for (scene, arm, seed), runs in sorted(matrices.items()):
        for name, (a,b) in effects.items():
            for key in ("shifts", "merges", "ramp_cross", "main_cross"):
                delta = runs[a][key] - runs[b][key]
                rows.append(dict(scene=scene, arm=arm, seed=seed, contrast=name, metric=key, difference=delta))
                pools[scene, arm, name, key].append(delta)
    rng = np.random.default_rng(cfg["bootstrap_seed"])
    write_csv(out / "demand_factorial.csv", rows)
    write_csv(out / "demand_effects.csv", [dict(scene=s, arm=a, contrast=c, metric=k,
                         **interval(v, rng, cfg["bootstrap_draws"])) for (s,a,c,k), v in sorted(pools.items())])
    near = {sw: [r for r in firsts if r["scene"] == "near_high" and r["arm"] == "b11" and r["demand"] == sw]
            for sw in SCENARIOS}
    summary = {sw: dict(seeds=len(v), success=sum(r["first_shift_s"] is not None for r in v),
                        ramp_cross=sum(r["ramp_cross"] for r in v), first_times_s=[r["first_shift_s"] for r in v],
                        safety=sum(r["safety"] for r in v)) for sw, v in near.items()}
    write_json(out / "gate_demand.json", dict(status="pass", passed=True, simulations=len(firsts),
               exact_checkpoint_groups=len(results), near_high_b11=summary, same_control_budget=True,
               main_arrival_effect_supported=(summary["s00"]["success"] > summary["s10"]["success"] and
                                              summary["s01"]["success"] > summary["s11"]["success"])))
    plot(out, firsts)


def plot(out, rows):
    import matplotlib.pyplot as plt

    near = [r for r in rows if r["scene"] == "near_high" and r["arm"] == "b11"]
    fig, axis = plt.subplots(figsize=(8, 4.5))
    for i, sc in enumerate(SCENARIOS):
        group = sorted((r for r in near if r["demand"] == sc), key=lambda r: r["seed"])
        if not group:
            continue
        values = [r["first_shift_s"] if r["first_shift_s"] is not None else END for r in group]
        axis.hlines([i] * len(values), STOP, values, color="#c6d9e4", lw=.9)
        for j, (r, value) in enumerate(zip(group, values)):
            axis.scatter(value, i + (j - len(group)/2) * .044, marker="x" if r["first_shift_s"] is None else "o",
                         color="#29739a", s=20)
    axis.axvline(STOP, color=".4", linestyle=":")
    axis.set(yticks=range(4), yticklabels=[s.upper() for s in SCENARIOS], xlabel="First lateral start after branching (s)",
             title="Near-high B11, shared 720 s checkpoints · × right-censored")
    save_figure(fig, out / "figures", "demand_first_service")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=RUNS / "round7-demand")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--smoke", action="store_true")
    args = p.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    base = read_json(RUNS / "round7-diagnosis/gate_baseline.json")
    assert base["passed"]
    cfg = read_json(RUNS / "round6-registration/manifest.json")["configuration"]
    seeds = read_json(RUNS / "round7-diagnosis/seed_registration.json")
    jobs = [(cfg, scene, seed, arm, out) for scene in cfg["scenarios"] for seed in
            (seeds["historical_diagnostics"] if scene["name"] == "near_high" else seeds["low_diagnostic_seeds"])
            for arm in ("b11", "b10")]
    if args.smoke:
        jobs = jobs[:1]
    paths = [ROOT / "tools/round7_demand.py", HIST / "frozen_config.yaml", RUNS / "round7-diagnosis/seed_registration.json"]
    frozen = dict(sources=source_files(), budget_ms=[45,170,185,200], configuration=cfg, workers=args.workers,
                  inputs={p.relative_to(ROOT).as_posix():fingerprint(p) for p in paths},
                  tasks=[dict(scene=s["name"], seed=seed, arm=a, branches=list(SCENARIOS)) for _,s,seed,a,_ in jobs])
    registered = out / "registration.json"
    if registered.exists():
        assert read_json(registered) == frozen
    else:
        write_json(registered, frozen)
    completed = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        pending = {pool.submit(worker, job): job for job in jobs}
        for i, f in enumerate(as_completed(pending), 1):
            result = f.result()
            completed.append(result)
            print(f"R7-1 {i}/{len(jobs)} checkpoints, {result['group']}", flush=True)
    summarize(out, sorted(completed, key=lambda r: r["group"]), cfg)


if __name__ == "__main__":
    main()
