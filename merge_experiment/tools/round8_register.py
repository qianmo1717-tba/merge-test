"""Decide the development window gate and freeze the independent matrix."""

from dataclasses import asdict
from shutil import copy2

from merge_exp.cli import fingerprint, freeze, open_shard, read_json, source_files, task_id, task_matrix, write_json
from merge_exp.metrics import write_csv
from merge_exp.round5_stop import SAFETY, frozen_labels
from merge_exp.round8 import ARMS
from merge_exp.sim import arrivals
from round5_review import csvrows
from round7_register import historical_examples
from round8_audit import OUT, ROOT, RUNS, check_hash, digest


def short_ramp(out):
    path=RUNS/"round8-safety-final"
    listing=read_json(path/"manifest.json")
    assert listing["source_files"]==source_files() and listing["stages"]["e2"]["status"]=="success"
    assert len(listing["tasks"])==120
    labels=frozen_labels(ROOT)
    rows=[]
    for task,record in sorted(listing["tasks"].items()):
        check_hash(path/record["path"],record["sha256"])
        m=open_shard(path,record)["metrics"]
        rows.append(dict(task=task,arm=m["strategy"],seed=m["seed"],stratum=labels[m["seed"]],
                         ramp_count=m["ramp_count"],timeouts=m["timeouts"],min_risk=m["guard_minimum_risk"],
                         **{k:m[k] for k in SAFETY}))
    write_csv(out/"short_ramp_regression.csv",rows)
    by_arm={}
    for arm in ARMS:
        valid=[r for r in rows if r["arm"]==arm and r["stratum"]=="initially_feasible"]
        by_arm[arm]=dict(initially_feasible=len(valid),safe=len(valid)==22 and not any(r[k] for r in valid for k in SAFETY),
                         **{k:sum(r[k] for r in valid) for k in SAFETY})
    return by_arm


def entry(out=OUT):
    audit=read_json(out/"window_replay_summary.json")
    short=short_ramp(out)
    examples=historical_examples(out)
    paths=(RUNS/"round8-window-pilot/closed_loop_relay.csv",out/"window_execution_replay.csv")
    witnesses=[]
    for path in paths:
        for row in csvrows(path):
            if row["scene"]!="near_high" or row["proved_relay"]!="True":
                continue
            proof=dict(source="closed_loop" if path==paths[0] else "checkpoint_replay",seed=int(row["seed"]),ego=row["ego_id"],
                       start_s=float(row["actual_start_s"]),candidate=row["candidate"],
                       merge_s=row.get("merge_s") or row.get("actual_merge_s"), next_id=row["next_id"],
                       next_appointment_s=row["next_appointment_s"],next_admitted_s=row["next_actual_admission_s"],
                       candidate_source=row.get("source") or row.get("executable_path"))
            witnesses.append(proof)
    write_csv(out/"gate_witnesses.csv",witnesses)
    n=len({(r["seed"],r["ego"]) for r in witnesses})
    later=sum(r["start_s"]>=120 for r in witnesses)
    evidence=n>=2 and later>0 and audit["near_high_heads"]>=10
    safety=all(v["safe"] for v in short.values()) and all(r["passed"] for r in examples)
    gate=dict(status="pass" if evidence and safety else "failed",passed=evidence and safety,
              near_high_queued_relay_unique_heads=n,nonwarmup_relay_witnesses=later,source="paired real-time simulation and safeguarded exact replays",
              search_audit=audit, safety_by_arm=short,known_examples={r["kind"]:r["passed"] for r in examples},
              primary_information="current full-road occupancy in simulator; continuous arrivals; local sensitivity separate")
    write_json(out/"gate_window.json",gate)
    print(f"R8-1 {gate['status']}: {n} distinct near-high heads, {later} non-warmup queued relays",flush=True)
    if not gate["passed"]:
        return 1
    reg=RUNS/"round8-registration"
    dest=reg/"manifest.json"
    code=source_files()
    if dest.exists():
        assert read_json(dest)["source"]==code
        return 0
    assert not (RUNS/"round8-recovery/manifest.json").exists()
    cfg_file=ROOT/"configs/round8_recovery.yaml"
    cfg=freeze(cfg_file)
    assert cfg["seeds"]==read_json(out/"seed_registration.json")["reserved"]["recovery"]
    tasks=[task_id("e3",row) for row in task_matrix("e3",cfg)]
    assert len(tasks)==len(set(tasks))==80
    master={f'{s["name"]}-{n}':[asdict(a) for a in arrivals(s,n,1020)] for s in cfg["scenarios"] for n in cfg["seeds"]}
    files=(cfg_file,OUT/"gate_window.json",OUT/"seed_registration.json",RUNS/"round8-safety-final/manifest.json",
           RUNS/"round8-window-pilot/registration.json",ROOT/"tools/round8_review.py")
    data=dict(status="frozen_pre_independent",configuration=cfg,source=code,tasks=tasks,
              arrivals={k:digest(v) for k,v in master.items()},prefixes={k:digest([a for a in v if a["time"]<720]) for k,v in master.items()},
              inputs={p.relative_to(ROOT).as_posix():fingerprint(p) for p in files},
              budgets_ms=dict(real_pair_share=28,graph=45,scoring=170,backup=185,whole_cycle=200),
              windows=dict(count=[120,720],continued_observation=[720,1020]),
              gates=dict(min_seed_chains_each=5,near_window_queued_relay="appointment exists at lateral start and A1 still occupied",
                         selection="prefer W10 when it passes and does not show worse mainline count/delay than the other passing option"),
              compare=["W01-W00","W10-W00","W11-W10","W11-W00"],paired_seed_bootstrap=True)
    for name,sha in code.items():
        target=reg/"source"/name
        target.parent.mkdir(parents=True,exist_ok=True)
        copy2(ROOT/name,target)
        check_hash(target,sha)
    write_json(dest,data)
    print("R8-2 froze 80 tasks and 20 full arrival tables",flush=True)
    return 0


if __name__=="__main__":
    raise SystemExit(entry())
