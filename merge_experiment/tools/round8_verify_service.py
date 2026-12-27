"""Independently verify every persisted equal-service micro comparison."""

import ast
from math import isclose
from statistics import mean

from merge_exp.cli import read_json, write_json
from merge_exp.metrics import write_csv
from round5_review import csvrows
from round7_develop import load_gzip
from round8_audit import RUNS, check_hash, digest


def audit():
    folder=RUNS/"round8-equal-service"
    roster=read_json(folder/"service_registration.json")["roster"]
    results={r["unit"]:r for r in csvrows(folder/"service_fulfillment.csv")}
    assert {r["unit"] for r in roster}==set(results)
    checked=[]
    for entry in csvrows(folder/"run_ledger.csv"):
        name=entry["unit"]
        file=folder/entry["file"]
        check_hash(file,entry["sha256"])
        raw=load_gzip(file)
        assert raw["h0"]["arrivals"]==raw["h1"]["arrivals"]
        assert digest(raw["h0"]["arrivals"])==entry["arrival_sha256"]
        recorded=results[name]
        observation=float(recorded["observation_s"])
        stop=observation+90
        arms,delays={},{}
        for label in ("h0","h1"):
            run=raw[label]
            evidence=raw[label+"_result"]
            head=next(r for r in run["vehicles"] if r["vehicle_id"]==evidence["ego_id"])
            successor=next((r for r in run["vehicles"] if r["vehicle_id"]==evidence["next_id"]),None)
            start=head["merge_start"]
            verified_start=any(d["reason"]=="round4_shift" and d["executed"] and d.get("ego_id")==head["vehicle_id"]
                               and d.get("candidate")==evidence["candidate"] and start is not None and d["tick"]==round(start*10)
                               for d in run["decisions"])
            safe=verified_start and head["merged"] is not None and not evidence["safety_events"]
            goal=(safe and head["merged"]<=observation+18 and head["crossing"] is not None
                  and head["crossing"]<=observation+65)
            relay=bool(safe and successor and successor["scheduled"]<=start+1e-8 and successor["admitted"] is not None
                       and successor["admitted"]>start+1e-8 and head["merged"]<=successor["admitted"]+1e-8
                       and successor["admitted"]<=observation+25)
            crossed=sorted(r["vehicle_id"] for r in run["vehicles"] if r["source"]=="R" and r["crossing"] is not None
                           and observation<=r["crossing"]<=observation+65)
            actual=dict(ego_goal=bool(goal),successor_relay=relay,successor_id=successor["vehicle_id"] if successor else None,
                        completed_ids=crossed)
            assert actual==ast.literal_eval(recorded[label+"_service"])
            arms[label]=actual
            delays[label]={r["vehicle_id"]:r for r in run["vehicles"] if r["source"]=="M"}
        cohort={k for k,r in delays["h1"].items() if observation<=r["scheduled"]<observation+30 or (
                r["admitted"] is not None and r["admitted"]<observation and (r["crossing"] is None or r["crossing"]>=observation))}
        duration=lambda r:(stop if r["crossing"] is None else r["crossing"])-(stop if r["admitted"] is None else r["admitted"])
        estimate=mean(duration(delays["h1"][k])-duration(delays["h0"][k]) for k in cohort) if cohort else None
        if estimate is not None:
            assert isclose(estimate,float(recorded["paired_restricted_delay_s"]),abs_tol=1e-10)
        else:
            assert not recorded["paired_restricted_delay_s"]
        same=arms["h0"]["ego_goal"] and arms["h0"]==arms["h1"]
        assert bool(same)==(recorded["comparable"]=="True")
        checked.append(dict(unit=name,phase=recorded["split"],h0_focal=arms["h0"]["ego_goal"],h1_focal=arms["h1"]["ego_goal"],
                            equal_service=same,mainline_cohort=len(cohort),restricted_delay_difference=estimate))
    assert len(checked)==sum(int(r["candidate_count"])>=2 for r in results.values())
    write_csv(folder/"micro_pair_verification.csv",checked)
    write_json(folder/"gate_micro_verification.json",dict(passed=True,status="pass",registered_tasks=len(roster),raw_pairs=len(checked),
               holdout_pairs=sum(r["phase"]=="holdout" for r in checked)))


if __name__=="__main__":
    audit()
