"""Join historical B11/B10 through-time losses to their observed merge context."""

from collections import defaultdict
from statistics import mean

from merge_exp.cli import open_shard, read_json, write_json
from merge_exp.metrics import write_csv
from round7_audit import HIST, RUNS, check_hash


def run():
    manifest=read_json(HIST/"manifest.json")
    cases, summaries=[] ,[]
    for seed in range(87101,87111):
        outputs=[]
        for arm in ("b11","b10"):
            entry=manifest["tasks"][f"e3-low_high-{seed}-{arm}"]
            check_hash(HIST/entry["path"],entry["sha256"])
            outputs.append(open_shard(HIST,entry))
        test,ref=outputs
        assert test["arrivals"]==ref["arrivals"]
        main=sorted((r for r in test["vehicles"] if r["source"]=="M"),key=lambda r:r["scheduled"])
        order={v["vehicle_id"]:i for i,v in enumerate(main)}
        base={r["vehicle_id"]:r for r in ref["vehicles"] if r["source"]=="M"}
        ramps={r["vehicle_id"]:r for r in test["vehicles"] if r["source"]=="R"}
        context=defaultdict(list)
        for e in test["decisions"]:
            if e["reason"]!="round4_shift" or not e["executed"] or e["rear_id"] not in order:
                continue
            t=e["tick"]*.1
            shift=ramps[e["ego_id"]]["merge_start"]
            if shift is None or abs(t-shift)>1e-8 or shift>=720:
                continue
            for offset, v in enumerate(main[order[e["rear_id"]]:order[e["rear_id"]]+3]):
                if v["admitted"] is not None and v["admitted"]<=t and (v["crossing"] is None or v["crossing"]>=t):
                    context[v["vehicle_id"]].append((offset,t,e["ego_id"],e["rear_id"]))
        selected=[]
        for m in main:
            if not 120<=m["scheduled"]<720:
                continue
            ident=m["vehicle_id"]
            ctrl=base[ident]
            span=lambda r:(r["crossing"] if r["crossing"] is not None else 1020)-(r["admitted"] if r["admitted"] is not None else 1020)
            exposures=sorted(context[ident])
            chosen=exposures[0] if exposures else None
            row=dict(seed=seed,id=ident, scheduled=m["scheduled"], b10_cross_s=ctrl["crossing"],b11_cross_s=m["crossing"],
                     restricted_delta_s=span(m)-span(ctrl),complete=m["crossing"] is not None and ctrl["crossing"] is not None,
                     role="BCD"[chosen[0]] if chosen else "unlinked",matched_candidate_time_s=chosen[1] if chosen else None,
                     ramp_id=chosen[2] if chosen else None,selected_rear_id=chosen[3] if chosen else None,related_merges=len(exposures))
            cases.append(row)
            selected.append(row)
        summaries.append(dict(seed=seed,cohort=len(selected),mean_s=mean(r["restricted_delta_s"] for r in selected),
                              positive=sum(r["restricted_delta_s"]>1e-8 for r in selected),
                              directly_linked=sum(r["role"]!="unlinked" for r in selected)))
    out=RUNS/"round7-mainline"
    baseline=read_json(RUNS/"round7-diagnosis/gate_baseline.json")["low_high_restricted_delay_delta_s"]
    assert abs(mean(r["mean_s"] for r in summaries)-baseline)<1e-10
    write_csv(out/"historical_low_delay_by_vehicle.csv",cases)
    write_csv(out/"historical_low_delay_by_seed.csv",summaries)
    write_json(out/"historical_mainline_context.json",dict(seeds=10, unique_paired_trips=len(cases),
               paired_difference_s=baseline, identified_rear_chain=sum(r["role"]!="unlinked" for r in cases),
               attribution="Observed rear ID and admission-ordered followers. Associations do not partition causal effects."))


if __name__=="__main__":
    run()
