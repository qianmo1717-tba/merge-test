"""Conditionally isolate interaction scoring while keeping the frozen A1 execution."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from statistics import mean

import numpy as np

from merge_exp import round4_control as ctl
from merge_exp.cli import fingerprint, load_model, read_json, write_json
from merge_exp.metrics import save_figure, write_csv
from merge_exp.round4_runs import cvae_predictor
from merge_exp.round5_stop import SAFETY
from merge_exp.sim import Controller, simulate
from round5_review import csvrows
from round7_develop import save_gzip
from round8_audit import OUT, RUNS, check_hash

STYLES={"det":None,"g_branch_o":"m2_g_o","g_branch_fixed":"m2_g_f","g_branch_logit":"m2_g_n",
        "c_branch_o":"m2_c_o","g_single_o":"m1"}
EVENTS=("branch_sensitive","switch_gap","gap_loss")
CONTRASTS={"online_svo_vs_fixed":("g_branch_o","g_branch_fixed"),"online_svo_vs_logit":("g_branch_o","g_branch_logit"),
           "cvae_vs_gmm":("c_branch_o","g_branch_o"),"branch_vs_single":("g_branch_o","g_single_o"),
           "interaction_vs_det":("g_branch_o","det")}


def worker(job):
    cfg,arm,event,seed,out=job
    models=load_model(RUNS/"round8-recovery")
    traces,rows,posterior,branches,ledger=[],[],[],[],[]
    initial,old_choose=Controller.__init__,ctl.Runtime.choose
    scene=dict(name=event,main_rate=0,ramp_rate=0)
    for label,style in STYLES.items():
        ident=f"{event}-{seed}-{label}"
        setting=ctl.Setting.for_arm(style) if style else None
        votes=[]

        def initialize(controller,*args,**kw):
            initial(controller,*args,**kw)
            if setting is not None:
                runtime=controller.round4_runtime
                runtime.config=replace(runtime.config,mode=setting.mode,predictor=setting.predictor,svo=setting.svo)

        def choose(runtime,controller,view,found,pairs,deadline):
            if setting is None:
                return old_choose(runtime,controller,view,found,pairs,deadline)
            # Only actual observed mainline IDs can generate response evidence.
            # The immediate K path on an edge still uses the deterministic score.
            phase=round(1/controller.control)
            eligible=[w for w in found if w.shift_step<phase or all(p is not None and p.source!="boundary"
                      for p in (pairs[w.info.front_id,w.info.rear_id].front,pairs[w.info.front_id,w.info.rear_id].rear))]
            votes.append((view.tick,len(found),len(eligible)))
            chosen=old_choose(runtime,controller,view,eligible,pairs,deadline)
            if chosen is None:
                both=runtime.config
                runtime.config=replace(both,mode="legacy")
                try:
                    return old_choose(runtime,controller,view,found,pairs,deadline)
                finally:
                    runtime.config=both
            return chosen

        run_cfg=dict(cfg)
        if setting and setting.predictor=="cvae":
            run_cfg["runtime_cvae"]=cvae_predictor(RUNS/"round8-recovery/models/cvae.pt")
        Controller.__init__,ctl.Runtime.choose=initialize,choose
        try:
            out_data=simulate(run_cfg,scene,seed,arm,models,event)
        finally:
            Controller.__init__,ctl.Runtime.choose=initial,old_choose
        m=out_data["metrics"]
        base=dict(event=event,seed=seed,style=label)
        plans=[r for r in out_data["decisions"] if r["reason"]=="round4_plan" and r.get("policy") and r["executed"]]
        responses={(r["ego_id"],r["tick"],r["rear_id"]):r.get("response_label") for r in out_data["decisions"] if r["reason"]=="environment_response"}
        results=[r for r in out_data["decisions"] if r["reason"]=="round4_observation"]
        actual={(v["vehicle_id"],round(v["merge_start"]*10)) for v in out_data["vehicles"] if v["source"]=="R" and v["merge_start"] is not None}
        started={(r["ego_id"],r.get("candidate")) for r in out_data["decisions"] if r["reason"]=="round4_shift" and r["executed"] and (r["ego_id"],r["tick"]) in actual}
        sensitive=[r for r in results if r.get("distinct_branches",0)>1]
        for r in results:
            observation_id=r["obs_window_id"]
            matched=next((p for p in plans if p["tick"]==observation_id and p["ego_id"]==r["ego_id"]),{})
            posterior.append(dict(**base,ego=r["ego_id"],rear=r["rear_id"],window_start=observation_id,
                                  observation_tick=r["tick"],actual_response=responses.get((r["ego_id"],observation_id,r["rear_id"])),
                                  updated=r["posterior_updated"],z=r["observed_z"],likelihood_k=r["log_likelihood_k"],
                                  likelihood_y=r["log_likelihood_y"],p_y_after=r["continuation_p_y"],
                                  expected_policy=matched.get("policy"),posterior_mean=r.get("posterior_mean")))
            branches.append(dict(**base,ego=r["ego_id"],rear=r["rear_id"],evidence=r["evidence_bin"],
                                 distinct=r["distinct_branches"],selected=r["continuation"],selected_gap=r["continuation_gap"],
                                 actual_start=(r["ego_id"],r["result_candidate"]) in started,candidate=r["result_candidate"]))
        for tick,total,eligible in votes:
            traces.append(dict(**base,tick=tick,candidates=total,observable_candidates=eligible))
        rows.append(dict(**base,graph_candidates=sum(r.get("graph_candidates",0) for r in out_data["decisions"] if r["reason"]=="round4_search"),
                         policy_plans=len(plans),real_observations=len(results),posterior_updates=m["posterior_updates"],
                         observed_sensitive=len(sensitive),actual_sensitive_starts=sum((r["ego_id"],r["result_candidate"]) in started for r in sensitive),
                         starts=len(actual),merged=m["ramp_merged"],crossed=m["ramp_count"],timeouts=m["timeouts"],
                         **{k:m[k] for k in SAFETY}))
        path=out/"interaction_shards"/(ident+".json.gz")
        save_gzip(path,out_data)
        ledger.append(dict(task=ident,path=path.relative_to(out).as_posix(),sha256=fingerprint(path)))
    return rows,posterior,branches,traces,ledger


def model_leaveout(out,cfg):
    path=RUNS/cfg["cvae_run"]
    donors=read_json(path/"manifest.json")["stages"]["e1"]
    verified={}
    for item in donors.values():
        if isinstance(item,dict) and "path" in item and "sha256" in item:
            check_hash(path/item["path"],item["sha256"])
            verified[item["path"]]=item["sha256"]
    frozen=csvrows(path/"e1_predictions.csv")
    metrics=("obs_nll","ade_m","fde_m","coverage","brier_online","brier_fixed","brier_logit","nll_online")
    rows=[]
    for model in ("gmm","cvae"):
        for stratum in ("all","KY","K"):
            cases=[r for r in frozen if r["generator"]=="independent" and r["model"]==model and
                   (stratum=="all" or r["action_set"]==stratum)]
            scored={k:mean(float(r[k]) for r in cases) for k in metrics}
            assert abs(scored["brier_online"]-mean((float(r["p_y_online"])-int(r["action"]))**2 for r in cases))<1e-10
            rows.append(dict(model=model,action_set=stratum,events=len(cases),drivers=len({r["driver"] for r in cases}),**scored))
    write_csv(out/"model_leaveout.csv",rows)
    write_json(out/"model_leaveout_provenance.json",dict(frozen_e1=path.name,verified_artifacts=verified,
               summary_sha256=fingerprint(path/"e1_summary.csv"),model_sha256=fingerprint(RUNS/"round8-recovery/models/cvae.pt")))


def run(out,workers):
    out.mkdir(parents=True,exist_ok=True)
    gate=read_json(out/"gate_recovery.json")
    if not gate["passed"]:
        raise ValueError("interaction requires a passed independent recovery gate")
    arm=gate["selected"]
    frozen=read_json(RUNS/"round8-registration/manifest.json")
    cfg=frozen["configuration"]
    seeds=read_json(OUT/"seed_registration.json")["reserved"]
    cohorts=[[(seed,EVENTS[i%len(EVENTS)]) for i,seed in enumerate(seeds[group])] for group in ("interaction","interaction_extension")]
    write_json(out/"interaction_registration.json",dict(style_arms=STYLES,contrasts=CONTRASTS,shared_base=arm,cohorts=cohorts,
               source=frozen["source"],joint_gate=fingerprint(out/"gate_recovery.json"),max_extension=1,
               response_sensitive="real K/Y observation plus two distinct legal forecast continuations in the recorded menu"))
    rows,post,branches,trace,ledger=[],[],[],[],[]
    for group in cohorts:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for a,b,c,d,e in pool.map(worker,((cfg,arm,event,seed,out) for seed,event in group)):
                rows.extend(a); post.extend(b); branches.extend(c); trace.extend(d); ledger.extend(e)
        primary=[r for r in rows if r["style"]=="g_branch_o"]
        if sum(r["real_observations"] for r in primary)>=5 and sum(r["actual_sensitive_starts"] for r in primary)>=2:
            break
    grouped=defaultdict(dict)
    for r in rows:
        grouped[r["event"],r["seed"]][r["style"]]=r
    pair_rows=[]
    for (event,seed),group in sorted(grouped.items()):
        for label,(a,b) in CONTRASTS.items():
            for metric in ("real_observations","posterior_updates","observed_sensitive","actual_sensitive_starts","starts","merged","crossed"):
                pair_rows.append(dict(event=event,seed=seed,contrast=label,metric=metric,difference=group[a][metric]-group[b][metric]))
    for stem,data in (("interaction_pairs",pair_rows),("posterior_audit",post),("branch_execution",branches),
                      ("interaction_funnel",rows),("interaction_candidate_counts",trace),("interaction_ledger",ledger)):
        write_csv(out/f"{stem}.csv",data)
    model_leaveout(out,cfg)
    primary=[r for r in rows if r["style"]=="g_branch_o"]
    sensitive=sum(r["actual_sensitive_starts"] for r in primary)
    checks=dict(safety=not any(r[k] for r in rows for k in SAFETY),five_real_observations=sum(r["real_observations"] for r in primary)>=5,
                two_sensitive_executions=sensitive>=2,cvae_observed=sum(r["real_observations"] for r in rows if r["style"]=="c_branch_o")>0)
    passed=all(checks.values())
    write_json(out/"gate_interaction.json",dict(status="pass" if passed else "evidence_insufficient",passed=passed,tested=True,
               event_seed_pairs=len(grouped),frozen_base=arm,checks=checks,actual_sensitive_starts=sensitive))
    plot(out,rows)


def plot(out,rows):
    import matplotlib.pyplot as plt

    metrics=("policy_plans","real_observations","observed_sensitive","actual_sensitive_starts","crossed")
    fig,axis=plt.subplots(figsize=(9,4.5))
    for style in STYLES:
        group=[r for r in rows if r["style"]==style]
        axis.plot(range(len(metrics)),[sum(r[k] for r in group) for k in metrics],marker=".",label=style)
    axis.set(xticks=range(len(metrics)),xticklabels=["Plans","Actual observation","Distinct branches","Sensitive starts","Crossings"],ylabel="Cases")
    axis.legend(ncol=2)
    save_figure(fig,out/"figures","interaction_funnel")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=RUNS/"round8-review")
    p.add_argument("--workers",type=int,default=4)
    a=p.parse_args()
    run(a.out,a.workers)
