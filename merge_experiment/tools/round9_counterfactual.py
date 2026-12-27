"""Isolate successor-start mechanisms on matched development checkpoints."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter

import yaml

from merge_exp import round4_control as ctl, round8 as moving
from merge_exp.cli import fingerprint, load_model, read_json, write_json
from merge_exp.corridor import adverse_corridor
from merge_exp.metrics import write_csv
from merge_exp.round5_stop import SAFETY
from merge_exp.sim import Controller, arrivals, simulate
from round5_review import csvrows
from round7_develop import save_gzip
from round8_capture import open_checkpoint
from round9_audit import BASE, OUT
from round9_capture import safe_ramp

VARIANTS = ("reference", "offline_budget_only", "handoff_clear", "reachable_speed_grid",
            "local_only", "immediate_direct_only")


def work(job):
    out, cfg, snapshot, variant = job
    cp, view = open_checkpoint(out,snapshot)
    tick = cp["tick"]
    scene = next(c for c in cfg["scenarios"] if c["name"]==snapshot["scene"])
    seed = int(snapshot["seed"])
    schedule = arrivals(scene,seed,1020)
    model = load_model(BASE)
    e2_id = view.ego.id
    source_steps = []
    executed = {}
    clear = variant in ("handoff_clear", "handoff_and_speed_grid")
    unbounded = variant == "offline_budget_only"
    expanded = variant in ("reachable_speed_grid", "handoff_and_speed_grid")
    immediate = variant == "immediate_direct_only"
    local = variant == "local_only"
    base_timed, base_calc, base_search, base_solve = Controller.timed_step, Controller.calculate, moving.real_windows, ctl.recovery_shift

    def timed(controller, observed):
        if observed.tick != tick or observed.ego.id != e2_id:
            return base_timed(controller, observed)
        same_traffic = observed == view
        executed.update(same_observable=same_traffic)
        if not same_traffic:
            raise ValueError(f"Observable state changed at {snapshot['snapshot_id']}")
        previous = controller.settings
        if unbounded:
            controller.settings = dict(previous,enforce_deadline=False,graph_budget_ms=0)
        elif local:
            controller.settings = dict(previous,round8_local_only=True,round7_local_coverage=True)
        try:
            return base_timed(controller, observed)
        finally:
            controller.settings = previous

    def calculate(controller, observed):
        if observed.tick == tick and observed.ego.id == e2_id:
            r = controller.round4_runtime
            executed.update(previous_owner=controller.vehicle_id, previous_runtime_owner=r.head,
                            active_before=bool(r.active), merge_before=bool(controller.merge),
                            previous_search_tick=r.next_search, predecision_signal=controller.last_signal)
            if clear:
                controller.reset_for(observed.ego)
                controller.jerk = 0.
                controller.observation = None
                controller.option = None
                r.interrupt()
                r.merge_window = None
                r.next_search = observed.tick
                r.last_search_tick = r.last_restart_signature = r.last_wait_sample = None
                r.head = observed.ego.id
            if immediate:
                controller.reset_for(observed.ego)
                if r.head != observed.ego.id:
                    r.interrupt()
                    r.merge_window = None
                    r.head = observed.ego.id
                j = r.direct_backup(controller,observed,perf_counter(),"round9_same_state_immediate")
                return j if j is not None else r.wait(controller,observed)
        return base_calc(controller,observed)

    def search(observed, dt, period, settings, pairs=None, deadline=None, **kw):
        if observed.tick != tick or observed.ego.id != e2_id:
            return base_search(observed,dt,period,settings,pairs,deadline,**kw)
        picked, counts, closest = base_search(observed,dt,period,settings,pairs,deadline,expanded=expanded)
        for w in picked or ([closest] if closest else []):
            source_steps.append(dict(candidate=w.info.candidate_id, front=w.info.front_id, rear=w.info.rear_id,
                    admissible=w in picked, launch_delay=w.shift_step*period, alignment_speed=w.info.v_align,
                    approach_target=w.approach_target, nominal_min_margin=w.nominal_min_margin,
                    tail_stop_margin=w.comfort_stop_margin, alignment_min=w.alignment_interval[0],
                    alignment_max=w.alignment_interval[1], **counts))
        return picked, counts, closest

    solve_trials=[]
    def solve(controller, observed, w, pair, elapsed=0.):
        command=base_solve(controller, observed,w,pair,elapsed)
        if not elapsed and observed.ego.id == e2_id and observed.tick<tick+100:
            solve_trials.append((observed,w,pair,command is not None))
        return command

    Controller.timed_step, Controller.calculate, moving.real_windows, ctl.recovery_shift = timed, calculate, search, solve
    try:
        raw=simulate(cfg,scene,seed,snapshot["arm"],model,arrival_table=schedule,resume_state=cp,stop_at_tick=tick+300)
    finally:
        Controller.timed_step, Controller.calculate, moving.real_windows, ctl.recovery_shift = base_timed,base_calc,base_search,base_solve
    trips = {r["vehicle_id"]:r for r in raw["vehicles"]}
    focal = trips[e2_id]
    third = trips.get(snapshot["e3"],{})
    events = [d for d in raw["decisions"] if d["ego_id"]==e2_id and tick<=d["tick"]<tick+300]
    initial = [d for d in events if d["tick"]==tick]
    scan = next((d for d in initial if d["reason"]=="round4_search"),{})
    evaluated = []
    for observed,w,pair,solved in solve_trials:
        band,pf,pr=adverse_corridor(observed,w,pair,.1,.2)
        first=next((i for i,width in enumerate(band.width) if width<0),None)
        evaluated.append(dict(tick=observed.tick,candidate=w.info.candidate_id,front=pair.key[0],rear=pair.key[1],
              solved=solved,first_negative_at_s=float(band.times[first]) if first is not None else None,
              lower=float(band.lower[first]) if first is not None else None,
              upper=float(band.upper[first]) if first is not None else None))
    summary = dict(snapshot_id=snapshot["snapshot_id"],scene=scene["name"],seed=seed,phase=snapshot["phase"],
                 selection=snapshot["selection"],e1=snapshot["e1"],e2=e2_id,e3=snapshot["e3"],variant=variant,tick=tick,
                 searched_immediately=bool(scan),instant_nominal_count=scan.get("graph_candidates"),
                 instant_real_budget_exhausted=scan.get("graph_counts",{}).get("real_budget_exhausted"),
                 instant_graph_budget_exhausted=scan.get("graph_counts",{}).get("budget_exhausted"),
                 first_search_s=next((d["tick"]*.1 for d in events if d["reason"]=="round4_search"),None),
                 first_plan_s=next((d["tick"]*.1 for d in events if d["reason"]=="round4_plan" and d["executed"]),None),
                 focal_start_s=focal["merge_start"],focal_merge_s=focal["merged"],
                 e3_entry_s=third.get("admitted"),e2_safe=bool(focal["merged"] is not None and safe_ramp(raw,focal)),
                 e3_waiting_at_e2_shift=bool(focal["merge_start"] is not None and third and third["scheduled"]<=focal["merge_start"]),
                 censored_at_s=(tick+300)*.1,**executed)
    failures=Counter(d.get("reject_reason") or d.get("guard_reason") or d.get("fallback_status") or d["reason"]
                     for d in events if d["reason"] in ("round4_prefix_rejected","round4_shift_rejected","round4_window_lost",
                                                         "round6_fallback_attempt","round4_deadline","guard_no_safe_action"))
    tag=f"{snapshot['snapshot_id']}-{snapshot['selection']}-{variant}"
    path=out/"counterfactual_shards"/f"{tag}.json.gz"
    save_gzip(path,dict(case=summary,vehicles=[focal,third],hazards=raw["hazards"],decisions=events,scored=source_steps,solves=evaluated,
                       safety={k:raw["metrics"][k] for k in SAFETY},arrivals_sha256=snapshot["arrivals_sha256"],snapshot_sha256=snapshot["sha256"]))
    record=summary|dict(file=path.relative_to(out).as_posix(),sha256=fingerprint(path))
    return record, [dict(snapshot_id=snapshot["snapshot_id"],variant=variant,stage=k,events=n) for k,n in failures.items()], \
        [dict(snapshot_id=snapshot["snapshot_id"],variant=variant,**x) for x in source_steps], \
        [dict(snapshot_id=snapshot["snapshot_id"],variant=variant,**x) for x in evaluated]


def run(out, workers, entry_exact=False):
    assert read_json(out/"gate_development_capture.json")["status"]=="diagnostics_complete"
    cfg=yaml.safe_load((BASE/"frozen_config.yaml").read_text(encoding="utf8"))
    snapshots=csvrows(out/"successor_snapshot_inventory.csv")
    first=sorted((r for r in snapshots if r["scene"]=="near_high" and r["selection"]=="first_control"),
                 key=lambda r:(r["phase"]=="warmup",int(r["seed"]),int(r["tick"])))
    primary=[]
    for seed in sorted({r["seed"] for r in first}):
        primary.append(next(r for r in first if r["seed"]==seed))
    chosen={r["snapshot_id"] for r in primary}
    primary.extend(r for r in first if r["snapshot_id"] not in chosen)
    selected=primary[:12]
    early_keys={(r["seed"],r["e2"]) for r in selected[:4]}
    selected.extend(r for r in snapshots if (r["seed"],r["e2"]) in early_keys and r["selection"]=="low_speed" and r["scene"]=="near_high")
    suffix = "_entry_exact" if entry_exact else ""
    variants = VARIANTS
    if entry_exact:
        entries={(r["seed"],r["e2"]):int(r["tick"]) for r in snapshots
                 if r["scene"]=="near_high" and r["selection"]=="queue_release_before_admission"
                 and r["e2"]==r["observed_ego"]}
        by_queue={}
        for r in snapshots:
            key=r["seed"],r["e2"]
            t=entries.get(key)
            if r["scene"]=="near_high" and t is not None and int(r["tick"])==t+t%2 and r["observed_ego"]==r["e2"]:
                by_queue[key]=dict(r,selection="exact_effective_entry_cycle")
        first=sorted(by_queue.values(),key=lambda r:(r["phase"]=="warmup",int(r["seed"]),int(r["tick"])))
        seed_set=set()
        selected=[]
        for r in first:
            if r["seed"] not in seed_set:
                seed_set.add(r["seed"])
                selected.append(r)
        picked={r["snapshot_id"] for r in selected}
        selected.extend(r for r in first if r["snapshot_id"] not in picked)
        selected=selected[:12]
        assert selected, "No exact entry checkpoint"
        variants=("reference","handoff_clear","reachable_speed_grid","handoff_and_speed_grid","offline_budget_only")
    registration=dict(snapshots=[r["snapshot_id"] for r in selected], variants=variants, source=fingerprint(Path(__file__)),
                      inventory_sha256=fingerprint(out/"successor_snapshot_inventory.csv"), end_after_observation_s=30)
    write_json(out/f"counterfactual_registration{suffix}.json",registration)
    cases,failures,candidates,bands=[],[],[],[]
    jobs=[(out,cfg,r,v) for r in selected for v in variants]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i,f in enumerate(as_completed([pool.submit(work,j) for j in jobs]),1):
            a,b,c,d=f.result()
            cases.append(a); failures.extend(b); candidates.extend(c); bands.extend(d)
            if i%12==0 or i==len(jobs):
                print(f"R9-1 completed {i}/{len(jobs)} same-state replays",flush=True)
    cases.sort(key=lambda r:(r["snapshot_id"],r["variant"]))
    for k,v in (("handoff_counterfactual",cases),("candidate_failures",failures),("candidate_alignment",candidates),("candidate_execution_qp",bands)):
        write_csv(out/f"{k}{suffix}.csv",v)
    groups=defaultdict(dict)
    for c in cases:
        groups[c["snapshot_id"]][c["variant"]]=c
    dev=read_json(out/"gate_development_capture.json")
    metrics={}
    for variant in variants:
        rows=[group[variant] for group in groups.values()]
        metrics[variant]=dict(states=len(rows), immediate_searches=sum(r["searched_immediately"] for r in rows),
             safe_merges=sum(r["e2_safe"] for r in rows), second_relays=sum(r["e2_safe"] and r["e3_entry_s"] is not None
                and r["e3_waiting_at_e2_shift"] for r in rows),
             added_safe_merges_vs_reference=sum(g[variant]["e2_safe"] and not g["reference"]["e2_safe"] for g in groups.values()))
    write_json(out/f"gate_development{suffix}.json",dict(dev, status="diagnostics_complete_recovery_blocked",
             same_state_trials=len(cases), distinct_queues=len({(r["seed"],r["e2"]) for r in selected}),
             same_state=metrics, tested_candidate_policy_frozen=False, formal_recovery_authorized=False))
    print(metrics,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=OUT)
    p.add_argument("--workers",type=int,default=4)
    p.add_argument("--entry-exact",action="store_true")
    args=p.parse_args()
    run(args.out.resolve(),args.workers,args.entry_exact)

