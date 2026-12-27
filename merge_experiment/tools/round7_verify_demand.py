"""Independently scan raw stop/continue shards and their pairing keys."""

from collections import Counter

from merge_exp.cli import read_json, write_json
from merge_exp.metrics import write_csv
from round5_review import csvrows
from round7_audit import RUNS, check_hash, digest
from round7_develop import load_gzip


def verify():
    out=RUNS/"round7-demand"
    hist=read_json(RUNS/"round6-registration/manifest.json")["arrival_hashes"]
    ledger=csvrows(out/"run_ledger.csv")
    assert len(ledger)==104
    for r in ledger:
        check_hash(out/r["path"],r["sha256"])
    result={ (r["scene"],int(r["seed"]),r["arm"],r["demand"]):r for r in csvrows(out/"first_service_events.csv") }
    checks=[]
    for scene,seed in (("near_high",87101),("low_high",87110)):
        items=[r for r in ledger if r["group"]==f"{scene}-{seed}-b11"]
        assert len(items)==4
        raw={r["scenario"]:load_gzip(out/r["path"]) for r in items}
        assert len({r["checkpoint_id"] for r in raw.values()})==1
        master=raw["s11"]["arrivals"]
        for arm, record in raw.items():
            arrival=record["arrivals"]
            expected=[r for r in master if r["time"]<720 or (arm[1 if r["source"]=="M" else 2]=="1")]
            assert expected==arrival
            h=digest([r for r in arrival if r["time"]<720])
            assert h==hist[f"{scene}-{seed}"]
            actual=sorted((v["merge_start"],v["vehicle_id"]) for v in record["vehicles"]
                          if v["source"]=="R" and v["merge_start"] is not None and 720<=v["merge_start"]<1020)
            cross=Counter(v["source"] for v in record["vehicles"] if v["crossing"] is not None and 720<=v["crossing"]<1020)
            hazards=Counter(r["type"] for r in record["hazards"] if r["ramp_related"])
            first=actual[0] if actual else (None,None)
            d=next((d for d in record["decisions"] if actual and d["ego_id"]==first[1] and d["tick"]==round(first[0]*10)
                    and d["reason"]=="round4_shift" and d["executed"]), None)
            row=result[scene,seed,"b11",arm]
            assert first[0]==(float(row["first_shift_s"]) if row["first_shift_s"] else None)
            source="direct" if d and d["candidate"].endswith(":direct_backup") else "graph" if d else ""
            assert first[1]==(row["first_id"] or None) and source==row["first_path"]
            assert int(row["ramp_cross"])==cross["R"] and int(row["main_cross"])==cross["M"]
            assert int(row["safety"])==sum(hazards[k] for k in ("gap_violation","collision","out_of_bounds"))+record["metrics"]["unchecked_first_steps"]
            checks.append(dict(scene=scene,seed=seed,demand=arm,prefix_sha256=h,first_shift_s=first[0],path=source,
                               main_cross=cross["M"],ramp_cross=cross["R"],count_verified=True))
    write_csv(out/"independent_demand_checks.csv",checks)
    details=[]
    for item in ledger:
        case=item["group"].split("-")
        if case[0]!="near_high" or case[2]!="b11" or item["scenario"] not in ("s10","s11"):
            continue
        sample=load_gzip(out/item["path"])
        events=[r for r in sample["decisions"] if r["tick"]>=7200]
        attempt=next((d for d in events if d["reason"]=="round6_fallback_attempt" and
                      d["fallback_status"]=="execution_pending"),None)
        if attempt is None:
            continue
        tick=attempt["tick"]
        decisions=[r for r in events if r["tick"]==tick and r["ego_id"]==attempt["ego_id"] and
                   (r.get("candidate") or "").endswith(":direct_backup")]
        row=decisions[0] if decisions else {}
        monitor=next((r for r in sample["monitor"] if abs(r["t_s"]-tick*.1)<1e-8),{})
        details.append(dict(seed=int(case[1]),demand=item["scenario"],head=attempt["ego_id"],time_s=tick*.1,
                            ego_position_m=attempt["ego_s"],ego_speed_mps=attempt["ego_speed"],
                            front_id=attempt["front_id"],rear_id=attempt["rear_id"],front_s=attempt["front_s"],
                            rear_s=attempt["rear_s"],rear_speed=attempt["rear_speed"],observed_gap_at_x_m=monitor.get("gap_m"),
                            observed_x_m=monitor.get("reference_x_m"),decision=row.get("reason"),rejected_at=row.get("reject_reason"),
                            deadline_rejected=row.get("deadline_rejected",False)))
    write_csv(out/"continuing_first_approval_details.csv",details)
    write_json(out/"gate_demand_verification.json",dict(status="pass",passed=True,shards_hashed=len(ledger),raw_shards_recomputed=len(checks)))


if __name__=="__main__":
    verify()
