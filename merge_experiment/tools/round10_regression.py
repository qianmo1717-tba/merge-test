"""Check the actual admission and follower pathways before opening an independent cohort."""
from collections import Counter
from round10_common import *
from round10_control import Head,certify,moving_pairs,ordered,follower_step
from merge_exp.driver import Road,Driver,Vehicle,ObservableState,RAMP_D
from merge_exp.sim import initial_event
from merge_exp.belief import Beliefs
from round10_checks import isolated
from round10_traffic import room_to_enter
from time import perf_counter


def regression(cfg,resume):
    parent=directory("capacity")
    previous=directory("safety")
    out=run_dir("regression",cfg,["control","traffic","regression","checks"],
                [previous/"completion.json",parent/"completion.json"])
    if reuse(out,resume):
        return
    safety=read_json(previous/"gate_safety.json")
    coverage=Counter()
    examples=[]
    failures=[]
    for item in csv_rows(parent/"run_ledger.csv"):
        file=parent/item["file"]
        assert fingerprint(file)==item["sha256"]
        raw=unpack(file)
        counts=raw["counts"]
        group=raw["arm"]
        hazards=raw["events"]
        for v in raw["records"]:
            if v["source"]!="R":
                continue
            if v["head"] is not None:
                coverage[group+"_takeovers"]+=1
            if v["start"] is not None:
                assert v["head"] is not None and v["start"]>=v["head"] and all(not s.startswith("@") for s in v["pair"])
                coverage[group+"_launch"]+=1
        for tick,cars in raw["trace"]:
            if len(cars)>2:
                coverage[group+"_three"]+=1
            for leader,follower in zip(cars,cars[1:]):
                if leader[1]-follower[1]<4.7999 or abs(follower[4]+3.5)>1e-7:
                    failures.append([item["task"],tick,"invalid_following"])
        if hazards or any(counts.get(k,0) for k in ("no_safe_step","minimum_risk","no_certified_continuation","direct")):
            failures.append([item["task"],hazards,counts])
        examples.append(dict(task=item["task"],occupancy=counts["maximum_occupancy"],first_fault=hazards[:1],
             **{k:counts.get(k,0) for k in ("gap","bounds","collision","minimum_risk","no_safe_step","deadline",
               "direct","speed_changed","advance_braking","no_certified_continuation","follower_hard_braking_steps")}))
    road=Road()
    main,e=initial_event("natural_gap",100001,road)
    v=ObservableState(0,road,e,tuple(main))
    head=Head()
    head.decide(v,perf_counter())
    assert head.shift is not None
    # Inject the loss of the actual pair during the lane change. A valid longitudinal
    # first step alone does not count as a certified completion.
    from dataclasses import replace
    lost=replace(v,tick=2,main=())
    head.decide(lost,perf_counter())
    assert head.counts["no_certified_continuation"] and head.shift is not None
    before=head.owner
    head.reset("successor")
    assert head.owner!=before and head.shift is None
    f=Vehicle("Q","R",309.,12.,0.,RAMP_D)
    lead=Vehicle("E","R",335.,12.,0.,RAMP_D)
    nxt=replace(lead,s=336.17,v=11.4,a=-6.)
    actual,margin=follower_step(f,lead,nxt,Driver(),road)
    assert margin>=0 and actual.s>f.s
    passed=bool(safety["current_controller_regression"] and not failures and
                coverage["AF_three"] and coverage["AP_three"] and all(coverage[a+"_launch"] for a in cfg["arms"]))
    write_csv(out/"safety_audit.csv",examples)
    gate=dict(historical_exact_replay="unknown",current_controller_regression=passed,
              tested=len(examples),risk_paths=["real pair only","A1/A2/AF/AP followers"],
              negative_injected="continuation without pair flagged, ownership retained",coverage=coverage,failures=failures)
    write_json(out/"gate_safety.json",gate)
    complete(out,dict(passed=passed,failed=len(failures),tasks=len(examples)))
