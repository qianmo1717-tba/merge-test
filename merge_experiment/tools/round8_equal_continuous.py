"""Conditional H0/H1 whole-episode diagnosis under preassigned service tasks."""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from time import perf_counter

import numpy as np

from merge_exp import round4_control as ctl
from merge_exp.cli import fingerprint, read_json, write_json
from merge_exp.metrics import compare_seed, interval, write_csv
from merge_exp.round4_proxy import compare, disturbance
from merge_exp.sim import arrivals, simulate
from round7_develop import save_gzip
from round8_audit import OUT, RUNS, digest
from round8_windows import model


def episode(job):
    root,cfg,scene,reg,selected=job
    seed=reg["seed"]
    master=arrivals(scene,seed,1020)
    assert digest([asdict(r) for r in master])==reg["schedule"]
    raw={}
    refs=[]
    old=ctl.Runtime.choose
    for mode in ("h0","h1_task_period","h1_unrestricted"):
        def rank(runtime,controller,view,found,pairs,deadline):
            if mode=="h0" or mode=="h1_task_period" and not 120<=view.tick*.1<480:
                return old(runtime,controller,view,found,pairs,deadline)
            if not found:
                return None
            eligible=[]
            base=ctl.baseline_path(view,controller.dt)
            for w in found[:controller.settings["graph_scored"]]:
                if deadline is not None and perf_counter()>=deadline:
                    break
                if w.info.required_response!="K":
                    continue
                path=ctl.trajectory(w,controller.dt)
                delta,total,delay=compare(view,path,{},base,controller.settings["round4_proxy"])
                if delta<0 or delay>1e-8:
                    continue
                cost=disturbance(view,path)
                score=(-cost["delay_s"],-cost["speed_loss_m"],total,-w.shift_step)
                eligible.append((score,w,pairs[w.info.front_id,w.info.rear_id],None,None,delay,delta,1,0))
            return max(eligible,key=lambda v:v[0],default=None)

        ctl.Runtime.choose=rank
        try:
            raw[mode]=simulate(cfg,scene,seed,selected,model(),arrival_table=master)
        finally:
            ctl.Runtime.choose=old
        p=root/"continuous_shards"/f"{seed}-{mode}.json.gz"
        save_gzip(p,raw[mode])
        refs.append(dict(seed=seed,arm=mode,shard=p.relative_to(root).as_posix(),sha256=fingerprint(p),arrivals=reg["schedule"]))
    comparisons=[]
    for mode in ("h1_task_period","h1_unrestricted"):
        h0=raw["h0"]
        h1=raw[mode]
        cf=compare_seed(h1,h0,cfg)
        def roster(r):
            return sorted(c["vehicle_id"] for c in r["crossings"] if c["source"]=="R" and 240<=c["time"]<480)
        a,b=roster(h0),roster(h1)
        target=reg["service_ids"]
        comparisons.append(dict(seed=seed,comparison=mode,planned_service_ids=target,h0_actual_ids=a,h1_actual_ids=b,
                                h0_met=a==target,h1_met=b==target,same_service=a==b==target,
                                h0_ramp_window=h0["metrics"]["ramp_count"],h1_ramp_window=h1["metrics"]["ramp_count"],
                                **{k:v for k,v in cf.items() if k!="seed"}))
    return comparisons,refs


def main():
    review=RUNS/"round8-review"
    gate=read_json(review/"gate_recovery.json")
    if not gate["passed"]:
        raise ValueError("independent recovery is a prerequisite for the H0/H1 closed-loop study")
    selected=gate["selected"]
    cfg=read_json(RUNS/"round8-registration/manifest.json")["configuration"]
    scene=next(r for r in cfg["scenarios"] if r["name"]=="near_high")
    root=RUNS/"round8-equal-service"
    seeds=read_json(OUT/"seed_registration.json")["reserved"]["equal_service_continuous"]
    registrations=[]
    for seed in seeds:
        master=arrivals(scene,seed,1020)
        target=next(r for r in master if r.source=="R" and 120<=r.time<240)
        registrations.append(dict(seed=seed,schedule=digest([asdict(r) for r in master]),service_ids=[target.id]))
    write_json(root/"continuous_service_registration.json",dict(status="frozen_before_closed_loop",base=selected,
               assignments=registrations,ranking_control_period_s=[120,480],service_count_period_s=[240,480],
               prescribed="first postwarmup ramp appointment must be the sole crossing in the service evaluation period",
               unrestricted_paired_side=True,retains_extra_crossings=True))
    result,ledger=[],[]
    with ProcessPoolExecutor(max_workers=5) as pool:
        for rows,shards in pool.map(episode,((root,cfg,scene,r,selected) for r in registrations)):
            result.extend(rows); ledger.extend(shards)
    constrained=[r for r in result if r["comparison"]=="h1_task_period"]
    units=[r for r in constrained if r["same_service"]]
    rng=np.random.default_rng(cfg["bootstrap_seed"])
    delays=interval([r["delta_main_delay"] for r in units],rng,cfg["bootstrap_draws"],family=1)
    eligible=len(units)>=5 and delays["n"]==len(units) and delays["upper_one_sided"]<0 and all(r["delta_main_count"]>=0 for r in units)
    micro=read_json(root/"gate_equal_service.json")
    passes=eligible and micro["passed"]
    write_csv(root/"continuous_service_fulfillment.csv",result)
    write_csv(root/"continuous_run_ledger.csv",ledger)
    write_json(review/"gate_equal_service_continuous.json",dict(status="pass" if passes else "evidence_insufficient",passed=passes,tested=True,
               assigned_units=len(constrained),same_service_units=len(units),delay=delays,shards=len(ledger),
               retains_common_safety=True,micro_support=micro["passed"]))


if __name__=="__main__":
    main()
