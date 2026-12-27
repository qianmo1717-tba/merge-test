"""Independent service/queue integrals, observed relay eligibility and gate decisions."""
from statistics import mean,median
from round10_common import *


def check_service(raw,row):
    trips=raw["records"]
    rr=[t for t in trips if t["source"]=="R"]
    mm=[t for t in trips if t["source"]=="M" and inside(t["scheduled"])]
    def integrate(field,end):
        initial=sum(x["scheduled"]<120 and (x[field] is None or x[field]>=120) for x in rr)
        adds=[x["scheduled"] for x in rr if inside(x["scheduled"])]
        subs=[x[field] for x in rr if inside(x[field])]
        area=initial*600+sum(720-t for t in adds)-sum(720-t for t in subs)
        assert initial+len(adds)-len(subs)==int(row[end])
        return area
    assert abs(integrate("merged","pending720")-float(row["q_area"]))<1e-6
    assert abs(integrate("admitted","external720")-float(row["external_area"]))<1e-6
    new=[x for x in rr if inside(x["scheduled"])]
    assert sum(inside(x["admitted"]) for x in new)==int(row["new_entry"])
    relays=0
    for i,t in enumerate(rr):
        if t["merged"] is not None:
            assert t["start"] is not None and abs(t["merged"]-t["start"]-3)<1e-7
        if i<2 or not inside(t["head"]):
            continue
        x,y=rr[i-2:i]
        if inside(x["merged"]) and inside(y["merged"]) and t["scheduled"]<=y["start"]:
            assert x["merged"]<=y["start"]<y["merged"]<=t["head"] and t["admitted"]<=t["head"]
            relays+=int(x["response"]==y["response"]=="K")
    assert relays==int(row["chains"])
    counts=raw["counts"]
    head_duration=sum(max(0,min(720,v["merged"] or 720)-max(120,v["head"])) for v in rr if v["head"] is not None)
    assert head_duration<=600+1e-6
    duration=[min(300,(x["merged"] or raw["stop"])-x["head"]) for x in rr if inside(x["head"])]
    assert (not duration and row["head300"]=="") or abs(mean(duration)-float(row["head300"]))<1e-7
    assert all(x[0]%2==0 for x in raw["decisions"])
    assert sum(d[3]=="deadline" for d in raw["decisions"])==int(row["deadline"])
    a=dict(task=row["task"],stage=row["stage"],arm=raw["arm"],seed=raw["seed"],scene=row["scene"],
           window_s=head_duration,occupied_entire=abs(head_duration-600)<1e-7,
           heads=len(duration),head300=mean(duration) if duration else None,chains=relays,
           new_n=len(new),old_cross=sum(t["scheduled"]<120 and inside(t["crossing"]) for t in rr),
           new_admitted=sum(inside(t["admitted"]) for t in new),new_merged=sum(inside(t["merged"]) for t in new),
           new_cross=sum(inside(t["crossing"]) for t in new),ramp=sum(inside(t["crossing"]) for t in rr),
           follow_new_cross=sum(t["crossing"] is not None and t["crossing"]<1020 for t in new),
           main_batch=len(mm),main_restricted_s=mean(min(1020,t["crossing"] or 1020)-t["scheduled"] for t in mm),
           main_unfinished=[t["id"] for t in mm if t["crossing"] is None],
           minimum_m=raw["minimum_clearance"] if raw["minimum_clearance"]<1e5 else None,
           late=sum(x[-1]>200 for x in raw["decisions"]),max_ms=max((x[-1] for x in raw["decisions"]),default=0),
           **{k:counts.get(k,0) for k in ("minimum_risk","no_safe_step","gap","collision","bounds","no_certified_continuation",
               "deadline","braking_fallback","verified_emergency","main_hard_braking_steps","follower_hard_braking_steps",
               "nominal","order","dynamic","empty_band","sweep","real_budget","launch","launch_checks","speed_changed")})
    assert a["new_cross"]==int(row["chain"])
    for start,end in (("admitted","head"),("head","start"),("start","merged"),("scheduled","merged")):
        g=[x for x in rr if inside(x[start])]
        k=start+"_"+end
        a[k+"_n"]=len(g)
        a[k+"_observed"]=sum(x[end] is not None for x in g)
        a[k+"_rmst300"]=mean(min(300,(x[end] or raw["stop"])-x[start]) for x in g) if g else None
    gaps=[y["merged"]-x["merged"] for x,y in zip(rr,rr[1:]) if inside(x["merged"]) and inside(y["merged"])]
    a["intermerge_s"]=mean(gaps) if gaps else None
    a["intermerge_n"]=len(gaps)
    return a


def evaluate(data,service,traffic):
    write_csv(REVIEW/"service_intervals.csv",service)
    if "admission" not in data:
        return {"status":"not_started"}
    tests={}
    formal=[r for r in service if r["stage"]=="admission"]
    assert len(formal)==80
    ok_s=all(not any(r[k] for k in ("collision","gap","bounds","no_safe_step","minimum_risk","no_certified_continuation")) for r in formal)
    for name in ("near_high","low_high"):
        part=[r for r in formal if r["scene"]==name]
        a,b=[sorted([r for r in part if r["arm"]==arm],key=lambda r:r["seed"]) for arm in ("AP","A1")]
        assert [r["seed"] for r in a]==[r["seed"] for r in b]==list(range(103001,103011))
        h=[x["head300"]-y["head300"] for x,y in zip(a,b) if None not in (x["head300"],y["head300"])]
        d=lambda col:sum(x[col]-y[col] for x,y in zip(a,b))
        relay=sum(r["chains"]>0 for r in a)
        seed_count=lambda rows:sum(r["new_cross"]>=1 for r in rows)
        passed=seed_count(a)>=5
        if name=="low_high" and seed_count(b)>=5:
            passed &= min(d("ramp"),d("new_cross"))>=0
        else:
            passed &= min(d("ramp"),d("new_cross"))>0 and len(h)==10 and median(h)<0
        if name=="near_high":
            passed &= relay>=2
        result=dict(ap=seed_count(a),a1=seed_count(b),ramp_delta=d("ramp"),chain_delta=d("new_cross"),
                    relay_seeds=relay,head_pairs=len(h),median=median(h) if h else None,passed=passed)
        assert result==data["admission"]["scenes"][name],result
        tests[name]=result
    verdict=ok_s and all(t["passed"] for t in tests.values())
    assert verdict==data["admission"]["recovered"]
    return dict(recovered=verdict,recorded_safety=ok_s,scenes=tests)
