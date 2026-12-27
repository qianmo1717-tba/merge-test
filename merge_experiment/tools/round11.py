"""Execute the local, pre-registered round 11 experiment."""
import argparse
import traceback
from round11_common import *
from round11_runs import smoke,safety,batch,jobs,ENGINE
from round11_audit import audit
from round11_replay import replay
from round11_micro import switch,micro
from round11_joint import joint


def models(cfg,resume):
    from round11_models import data
    from round11_scores import score
    data(cfg,resume)
    score(cfg,resume)
    joint(cfg,resume)


def summary(stage):
    try:
        path=directory(stage)
        return read_json(path/"completion.json")["summary"]
    except FileNotFoundError:
        return {}


def freeze(cfg,resume):
    stages=("data","a","joint","audit","replay","smoke","safety","develop","event","switch","micro")
    receipts=[directory(k)/"completion.json" for k in stages]
    out=run_dir("freeze",cfg,ENGINE,receipts+[ROOT/"tools/round10_control.py"])
    if reuse(out,resume):
        return
    from merge_exp.sim import arrivals
    from dataclasses import asdict
    frozen={}
    for stage in ("recovery","stress","continuous","confirm"):
        plan=list(jobs(cfg,stage))
        inputs={}
        for name,scene,n,arm,end,local,kind in plan:
            key=name.rsplit("-",1)[0]+("-background" if arm=="background" else "")
            if key not in inputs:
                inputs[key]=digest([asdict(v) for v in arrivals(scene,n,end)])
        frozen[stage]=dict(tasks=plan,hashes=inputs)
    write_json(out/"registered.json",frozen)
    complete(out,dict(locked=True,primary=cfg["primary"],models=read_json(directory("data")/"model_manifest.json")))


def develop(cfg,resume):
    batch(cfg,"develop",resume)


def event(cfg,resume):
    switch(cfg,resume)
    batch(cfg,"event",resume)


def recovery(cfg,resume):
    batch(cfg,"recovery",resume)


def stress(cfg,resume):
    batch(cfg,"stress",resume)


def continuous(cfg,resume):
    batch(cfg,"continuous",resume)


def confirm(cfg,resume):
    batch(cfg,"confirm",resume)


def verify(cfg,resume):
    from round11_verify import verify_all
    verify_all(cfg)


def report(cfg,resume):
    from round11_report import render
    render(cfg)


DEPEND=dict(audit=[],models=["audit"],smoke=["data"],replay=["audit"],safety=["data","smoke","audit"],
            develop=["replay","data","a","safety"],event=["data","a","safety"],micro=["safety","data"],
            freeze=["develop","event","switch","micro","joint"],recovery=["freeze"],stress=["freeze"],
            continuous=["recovery"],confirm=["continuous","recovery"],verify=["audit"],report=["audit"])


def reason(stage):
    missing=[s for s in DEPEND[stage] if not summary(s)]
    if stage in ("continuous","confirm") and summary("recovery") and not summary("recovery")["FULL_AP"]["passed"]:
        return "recovery_failed"
    if missing:
        return "await_"+"_".join(missing)
    if stage in ("develop","recovery","continuous","confirm","stress","freeze") and not summary("safety").get("passed"):
        return "safety_failed"
    if stage in ("freeze","recovery","stress") and summary("develop").get("unsafe"):
        return "unsafe_development"
    if stage=="confirm" and summary("continuous").get("unsafe"):
        return "unsafe_continuous"
    return ""


def main():
    protocol=read_json(PLAN.parent/"round11_protocol.json")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path,default=ROOT/"configs/round11.yaml")
    parser.add_argument("--stage",choices=["all",*protocol["schedule"]],default="all")
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--dry-run",action="store_true")
    parser.add_argument("--workers",type=int,default=2)
    args=parser.parse_args()
    cfg=config(args.config.resolve())
    assert all(cfg[k]==v for k,v in protocol.items())
    assert cfg["ranges"]==protocol["seed_ranges_inclusive"]
    schedule=list(protocol["schedule"])
    # The interface smoke now exercises real learned models.
    schedule.remove("models")
    schedule.insert(1,"models")
    failures=[]
    REVIEW.mkdir(parents=True,exist_ok=True)
    for stage in schedule:
        if args.stage not in ("all",stage):
            continue
        runner=globals()[stage]
        blocked=reason(stage)
        print(stage,runner.__name__,DEPEND[stage],blocked or "ready",flush=True)
        if args.dry_run:
            if stage in cfg["design"] and stage!="micro":
                plan=list(jobs(cfg,stage))
                for arm in sorted(set(x[3] for x in plan)):
                    seeds=[x[2] for x in plan if x[3]==arm]
                    print(arm,min(seeds),max(seeds),len(seeds),"serial 200ms")
            else:
                print(cfg["ranges"].get(stage,"archived/derived"),"offline workers",args.workers,
                      "units",dict(audit=140,smoke=11,safety=326,models=13500,micro=60,replay=1341).get(stage,1))
            continue
        if blocked:
            continue
        try:
            if stage=="audit":
                audit(cfg,args.resume,args.workers)
            elif stage=="report" and "verify" in failures:
                continue
            else:
                runner(cfg,args.resume)
        except Exception:
            details=traceback.format_exc()
            print(details,flush=True)
            with (REVIEW/"failures.log").open("a",encoding="utf8") as f:
                f.write(now()+" "+repr(sys.argv)+" "+stage+"\n"+details)
            failures.append(stage)
            if args.stage!="all":
                raise
    if failures:
        raise SystemExit(str(failures))


if __name__=="__main__":
    main()

