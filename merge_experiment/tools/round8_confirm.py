"""Register and assess the independent joint comparison with P3 after recovery."""

import argparse
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

import numpy as np
import yaml

from merge_exp.cli import fingerprint, freeze, open_shard, read_json, source_files, task_id, task_matrix, write_json
from merge_exp.metrics import compare_seed, interval, write_csv
from merge_exp.round5_stop import SAFETY
from merge_exp.sim import arrivals
from round8_audit import OUT, ROOT, RUNS, check_hash, digest

DEST=RUNS/"round8-confirm"
REVIEW=RUNS/"round8-review"
REG=RUNS/"round8-confirm-registration"
CONFIG=ROOT/"configs/round8_confirm.yaml"


def register():
    gate=read_json(REVIEW/"gate_recovery.json")
    if not gate.get("passed"):
        raise ValueError("independent recovery must pass before the P3 confirmation")
    selected=gate["selected"]
    seeds=read_json(OUT/"seed_registration.json")["reserved"]["confirmation"]
    base=read_json(RUNS/"round8-registration/manifest.json")
    assert selected in ("w10","w11") and source_files()==base["source"]
    scenario=next(s for s in base["configuration"]["scenarios"] if s["name"]=="near_high")
    data=dict(extends="../runs/round8-recovery/frozen_config.yaml",name="round8-confirm",scenarios=[scenario],
              strategies=["p3",selected],e2_arms=[selected],seeds=seeds,workers=6,
              parking_model="sampled_graph",round5_causal_handoff=True)
    text=yaml.safe_dump(data,sort_keys=False,allow_unicode=True)
    if CONFIG.exists():
        assert CONFIG.read_text(encoding="utf8")==text
    else:
        CONFIG.write_text(text,encoding="utf8")
    cfg=freeze(CONFIG)
    paths=[task_id("e3",t) for t in task_matrix("e3",cfg)]
    assert len(paths)==60
    plan=dict(status="registered_before_confirmation",tasks=paths,source=source_files(),settings=cfg,
              configuration_sha256=fingerprint(CONFIG),gate_sha256=fingerprint(REVIEW/"gate_recovery.json"),
              reservations={str(s):digest([asdict(a) for a in arrivals(scenario,s,1020)]) for s in seeds},selected=selected,
              inference=dict(seed_unit="paired seed",resamples=cfg["bootstrap_draws"],alpha=.05,family=3,
                             directions=dict(delta_total_flow="lower_gt_zero",delta_main_count="lower_ge_zero",
                                             delta_main_delay="upper_le_zero"),incomplete_delay="no substitution for full cohort"),
              shared_guard="sampled stop and off-grid A1 handoff also on P3")
    target=REG/"manifest.json"
    if target.exists():
        assert read_json(target)==plan
    else:
        assert not (DEST/"manifest.json").exists()
        write_json(target,plan)
    print(f"R8-5 registered {len(seeds)} near-high pairs of {selected.upper()} and P3",flush=True)


def verify():
    reg=read_json(REG/"manifest.json")
    manifest=read_json(DEST/"manifest.json")
    assert manifest["source_files"]==reg["source"] and set(manifest["tasks"])==set(reg["tasks"])
    check_hash(DEST/"frozen_config.yaml",manifest["config_sha256"])
    assert manifest["stages"]["e3"]["status"]=="success"
    cfg=reg["settings"]
    styles=defaultdict(dict)
    ledger=[]
    for key,entry in sorted(manifest["tasks"].items()):
        check_hash(DEST/entry["path"],entry["sha256"])
        raw=open_shard(DEST,entry)
        m=raw["metrics"]
        seed=m["seed"]
        assert digest(raw["arrivals"])==reg["reservations"][str(seed)]==entry["arrival_sha256"]
        counted=[r for r in raw["crossings"] if 120<=r["time"]<720]
        assert len({r["vehicle_id"] for r in counted})==len(counted)
        assert sum(r["source"]=="M" for r in counted)==m["main_count"]
        assert sum(r["source"]=="R" for r in counted)==m["ramp_count"]
        styles[seed][m["strategy"]]=raw
        ledger.append(dict(task=key,sha256=entry["sha256"],arrival_sha256=entry["arrival_sha256"],shard=entry["path"],status=entry["status"]))
    pairs,safety,balance=[],[],[]
    for seed,arms in sorted(styles.items()):
        w,p3=(arms[k] for k in (reg["selected"],"p3"))
        assert w["arrivals"]==p3["arrivals"]
        metric=compare_seed(w,p3,cfg)
        pairs.append(metric)
        for r in (w,p3):
            m=r["metrics"]
            safety.append(dict(seed=seed,arm=m["strategy"],**{k:m[k] for k in (*SAFETY,"timeouts","guard_minimum_risk","accel_p95","jerk_p95","head_window_s")}))
        balance.append(dict(seed=seed,main_p3=p3["metrics"]["main_count"],main_selected=w["metrics"]["main_count"],
                            ramp_p3=p3["metrics"]["ramp_count"],ramp_selected=w["metrics"]["ramp_count"],
                            censor=metric["pair_censor_fraction"]))
    rng=np.random.default_rng(cfg["bootstrap_seed"])
    keys=("delta_total_flow","delta_main_count","delta_main_delay","delta_restricted_main_delay","pair_censor_fraction")
    effects={k:interval([r[k] for r in pairs],rng,cfg["bootstrap_draws"],family=3) for k in keys}
    flow,main,delay=(effects[k] for k in keys[:3])
    checks=dict(flow=flow["lower_one_sided"]>0,main_count=main["lower_one_sided"]>=0,
                full_mainline_delay=delay["n"]==30 and delay["upper_one_sided"]<=0,
                safety=not any(row[k] for row in safety if row["arm"]==reg["selected"] for k in SAFETY))
    gate=dict(status="pass" if all(checks.values()) else "failed",passed=all(checks.values()),tested=True,
              selected=reg["selected"],ref="p3",pairs=len(pairs),checks=checks,effects=effects)
    for stem,data in (("joint_pairs",pairs),("joint_arm_safety",safety),("joint_source_counts",balance),("joint_run_ledger",ledger)):
        write_csv(REVIEW/f"{stem}.csv",data)
    write_json(REVIEW/"gate_confirmation.json",gate)
    print(f"R8-5 joint acceptance: {gate['status']}",flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--register",action="store_true")
    if parser.parse_args().register:
        register()
    else:
        verify()
