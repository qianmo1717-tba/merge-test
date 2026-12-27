"""R5-2 proxy development and independent holdout on disjoint traffic seeds."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from merge_exp.cli import fingerprint, freeze, source_files, write_json
from merge_exp.metrics import write_csv
from round3_diagnostics import estimates
from round4_proxy_audit import collect, run_pair


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--workers",type=int,default=2)
    args=parser.parse_args()
    cfg=freeze(args.config)
    cfg=dict(cfg,round5_recovery=False,round4_profile=False,parking_model="sampled_graph",
             enforce_deadline=False)
    args.out.mkdir(parents=True,exist_ok=False)
    jobs=[(cfg,scene,split,start+i,i) for scene in cfg["scenarios"]
          for split,start in (("development",85301),("holdout",85401)) for i in range(10)]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        gathered=list(pool.map(collect,jobs))
        write_csv(args.out/"snapshot_inventory.csv",[r for r,_ in gathered])
        shots=[s for _,s in gathered if s is not None]
        data=[]
        for split in ("development","holdout"):
            picked=[s for s in shots if s["split"]==split]
            for result in pool.map(run_pair,((cfg,s) for s in picked)):
                data.extend(result)
            if split=="development":
                residuals=[r["micro_delta_delay"]-r["chain_delay"] for r in data
                           if r["micro_pass"] is not None and not r["same_as_baseline"]]
                guard=max(0.,float(np.quantile(residuals,.95,method="higher"))) if residuals else 0.
                write_json(args.out/"frozen_proxy_rule.json",dict(delay_guard_s=guard,
                           calibration_rows=len(residuals),min_dev_rows=20,min_holdout_pass=8,
                           chooser="zero main count loss and one-sided 95% calibration residual upper rule"))
            print(f"[R5 proxy] {split} {len(picked)} snapshots",flush=True)
    summary=estimates(data,guard)
    support={r["mode"]:r for r in summary if r["split"]=="holdout" and r["scenario"]=="all"}
    calibrated=support["calibrated"]
    promoted=(len(residuals)>=20 and calibrated["accepted_comparable"]>=8 and
               calibrated["false_accept"]<support["legacy"]["false_accept"] and
               (calibrated["chain_prediction_p95_ms"] or np.inf)<200)
    write_csv(args.out/"proxy_holdout.csv",data)
    write_csv(args.out/"proxy_summary.csv",summary)
    write_json(args.out/"manifest.json",dict(status="complete",selection="id_calibrated" if promoted else "legacy",
          group="scene and seed",development_seeds=list(range(85301,85311)),
          holdout_seeds=list(range(85401,85411)),source=source_files(),config_sha256=fingerprint(args.config),
          artifacts={p.name:fingerprint(p) for p in args.out.glob("*.csv")}))


if __name__=="__main__":
    main()
