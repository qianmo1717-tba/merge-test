"""Offline known-response replay for executed development observation prefixes."""

import argparse
from dataclasses import replace
from pathlib import Path

import numpy as np

from merge_exp.cli import fingerprint, freeze, load_model, source_files, write_json
from merge_exp.metrics import write_csv
from merge_exp.round4_control import Runtime, baseline_path, branch_options, prefix_evidence, variants
from merge_exp.round4_runs import cvae_predictor
from merge_exp.sim import simulate


def trail(settings, model, scene, seed, arm):
    saved = {}
    original = Runtime.choose

    def capture(runtime, controller, view, found, pairs, deadline):
        result = original(runtime, controller, view, found, pairs, deadline)
        if result and result[3] is not None:
            window, evidence, policy = result[1],result[3],result[4]
            before = dict(controller.beliefs.masses)
            saved[view.tick] = (runtime, controller, view, found, pairs, window, before, policy)
        return result

    Runtime.choose = capture
    try:
        out = simulate(settings, scene, seed, arm, model, scene["name"])
    finally:
        Runtime.choose = original
    labels = {r["obs_window_id"]:r["response_label"] for r in out["decisions"]
              if r["reason"] == "environment_response"}
    executed = [r for r in out["decisions"]
                if r["reason"]=="round4_observation" and r["obs_window_id"] in labels]
    for observed in executed:
        index = observed["obs_window_id"]
        if index not in saved:
            continue
        actual = labels[index]
        runtime, controller, view, candidates, pairs, window, prior, actual_policy = saved[index]
        controller.beliefs.masses = prior
        pair = pairs[(window.info.front_id, window.info.rear_id)]
        length = round(1/controller.control)
        forecast = prefix_evidence(controller, view, pair, window.jerk[:length], runtime.config)
        ev, motion, actions, weight, mass, bins, invalid = forecast
        wanted = 0 if actual=="K" else 1
        if not ev.reference.feasible[wanted]:
            continue
        known = replace(ev,p_y=np.full_like(ev.p_y,wanted,dtype=float))
        probability = np.where(actions==wanted,weight,0.0)
        oracle_state=(known,motion,actions,weight,probability,np.ones_like(bins),invalid)
        menu=variants(candidates,pairs,window,length)
        best=branch_options(controller,view,window,oracle_state,menu,pairs,
                            baseline_path(view,controller.dt),(1,),runtime.config)
        row=best[1]["mixed"][0] if best is not None else {}
        normal=[r["key"] for r,_,_ in actual_policy.values()]
        yield dict(scenario=scene["name"],seed=seed,arm=arm,observation_start=index,
                   environment_label=actual,actual_evidence_bin=observed["evidence_bin"],
                   original=observed["continuation"],original_plan_choices="|".join(normal),
                   known_response_plan=row.get("key","wait"),known_response_gap=row.get("gap",()),
                   known_response_delta_main=row.get("count"),known_response_delay=row.get("delay"),
                   actual_merge=out["metrics"]["ramp_merged"],common_prefix=window.jerk[:length],
                   original_p_y=observed.get("continuation_p_y"),
                   known_response_continuation_p_y=row.get("p_y_after"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    settings=freeze(args.config)
    root=args.config.resolve().parents[1]
    model=load_model(root/"runs"/settings["baseline_run"])
    settings["runtime_cvae"]=cvae_predictor(root/"runs"/settings["cvae_run"]/"models/cvae.pt")
    settings["event_duration"]=25
    rows=[]
    cases=("switch_gap","branch_sensitive","restart")
    for seed in (83101,83102,83103,83104):
        for kind in cases:
            for arm in ("m2_g_o","m2_c_o"):
                scene=dict(name=kind,main_rate=0,ramp_rate=0)
                rows.extend(trail(settings,model,scene,seed,arm))
    args.out.mkdir(parents=True,exist_ok=False)
    target=args.out/"known_response_comparison.csv"
    write_csv(target,rows)
    write_json(args.out/"manifest.json",dict(status="complete",design_cases=cases,
            available_executed_observations=len(rows),scope="conditional offline opportunity on the same executed prefix",
            source=source_files(),config_sha256=fingerprint(args.config),result_sha256=fingerprint(target)))
    print(f"[offline known response] {len(rows)} observed windows",flush=True)


if __name__=="__main__":
    main()
