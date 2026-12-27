"""Round 10 experiment scheduler. All comparisons use disjoint frozen seed blocks."""
import argparse
import importlib
import traceback
from round10_common import *

STAGES={"audit":"audit","smoke":"checks","data":"models","a":"scores","b":"scores","safety":"checks",
        "capacity":"runs","event":"events","admission":"runs","micro":"micro","continuous":"runs",
        "confirm":"runs","verify":"review","report":"review"}
SIZES=[13,1,4,6000,6000,36,98,1620,80,60,120,60,1,1]
DEPEND={"audit":[],"smoke":["audit"],"data":["audit"],"a":["data"],"b":["data"],"safety":["audit"],
        "capacity":["audit"],"event":["data"],"admission":["safety","capacity"],"micro":["audit"],
        "continuous":["admission","event"],"confirm":["admission","event"]}


def status(stage):
    if stage in ("report","verify"):
        return "ready"
    for key in DEPEND[stage]:
        try:
            info=read_json(directory(key)/"completion.json")["summary"]
        except FileNotFoundError:
            return f"await_{key}"
        if key=="safety" and not info.get("current_controller_regression"):
            return "blocked_safety"
        if key=="admission" and not info.get("recovered"):
            return "blocked_recovery"
    if stage=="admission":
        try:
            if not read_json(directory("regression")/"completion.json")["summary"]["passed"]:
                return "blocked_multivehicle_regression"
        except FileNotFoundError:
            return "await_multivehicle_regression"
    return "ready"


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage",choices=[*STAGES,"all"],default="all")
    p.add_argument("--config",type=Path,default=ROOT/"configs/round10.yaml")
    p.add_argument("--resume",action="store_true")
    p.add_argument("--dry-run",action="store_true")
    p.add_argument("--workers",type=int,default=2,help="Offline workers. Timed experiments are serial.")
    args=p.parse_args()
    cfg=config(args.config.resolve())
    REVIEW.mkdir(parents=True,exist_ok=True)
    failures=[]
    for (stage,module),n in zip(STAGES.items(),SIZES):
        if args.stage not in ("all",stage):
            continue
        state=status(stage)
        if stage=="admission" and state=="await_multivehicle_regression" and not args.dry_run:
            from round10_regression import regression
            regression(cfg,args.resume)
            state=status(stage)
        print(stage,n,state,flush=True)
        if args.dry_run or state!="ready":
            continue
        try:
            if stage=="report" and failures:
                from round10_review import incomplete_report,summaries
                incomplete_report(summaries(),failures)
                continue
            runner=getattr(importlib.import_module("round10_"+module),stage)
            if stage=="verify":
                print("Offline review workers",args.workers,flush=True)
                runner(cfg,args.resume,workers=max(1,args.workers))
                continue
            runner(cfg,args.resume)
            if stage=="capacity":
                from round10_windows import windows
                windows(cfg,args.resume)
        except Exception:
            failure=traceback.format_exc()
            print(failure,flush=True)
            failures.append(stage)
            with (REVIEW/"failures.log").open("a",encoding="utf8") as f:
                f.write(now()+" "+stage+"\n"+failure)
    if failures:
        raise SystemExit("Failed: "+", ".join(failures))


if __name__=="__main__":
    main()
