"""Read-only Round 7 verification and Round 8 window experiment entry point."""

import argparse
import ast
from collections import Counter, defaultdict
import importlib.metadata
from math import isclose
import os
from pathlib import Path
import re
import sys

import yaml

from merge_exp.cli import fingerprint, open_shard, read_json, source_files, write_json
from merge_exp.metrics import compare_seed, write_csv
from merge_exp.round5_stop import SAFETY, frozen_labels
from round5_review import csvrows
from round7_audit import check_hash, digest, seeds_in
from round7_develop import load_gzip

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
OUT = RUNS / "round8-window-audit"
RANGES = {"development": range(91001,91011), "recovery": range(91101,91111),
          "equal_service_development": range(91201,91211), "equal_service_holdout": range(91301,91311),
          "equal_service_continuous": range(91351,91361), "interaction": range(91461,91491),
          "interaction_extension": range(91501,91531), "confirmation": range(92001,92031),
          "long_window": range(92051,92061)}


def used_seed_check():
    used, files = set(), []
    patterns = ("*/manifest.json","*/registration.json","*/frozen_config.yaml","*/seed_registration.json","*/seed_reservations.json")
    for p in sorted({p for pattern in patterns for p in RUNS.glob(pattern) if not p.parent.name.startswith("round8-")}):
        payload = yaml.safe_load(p.read_text(encoding="utf8")) if p.suffix==".yaml" else read_json(p)
        used.update(seeds_in(payload))
        tables = (payload.get("reservations"), payload.get("seeds"), payload if "reservation" in p.name else None)
        for t in tables:
            if isinstance(t,dict):
                for v in t.values():
                    if isinstance(v,list):
                        used.update(n for n in v if isinstance(n,int))
        if isinstance(payload.get("tasks"),(dict,list)):
            for task in payload["tasks"]:
                if isinstance(task,str):
                    used.update(map(int,re.findall(r"(?<=-)\d{5}(?=-)",task)))
        files.append(p.relative_to(ROOT).as_posix())
    clashes = used & {seed for values in RANGES.values() for seed in values}
    assert not clashes, f"Seed collision: {clashes}"
    return dict(reserved={key:list(values) for key,values in RANGES.items()}, checked=files,
                changed_interaction_reservation="91421–91423 overlapped archived seeds; replaced both proposed interaction groups",
                historical_r6=list(range(87101,87111)), historical_r7=list(range(89101,89111)),
                primary_observation="current full-road occupancy in the simulator", local_ablation="strict local vehicle pairs",
                split_key="scene, seed and ego ID; one source episode per side")


def baseline(out):
    out.mkdir(parents=True,exist_ok=True)
    r7, review, demand = (RUNS/n for n in ("round7-recovery","round7-review","round7-demand"))
    manifest = read_json(r7/"manifest.json")
    reg = read_json(RUNS/"round7-registration/manifest.json")
    assert set(reg["tasks"]) == set(manifest["tasks"]) and len(manifest["tasks"])==80
    assert manifest["source_files"]==reg["code"]
    check_hash(r7/"frozen_config.yaml",manifest["config_sha256"])
    for name,sha in reg["code"].items():
        check_hash(RUNS/"round7-registration/source"/name,sha)
    for key in ("model","cvae"):
        item=manifest["stages"]["calibrate"][key]
        check_hash(r7/item["path"],item["sha256"])
    published={r["task"]:r for r in csvrows(review/"seed_metrics.csv")}
    contrasts={(r["scenario"],int(r["seed"]),r["contrast"]):r for r in csvrows(review/"mainline_pairs.csv")}
    cases, ledger, pairs, bundles = [], [], [], defaultdict(dict)
    search=[0,0]
    for task, meta in sorted(manifest["tasks"].items()):
        check_hash(r7/meta["path"],meta["sha256"])
        raw=open_shard(r7,meta)
        m=raw["metrics"]
        scene,seed,arm=(m[k] for k in ("scenario","seed","strategy"))
        assert digest(raw["arrivals"])==reg["arrivals"][f"{scene}-{seed}"]==meta["arrival_sha256"]
        ramp=[r for r in raw["vehicles"] if r["source"]=="R"]
        got=Counter(r["source"] for r in raw["crossings"] if 120<=r["time"]<720)
        window_chain=sum(all(r[k] is not None and 120<=r[k]<720 for k in ("scheduled","admitted","merged","crossing")) for r in ramp)
        assert got["R"]==m["ramp_count"]==int(published[task]["ramp_count"])
        assert got["M"]==m["main_count"]==int(published[task]["main_count"])
        assert window_chain==int(published[task]["window_chain"])
        if arm=="c10" and scene=="near_high":
            for row in raw["decisions"]:
                if row["reason"]=="round4_search" and 1200<=row["tick"]<7200 and not row["graph_candidates"]:
                    search[0]+=1
                    search[1]+=int(row["graph_counts"]["early_expired"])
        cases.append(dict(task=task,scene=scene,seed=seed,arm=arm,chain=window_chain,ramp=got["R"],main=got["M"],
                          **{k:m[k] for k in SAFETY}))
        ledger.append(dict(task=task,path=meta["path"],sha256=meta["sha256"],arrivals=meta["arrival_sha256"]))
        bundles[scene,seed][arm]=raw
    assert search==[6273,6126]
    for (scene,seed), bundle in sorted(bundles.items()):
        assert all(a["arrivals"]==bundle["c00"]["arrivals"] for a in bundle.values())
        measured=compare_seed(bundle["c11"],bundle["c10"],reg["configuration"])
        prior=contrasts[scene,seed,"C11-C10"]
        assert isclose(measured["delta_restricted_main_delay"],float(prior["delta_restricted_main_delay"]),abs_tol=1e-10)
        assert isclose(measured["pair_censor_fraction"],float(prior["pair_censor_fraction"]),abs_tol=1e-12)
        pairs.append(measured)
    dem_ledger=csvrows(demand/"run_ledger.csv")
    assert len(dem_ledger)==104
    for r in dem_ledger:
        check_hash(demand/r["path"],r["sha256"])
    prefix=defaultdict(set)
    for r in csvrows(demand/"arrival_prefix_audit.csv"):
        prefix[r["scene"],r["seed"],r["arm"]].add((r["prefix_sha256"],r["checkpoint_sha256"],r["simulated_prefix_sha256"]))
    assert len(prefix)==26 and all(len(group)==1 for group in prefix.values())
    outcome=Counter()
    r7_attempts=[]
    for r in dem_ledger:
        scene,seed,arm=r["group"].split("-")
        if scene!="near_high" or arm!="b11":
            continue
        raw=load_gzip(demand/r["path"])
        outcome[r["scenario"]]+=int(any(v["source"]=="R" and v["merge_start"] is not None and 720<=v["merge_start"]<1020 for v in raw["vehicles"]))
        if r["scenario"] not in ("s10","s11"):
            continue
        first=next(d for d in raw["decisions"] if d["tick"]>=7200 and d["reason"]=="round6_fallback_attempt" and d["fallback_status"]=="execution_pending")
        stop=next(d for d in raw["decisions"] if d["tick"]==first["tick"] and d["ego_id"]==first["ego_id"] and d["reason"]=="round4_shift_rejected")
        assert stop["reject_reason"]=="trajectory_mpc"
        r7_attempts.append(dict(seed=int(seed),branch=r["scenario"],time_s=first["tick"]*.1,head=first["ego_id"],
                                front=first["front_id"],rear=first["rear_id"],stage=stop["reject_reason"]))
    assert dict(outcome)==dict(s00=10,s01=10,s10=0,s11=0) and len(r7_attempts)==20
    qp=csvrows(demand/"first_rejection_qp.csv")
    assert [round(float(r["min_width_m"]),2) for r in qp]==[-73.89,-87.52]
    hold=[r for r in csvrows(RUNS/"round7-mainline/mainline_coverage.csv") if r["split"]=="holdout"]
    assert any(r["mode"]=="disturbance_calibrated" and r["comparable"]=="9" and r["accepted"]=="0" for r in hold)
    labels=frozen_labels(ROOT)
    assert len(labels)==30 and sum(s=="initially_feasible" for s in labels.values())==22
    for stem,rows in (("historical_recovery_cases",cases),("historical_recovery_shards",ledger),
                      ("historical_mainline_pairs",pairs),("historical_first_approvals",r7_attempts),
                      ("historical_qp_conflicts",qp),("historical_proxy_coverage",hold),
                      ("safety_roster",[dict(seed=k,stratum=v) for k,v in labels.items()])):
        write_csv(out/f"{stem}.csv",rows)
    write_json(out/"seed_registration.json",used_seed_check())
    paths=[r7/"manifest.json",r7/"frozen_config.yaml",demand/"run_ledger.csv",demand/"arrival_prefix_audit.csv",
           review/"gate_recovery.json",RUNS/"round7-development/gate_guard_regression.json",
           RUNS/"round6-diagnosis/exemplar_snapshots.json",ROOT/"run.ps1"]
    write_json(out/"gate_baseline.json",dict(status="pass",passed=True,r7_demand_shards=104,r7_recovery_shards=80,
               exact_checkpoint_groups=len(prefix),first_approvals_rejected=len(r7_attempts),near_high_first_shifts=dict(outcome),
               c10_near_no_candidates=search[0],c10_near_early_budget_cutoffs=search[1],
               frozen_regressions=dict(short_ramp=22,other_strata=8,examples=2,handoff_seeds=[85006,85009]),
               frozen_r7_source=reg["code"],live_source=source_files(),inputs={p.relative_to(ROOT).as_posix():fingerprint(p) for p in paths},
               python=sys.executable,python_version=sys.version,threads={k:os.environ.get(k) for k in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS")},
               packages={k:importlib.metadata.version(k) for k in ("numpy","scipy","osqp","scikit-learn")},
               budget_ms=[45,170,185,200]))
    print(f"R8-0 verified 184 historical shards, 20 first rejections, and {search[1]}/{search[0]} early cutoffs",flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=OUT)
    p.add_argument("--phase",choices=("baseline","capture","windows","all"),default="all")
    p.add_argument("--workers",type=int,default=6)
    opt=p.parse_args()
    if opt.phase in ("baseline","all"):
        baseline(opt.out)
    if opt.phase in ("capture","all"):
        from round8_capture import capture

        capture(opt.out,opt.workers)
    if opt.phase in ("windows","all"):
        from round8_windows import evaluate

        evaluate(opt.out,opt.workers)


if __name__=="__main__":
    main()
