"""Preserve all original single events and isolate the continuation fault."""
from round12_runs import *
from merge_exp.driver import Road,LENGTH,safety_distance
from merge_exp.sim import initial_event
from merge_exp.safety import sampled_stop


def stratum(seed,kind):
    road=Road()
    cars,e=initial_event(kind,seed,road)
    conflict=any(a.s-b.s-LENGTH<safety_distance(b.v,a.v,road)-1e-7 for a,b in zip(cars,cars[1:]))
    emergency=sampled_stop(e.s,e.v,e.a,.1,.2,547.6,mode="emergency")
    comfort=sampled_stop(e.s,e.v,e.a,.1,.2,547.6,mode="comfort")
    return dict(conflict0=conflict,emergency=emergency.status,comfort=comfort.status,room=547.6-e.s,stop_margin=emergency.margin)


def incident(cfg,resume):
    reg=REVIEW/"incident/registration.json"
    archived=read_json(reg)["archived"]
    before=ROOT/archived["event"]["path"]
    after=directory("event")
    out=location("incident",cfg,[Path(__file__),before/"completion.json",after/"completion.json"])
    if reuse(out,resume):
        return
    from round11_verify import trajectory
    models()
    rows=[]
    failed=[]
    paired=[]
    for key,meta in archived.items():
        assert fingerprint(ROOT/meta["path"]/"completion.json")==meta["sha256"]
    for tag,folder in (("archived",before),("new",after)):
        for row in csv_rows(folder/"run_ledger.csv"):
            kind=row["task"].split("-")[0]
            seed=int(row["seed"])
            item=dict(stage=tag,task=row["task"],seed=seed,arm=row["arm"],scene=kind,source=row["sha256"],**stratum(seed,kind))
            path=folder/row["file"]
            assert fingerprint(path)==row["sha256"] and fingerprint(path.with_suffix(".bin"))==row["physical_sha"]
            raw=unpack(path)
            checks=trajectory(raw,path,dict(row,samples=int(row["samples"]),unsafe=int(row["unsafe"])))
            safety=bad(raw)
            lost=raw["counts"].get("no_certified_continuation",0)
            item.update(unsafe=safety,lost=lost,gap_steps=checks["gap_steps"],collision_steps=checks["collision_steps"],
                first=raw["events"][:1],start=raw["records"][0]["start"],pair=raw["records"][0].get("pair"),
                minimum=raw["minimum_clearance"],fail_tick=next((d[0] for d in raw["decisions"] if d[3]=="minimum_risk"),None))
            rows.append(item)
            if tag=="new":
                if (safety or lost) and (kind!="short_ramp" or (not item["conflict0"] and item["emergency"]=="safe")):
                    failed.append(row["task"])
            elif kind=="switch_gap" and (safety or lost):
                revised,lock=one(out,cfg,"regression-"+row["task"],cfg["scenarios"][0],seed,row["arm"],38,event=kind,resume=resume)
                assert digest(raw["schedule"])==lock["schedule"]
                count=bad(revised)
                again=revised["counts"].get("no_certified_continuation",0)
                if count or again:
                    failed.append(row["task"])
                paired.append(dict(**item,corrected=count,lost_again=again,revised_merge=revised["records"][0]["merged"],
                    first_rejection=next((w for w in revised["windows"] if w["reason"].startswith("reanchor")),None),
                    physical=lock["physical_sha"]))
    write_csv(out/"event_safety.csv",rows)
    write_csv(out/"fault_replays.csv",paired)
    complete(out,dict(tasks=len(rows),rerun=len(paired),failed=failed,safe=not failed))

