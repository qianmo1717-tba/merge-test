"""Capture post-handoff states and verify FIFO service in continuously loaded development runs."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from copy import copy
from dataclasses import asdict
import gzip
import pickle
from pathlib import Path

import yaml

from merge_exp.cli import atomic, fingerprint, load_model, read_json, source_files, write_json
from merge_exp.driver import LENGTH
from merge_exp.metrics import save_figure, write_csv
from merge_exp.round5_stop import SAFETY
from merge_exp.safety import sampled_stop
from merge_exp.sim import arrivals, simulate
from round7_develop import load_gzip, save_gzip
from round8_audit import digest
from round8_pilot import focal_outcomes
from round9_audit import BASE, OUT

FIXED = frozenset((1500, 3000, 4500, 6000, 7500, 9000))
WINDOW = (120, 720)


def phase(t):
    return "warmup" if t < 120 else "window" if t < 720 else "continued"


def collect(job):
    out, cfg, case, seed, arm = job
    scene = case["name"]
    tag = f"{scene}-{seed}-{arm}"
    folder = out / "development_shards"
    ledger = folder / f"{tag}.json"
    if ledger.exists():
        data = read_json(ledger)
        for row in data["snapshots"] + [data]:
            assert fingerprint(out / row["file"]) == row["sha256"]
        return data
    models = load_model(BASE)
    schedule = arrivals(case, seed, 1020)
    prefix_hash = digest([asdict(a) for a in schedule])
    events, pending, relayed, seen, captured_views = {}, {}, {}, set(), {}
    last_head = None

    def select(tick, ego, waiting, ctrl):
        nonlocal last_head
        if ego is not None:
            last_head = ego.id
        if ego is None and waiting["R"] and last_head is not None and last_head != waiting["R"][0].id:
            e2 = waiting["R"][0].id
            entry = (last_head, e2)
            if e2 not in pending and e2 not in relayed:
                pending[e2] = (tick, last_head, waiting["R"][1].id if len(waiting["R"]) > 1 else None)
                events[tick] = ("queue_release_before_admission", *entry, pending[e2][2])
                return events[tick]
        if tick % 2 or ego is None or ctrl.merge is not None:
            return None
        row = relayed.get(ego.id)
        label = None
        if row:
            entered_tick, _, _ = row
            if (ego.id, "first_control") not in seen:
                label = "first_control"
            elif ego.a < -0.15 and ego.v > .25 and (ego.id, "first_deceleration") not in seen:
                label = "first_deceleration"
            elif ego.v <= .25 and (ego.id, "low_speed") not in seen:
                label = "low_speed"
            elif tick - entered_tick <= 50 and ctrl.round4_runtime.active is not None and (ego.id, "first_active") not in seen:
                label = "first_active"
        if not label and tick in FIXED:
            label = "time_sample"
        if not label:
            return None
        seen.add((ego.id, label))
        row = row or (None, None, None)
        events[tick] = (label, row[1], ego.id, row[2])
        return events[tick]

    def observe(view, ctrl, _):
        tick = view.tick
        head = view.ego.id
        if head in pending:
            relayed[head] = pending.pop(head)
        if tick in events:
            captured_views[tick] = view

    raw = simulate(cfg, case, seed, arm, models, arrival_table=schedule, checkpoint_selector=select, observe_step=observe)
    rows = []
    for (label, e1, e2, e3), cp in raw.pop("checkpoints"):
        tick = cp["tick"]
        view = captured_views.get(tick)
        controller = cp["controller"]
        runtime = controller.round4_runtime
        if view is None:
            continue
        name = f"{tag}-{e2}-{tick}"
        portable = dict(cp, controller=copy(controller))
        portable["controller"].models = None
        path = out / "successor_checkpoints" / f"{name}.pkl.gz"
        atomic(path, gzip.compress(pickle.dumps((portable, view), protocol=5), compresslevel=3, mtime=0))
        e = view.ego
        tail = view.road.ramp_end-LENGTH/2
        stop = sampled_stop(e.s,e.v,e.a,.1,.2,tail,mode="comfort")
        rows.append(dict(snapshot_id=name, scene=scene, seed=seed, arm=arm, tick=tick, time_s=tick*.1,
                         phase=phase(tick*.1), selection=label, e1=e1, e2=e2, e3=e3, observed_ego=e.id,
                         ego_s=e.s, ego_v=e.v, ego_a=e.a, tail_room_m=tail-e.s, comfort_stop_status=stop.status,
                         comfort_stop_margin_m=stop.margin, main_visible=len(view.main), queued_ramp=len(cp["waiting"]["R"]),
                         controller_head=controller.vehicle_id, runtime_head=runtime.head,
                         plan_candidate=runtime.active.window.info.candidate_id if runtime.active else None,
                         next_search_tick=runtime.next_search, last_search_tick=runtime.last_search_tick,
                         prefix_reservations=len(cp["prefix"]), prefix_sha256=digest([asdict(a) for a in cp["prefix"]]),
                         arrivals_sha256=prefix_hash, file=path.relative_to(out).as_posix(), sha256=fingerprint(path)))
    raw_path = folder / f"{tag}.json.gz"
    save_gzip(raw_path, raw)
    data = dict(task=tag, scene=scene, seed=seed, arm=arm, file=raw_path.relative_to(out).as_posix(),
                sha256=fingerprint(raw_path), arrivals_sha256=prefix_hash, snapshots=rows)
    write_json(ledger, data)
    return data


def safe_ramp(raw, trip):
    return not any(h["type"] in ("gap_violation", "collision", "out_of_bounds") and
                   trip["vehicle_id"] in h["vehicle_ids"].split("|") for h in raw["hazards"])


def evaluate(raw, meta):
    ramp = sorted((r for r in raw["vehicles"] if r["source"] == "R"), key=lambda r:(r["scheduled"], r["vehicle_id"]))
    paths = {r["ego_id"]:r for r in focal_outcomes(raw, 1020)}
    admitted = [i for i, r in enumerate(ramp) if r["admitted"] is not None]
    assert list(range(len(admitted))) == admitted
    data = dict(task=meta["task"], scene=meta["scene"], seed=meta["seed"], arm=meta["arm"])
    heads, decisions = [], {}
    for r in raw["decisions"]:
        decisions.setdefault(r["ego_id"], []).append(r)
    failures = []
    for i, e1 in enumerate(ramp[:-2]):
        a = paths.get(e1["vehicle_id"])
        if not a or not a["proved_relay"]:
            continue
        e2, e3 = ramp[i+1:i+3]
        b = paths.get(e2["vehicle_id"])
        relayed_twice = bool(b and b["proved_relay"] and b["next_id"] == e3["vehicle_id"])
        e1_merge = e1["merged"]
        e2_end = e2["merged"]
        completed = e2_end is not None and safe_ramp(raw,e2)
        trace = decisions.get(e2["vehicle_id"], [])
        scans = [r for r in trace if r["reason"] == "round4_search"]
        approved = next((r for r in trace if r["reason"]=="round4_plan" and r["executed"]),None)
        heads.append(dict(**data, phase=phase(e1_merge), e1=e1["vehicle_id"], e2=e2["vehicle_id"], e3=e3["vehicle_id"],
                          e1_appointment_s=e1["scheduled"], e1_entry_s=e1["admitted"], e1_start_s=e1["merge_start"],
                          e1_merge_s=e1_merge, e1_cross_s=e1["crossing"], e1_path=a["source"],
                          e2_appointment_s=e2["scheduled"], e2_entry_s=e2["admitted"], e2_start_s=e2["merge_start"],
                          e2_merge_s=e2_end, e2_cross_s=e2["crossing"], e2_path=b["source"] if b else None,
                          e3_appointment_s=e3["scheduled"], e3_entry_s=e3["admitted"], e3_start_s=e3["merge_start"],
                          e3_merge_s=e3["merged"], e3_cross_s=e3["crossing"], e2_completed_safely=completed,
                          e2_right_censored=e2_end is None, e1_e2_interval_s=(e2_end if e2_end is not None else 1020)-e1_merge,
                          e2_searches=len(scans), e2_first_search_s=scans[0]["tick"]*.1 if scans else None,
                          e2_first_plan_s=approved["tick"]*.1 if approved else None,
                          e2_first_candidate=approved.get("candidate") if approved else None,
                          e2_first_front=approved["front_id"] if approved else None, e2_first_rear=approved["rear_id"] if approved else None,
                          two_safe_relays=relayed_twice, formal_window_chain=bool(relayed_twice and
                              120<=e1_merge<720 and 120<=e2_end<720 and 120<=e3["admitted"]<720)))
        reasons = Counter()
        for search in scans:
            c = search["graph_counts"]
            reasons["budget_exhausted"] += int(c.get("budget_exhausted",False))
            reasons["real_pair_budget_exhausted"] += int(c.get("real_budget_exhausted",False))
            reasons["no_nominal_candidate_in_finite_search"] += int(not search["graph_candidates"])
            reasons["checked_pairs_with_empty_position_band"] += c.get("real_corridor_empty",0)
        for d in trace:
            if d["reason"] in ("round4_prefix_rejected","round4_shift_rejected","round4_window_lost","guard_no_safe_action"):
                reasons[d.get("reject_reason") or d.get("guard_reason") or d["reason"]] += 1
        failures.extend(dict(**data,e2=e2["vehicle_id"],mechanism=k,events=v) for k,v in sorted(reasons.items()) if v)
    backlog = []
    for t in range(120,1021,60):
        for cohort in ("pre_window", "window", "continued"):
            cohort_trips = [r for r in ramp if phase(r["scheduled"])==cohort]
            pending = [r for r in cohort_trips if r["scheduled"]<t and (r["admitted"] is None or r["admitted"]>=t)]
            backlog.append(dict(**data,time_s=t,cohort=cohort,backlog=len(pending),
                longest_current_wait_s=max((t-r["scheduled"] for r in pending),default=None),
                entries=sum(r["admitted"] is not None and t-60<=r["admitted"]<t for r in cohort_trips),
                crossings=sum(r["crossing"] is not None and t-60<=r["crossing"]<t for r in cohort_trips)))
    return heads, failures, backlog


def plots(out, heads, backlog):
    import matplotlib.pyplot as plt

    near = [r for r in heads if r["scene"]=="near_high" and r["arm"]=="w10"]
    if near:
        rows = sorted(near,key=lambda r:(r["seed"],r["e1_merge_s"]))
        fig, ax = plt.subplots(figsize=(10,max(4,len(rows)*.22)))
        for i,r in enumerate(rows):
            x = r["e1_merge_s"]
            y = r["e2_merge_s"] if r["e2_merge_s"] is not None else 1020
            ax.plot([x,y],[i,i],color="#558e93")
            ax.scatter([x,y],[i,i],marker="x" if r["e2_right_censored"] else "o",color="#21545b",s=20)
        ax.axvspan(120,720,alpha=.1,color="#32a890")
        ax.set(xlabel="Simulation time (s)",yticks=range(len(rows)),
               yticklabels=[f"{r['seed']} {r['e1']} → {r['e2']}" for r in rows])
        save_figure(fig,out/"figures","successor_intervals")
    fig, axes = plt.subplots(1,2,figsize=(9,3.5))
    for i, scene in enumerate(("near_high","low_high")):
        for cohort in ("pre_window","window"):
            rows=[r for r in backlog if r["scene"]==scene and r["arm"]=="w10" and r["cohort"]==cohort]
            ts=sorted({r["time_s"] for r in rows})
            mean=[sum(r["backlog"] for r in rows if r["time_s"]==t)/sum(r["time_s"]==t for r in rows) for t in ts]
            axes[i].plot(ts,mean,label=cohort)
        axes[i].set(xlabel="Simulation time (s)",title=scene)
    axes[0].set_ylabel("Mean waiting bookings")
    axes[0].legend()
    save_figure(fig,out/"figures","appointment_backlog")


def run(out, workers):
    baseline = read_json(out/"gate_baseline.json")
    assert baseline["passed"]
    settings = yaml.safe_load((BASE/"frozen_config.yaml").read_text(encoding="utf8"))
    seeds = read_json(out/"seed_registration.json")["reserved"]["development"]
    jobs=[(out,settings,c,seed,"w10") for c in settings["scenarios"]
          for seed in (seeds if c["name"]=="near_high" else seeds[:3])]
    provenance=dict(tasks=[f'{c["name"]}-{s}-{a}' for _,_,c,s,a in jobs], source=source_files(),
                    capture_source_sha256=fingerprint(Path(__file__)), end_s=1020, time_samples=sorted(FIXED),
                    historical_cfg_sha256=baseline["frozen_config_sha256"], forecast_scope="current full-road occupancy",
                    independence="development only", safety_baseline="unchanged W10 for diagnosis")
    reg = out/"successor_capture_registration.json"
    if reg.exists():
        assert read_json(reg)==provenance, "Use a new batch for modified capture logic"
    else:
        write_json(reg,provenance)
    results=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for f in as_completed([pool.submit(collect,j) for j in jobs]):
            data=f.result()
            results.append(data)
            print(f"R9-1 captured {len(results)}/{len(jobs)} {data['task']}: {len(data['snapshots'])} states",flush=True)
    results.sort(key=lambda r:r["task"])
    snapshots=[r for m in results for r in m["snapshots"]]
    ledger, heads, failures, backlog=[],[],[],[]
    for item in results:
        raw=load_gzip(out/item["file"])
        assert digest(raw["arrivals"])==item["arrivals_sha256"]
        a,b,c=evaluate(raw,item)
        heads.extend(a); failures.extend(b); backlog.extend(c)
        ledger.append({k:v for k,v in item.items() if k!="snapshots"} | {k:raw["metrics"][k] for k in SAFETY})
    for name, data in (("successor_snapshot_inventory",snapshots),("successive_release_trace",heads),
                       ("observed_candidate_failures",failures),("headway_and_backlog",backlog),("development_run_ledger",ledger)):
        write_csv(out/f"{name}.csv",data)
    plots(out,heads,backlog)
    near=[r for r in heads if r["scene"]=="near_high"]
    witness=[r for r in near if r["two_safe_relays"]]
    gate=dict(status="diagnostics_complete",passed=False,diagnostic_tasks=len(ledger),exact_checkpoints=len(snapshots),
              near_queues=len({(r["seed"],r["e2"]) for r in near}), near_right_censored=sum(r["e2_right_censored"] for r in near),
              baseline_double_relays=len(witness), baseline_double_relay_seeds=sorted({r["seed"] for r in witness}),
              baseline_window_double_relays=sum(r["formal_window_chain"] for r in witness),
              candidate_repair_frozen=False,recovery_authorized=False)
    write_json(out/"gate_development_capture.json",gate)
    print(gate,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=OUT)
    p.add_argument("--workers",type=int,default=4)
    args=p.parse_args()
    run(args.out.resolve(),args.workers)

