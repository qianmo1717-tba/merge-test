"""Safety scope of the restricted controller. Historical replay remains separate."""
from collections import Counter
from dataclasses import asdict,replace
from time import perf_counter
from merge_exp.sim import initial_event, random_stream
from merge_exp.driver import ObservableState,Road,Driver,Vehicle,RAMP_D,WIDTH,LENGTH,safety_distance
from merge_exp.game import Gap
from merge_exp.round5_stop import frozen_labels
from merge_exp.belief import Beliefs
from round10_control import Head, moving_pairs, lead_step, follower_step, ordered,certify
from round10_common import *


def isolated(kind,seed,road,main=None,ego=None,timeout=False):
    if main is None:
        main,ego=initial_event(kind,seed,road)
    base=[asdict(v) for v in main+[ego]]
    ctrl=Head()
    rows=[]
    events=Counter()
    initial=None
    drivers={v.id:Driver() for v in main}
    for tick in range(380):
        view=ObservableState(tick,road,ego,tuple(main))
        j=ctrl.decide(view,perf_counter(),budget=-1 if timeout and tick==0 else .2)
        if ctrl.shift and initial is None:
            initial=tick
        current=sorted(main+([ego] if abs(ego.d)<=WIDTH else []),key=lambda v:-v.s)
        updated=[]
        lead=None
        for car in current:
            if lead and ego.id in (lead.id,car.id):
                gap=lead.s-car.s-LENGTH
                events["collision"]+=gap<0
                events["gap"]+=gap<safety_distance(car.v,lead.v,road)-1e-7
            if car.id!=ego.id:
                updated.append(lead_step(car,lead,drivers[car.id],forced=-3 if kind=="gap_loss" and car.id=="A" and tick<10 else None))
            lead=car
        main=[v for v in updated if v.s<road.outlet]
        rows.append(dict(kind=kind,seed=seed,tick=tick,ego_s=ego.s,ego_v=ego.v,ego_a=ego.a,ego_d=ego.d,
                         jerk=j,guard=ctrl.last_reason,pair=ctrl.shift.pair if ctrl.shift else None,
                         main=[asdict(v) for v in current if v.id!=ego.id]))
        ego=ctrl.step(ego,tick)
        events["bounds"]+=ego.d< -1e-7 and ego.s+LENGTH/2>road.ramp_end+1e-7
        if ego.d>=-1e-7:
            break
    return dict(kind=kind,seed=seed,initial=base,launch=initial,merged=ego.d>=-1e-7,
                collision=events["collision"],gap=events["gap"],bounds=events["bounds"],
                unchecked=ctrl.counts["no_safe_step"],minimum_risk=ctrl.counts["minimum_risk"],
                direct_calls=ctrl.counts["direct"],fallback=ctrl.counts["braking_fallback"],
                deadline=ctrl.counts["deadline"],counts=dict(ctrl.counts)),rows


def smoke(cfg,resume):
    out=run_dir("smoke",cfg,["checks","control"])
    if reuse(out,resume):
        return
    road=Road(**cfg["road"])
    sample,rows=isolated("natural_gap",100001,road)
    timeout,_=isolated("deadline",100002,road,timeout=True)
    ctrl=Head()
    for i in range(3):
        ctrl.reset(str(i))
        assert ctrl.owner==str(i) and ctrl.shift is None
    path=out/"restart.json.gz"
    pack(path,rows)
    assert len(unpack(path))==len(rows)
    assert sample["merged"] and timeout["deadline"] and not timeout["unchecked"],(sample,timeout)
    complete(out,dict(natural=sample["merged"],rollback=True,owners=3,atomic_restart=True))


def safety(cfg,resume):
    old=RUNS/"round9-diagnosis"
    path=RUNS/"round8-recovery/shards/e3-low_high-91107-w11.json.gz"
    out=run_dir("safety",cfg,["checks","control"],[path,old/"historical_safety_event.json",old/"safety_partial_state_probe.csv"])
    if reuse(out,resume):
        return
    archive=read_json(old/"historical_safety_event.json")
    assert fingerprint(path)==archive["source"]["sha256"]
    original=unpack(path)
    assert archive["hazard"] in original["hazards"]
    road=Road(**cfg["road"])
    labels=frozen_labels(ROOT)
    records=[]
    timeline=[]
    for seed,label in sorted(labels.items()):
        item,rows=isolated("short_ramp",seed,road)
        records.append(dict(**item,stratum=label))
        timeline.extend(rows)
    for kind in ("natural_gap","rear_y_blocked","switch_gap","gap_loss","restart","deadline"):
        item,rows=isolated(kind,100003,road,timeout=kind=="deadline")
        records.append(dict(**item,stratum="controlled"))
        timeline.extend(rows)
    probes=[]
    for r in csv_rows(old/"safety_partial_state_probe.csv"):
        ego=Vehicle("R0009","R",float(r["ego_s"]),float(r["ego_v"]),-1.8405142026,RAMP_D)
        front=Vehicle("M0061","M",float(r["front_s"]),float(r["front_speed"]),float(r["front_accel"]))
        back=Vehicle("@rear_visibility","boundary",0,31)
        view=ObservableState(2844,road,ego,(front,))
        for mode in ("virtual","reordered","brake","approach"):
            f=replace(front,a=-3.) if mode=="brake" else front
            b=back if mode=="virtual" else Vehicle("B","M",240,30 if mode=="approach" else 22)
            scene=replace(view,main=(f,b))
            plan,reason=certify(scene,Gap(f,b,None),-1.5)
            probes.append(dict(mode=mode,kind="reconstructed",ego=asdict(ego),front=asdict(f),rear=asdict(b),
                               accepted=plan is not None,reason=reason))
    valid=[r for r in records if r["stratum"] in ("initially_feasible","controlled")]
    short=[r for r in valid if r["stratum"]=="initially_feasible"]
    counts={k:sum(r[k] for r in valid) for k in ("collision","gap","bounds","unchecked","direct_calls","minimum_risk")}
    positive=next(r for r in records if r["kind"]=="natural_gap")
    ok=len(short)==22 and not any(counts.values()) and positive["merged"] and not any(r["accepted"] for r in probes)
    write_csv(out/"safety_replay.csv",records)
    write_csv(out/"safety_timeline.csv",timeline)
    write_csv(out/"safety_paths.csv",probes)
    gate=dict(historical_exact_replay="unknown",historical_original=archive["hazard"],
              current_controller_regression=bool(ok),short_feasible=len(short),strata=Counter(labels.values()),
              tested=len(records),reconstructed=len(probes),natural=positive["merged"],scope="restricted real-pair head",
              totals=counts,negative_coverage="virtual boundary or wrong ordering rejected before launch")
    write_json(out/"gate_safety.json",gate)
    complete(out,gate)
