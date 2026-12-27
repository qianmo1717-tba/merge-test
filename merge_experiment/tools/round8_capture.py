"""Capture exact physical and controller checkpoints under continued arrivals."""

from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
import gzip
import pickle
from pathlib import Path

from merge_exp.cli import atomic, fingerprint, load_model, read_json, source_files, write_json
from merge_exp.metrics import write_csv
from merge_exp.sim import arrivals, simulate
from round7_demand import state_id
from round8_audit import ROOT, RUNS, digest

HIST=RUNS/"round7-recovery"
FIXED={1500,3600,5900,7800,9300}


def checkpoint_job(job):
    cfg, scene, seed, target, out = job
    name=f'{scene["name"]}-{seed}'
    folder=out/"checkpoints"
    memo=folder/f"{name}.json"
    if memo.exists():
        ledger=read_json(memo)
        for row in ledger["snapshots"]:
            assert fingerprint(out/row["file"])==row["sha256"]
        return ledger
    model=load_model(HIST)
    master=arrivals(scene,seed,1020)
    scheduled=digest([asdict(a) for a in master])
    seen=defaultdict(set)
    requested={}
    states={}
    selected_seed=seed in range(89101,89111)

    def choose(tick,ego,waiting,controller):
        if ego is None or tick%2 or controller.merge is not None:
            return None
        age=next((d["tick"] for d in reversed(controller.events[-30:]) if d["reason"]=="initial_feasibility" and d["ego_id"]==ego.id),None)
        flags=set()
        if tick in FIXED or tick==target:
            flags.add("fixed" if tick in FIXED else "historical_first_reject_time")
        active=seen[ego.id]
        # Keep each mechanism once per episode, plus fixed unselected times and the first queued successor.
        if "warmup_head" not in requested.values() and not active and age is not None and tick-age<=4 and tick<1200:
            flags.add("warmup_head")
        if waiting["R"] and "queued_moving" not in seen["episode"] and ego.v>=3:
            flags.add("queued_moving")
        if waiting["R"] and "queued_early_entry" not in seen["episode"] and age is not None and tick-age<=4:
            flags.add("queued_early_entry")
        if ego.v>=2 and ego.a<-.25 and "before_slow" not in seen["episode"]:
            flags.add("before_slow")
        if ego.v<=.25 and "first_low" not in seen["episode"]:
            flags.add("first_low")
        if tick>=7200 and "rejected_backup" not in seen["episode"] and any(
                e["tick"]>=tick-2 and e["reason"]=="round4_shift_rejected" and (e.get("candidate") or "").endswith(":direct_backup")
                for e in controller.events[-12:]):
            flags.add("rejected_backup")
        if not flags or len(requested)>=14:
            return None
        selected="|".join(sorted(flags))
        active.update(flags)
        seen["episode"].update(flags)
        requested[tick]=selected
        return selected

    def observe(view,controller,low_since):
        if view.tick in requested:
            states[view.tick]=view

    run=simulate(cfg,scene,seed,"c00",model,arrival_table=master,checkpoint_selector=choose,observe_step=observe)
    rows=[]
    for selection, checkpoint in run["checkpoints"]:
        tick=checkpoint["tick"]
        view=states[tick]
        head=view.ego
        cp_id, _ = state_id(checkpoint)
        checkpoint["controller"].models=None
        path=folder/f"{name}-{head.id}-{tick}.pkl.gz"
        atomic(path,gzip.compress(pickle.dumps((checkpoint,view),protocol=5),compresslevel=4,mtime=0))
        queue=[asdict(a) for a in checkpoint["waiting"]["R"]]
        rows.append(dict(snapshot_id=path.name.removesuffix(".pkl.gz"),scene=scene["name"],seed=seed,ego_id=head.id,
                         time_s=tick*.1,tick=tick,selection=selection,window_phase="warmup" if tick<1200 else "window" if tick<7200 else "continued",
                         current_head_s=head.s,current_head_v=head.v,current_head_a=head.a,
                         queued_next_id=queue[0]["id"] if queue else None,queued_next_appointment_s=queue[0]["time"] if queue else None,
                         queued_n=len(queue),current_main=len(view.main),active_candidate=(checkpoint["controller"].round4_runtime.active.window.info.candidate_id
                             if checkpoint["controller"].round4_runtime.active else None),
                         next_event_index=len(checkpoint["prefix"]),checkpoint_sha256=cp_id,full_arrivals_sha256=scheduled,
                         replay_source="r7_seed_new_exact_simulation" if selected_seed else "r8_development_exact_simulation",
                         file=path.relative_to(out).as_posix(),sha256=fingerprint(path)))
    ledger=dict(task=name,scene=scene["name"],seed=seed,simulator_arm="c00",arrivals_sha256=scheduled,
                snapshots=rows,ramp_cross=run["metrics"]["ramp_count"],final_crossing_ids=digest(run["crossings"]))
    write_json(memo,ledger)
    return ledger


def open_checkpoint(out, row):
    path=out/row["file"]
    if fingerprint(path)!=row["sha256"]:
        raise ValueError(f"Checkpoint hash mismatch for {path.name}")
    with gzip.open(path,"rb") as stream:
        return pickle.load(stream)


def capture(out,workers):
    from round5_review import csvrows

    assert read_json(out/"gate_baseline.json")["passed"]
    seeds=read_json(out/"seed_registration.json")["reserved"]["development"]
    cfg=read_json(RUNS/"round7-registration/manifest.json")["configuration"]
    old={int(r["seed"]):round(float(r["time_s"])*10) for r in csvrows(RUNS/"round7-demand/continuing_first_approval_details.csv") if r["demand"]=="s11"}
    jobs=[(cfg,case,seed,old.get(seed),out) for case in cfg["scenarios"]
          for seed in ((seeds+[89101,89106]) if case["name"]=="near_high" else seeds[:4])]
    registration=out/"capture_registration.json"
    data=dict(checkpoint_source="round7 C00 profile",sources=source_files(),settings=cfg,workers=workers,
              planned=[dict(scene=j[1]["name"],seed=j[2],fixed_ticks=sorted(FIXED),target_rejection_tick=j[3]) for j in jobs],
              deadlines_ms=[45,170,185,200],scope="physical checkpoint before arrivals; captured control observation after admissions, before integration")
    if registration.exists():
        prior=read_json(registration)
        assert prior["planned"]==data["planned"] and prior["settings"]==data["settings"]
        missing=[j for j in jobs if not (out/"checkpoints"/f'{j[1]["name"]}-{j[2]}.json').exists()]
        if missing and prior["sources"]!=data["sources"]:
            raise ValueError("Capture source changed with outstanding tasks")
        frozen_sources=prior["sources"]
    else:
        write_json(registration,data)
        frozen_sources=data["sources"]
    results=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for index, future in enumerate(as_completed([pool.submit(checkpoint_job,j) for j in jobs]),1):
            run=future.result()
            results.append(run)
            print(f"R8-1 capture {index}/{len(jobs)} · {run['task']} · {len(run['snapshots'])} checkpoints",flush=True)
    results.sort(key=lambda run:run["task"])
    write_csv(out/"continuous_snapshot_inventory.csv",[r for t in results for r in t["snapshots"]])
    write_json(out/"capture_manifest.json",dict(status="complete",tasks=len(results),
               snapshots=sum(len(r["snapshots"]) for r in results),sources=frozen_sources,
               arrivals={r["task"]:r["arrivals_sha256"] for r in results}))
