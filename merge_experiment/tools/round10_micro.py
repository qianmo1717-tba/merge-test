"""Prospectively nominated same-head menus with paired, uninterrupted queue dynamics."""
from time import perf_counter
from copy import deepcopy
from statistics import mean
from merge_exp.planner import projected_ego,time_axis
from merge_exp.round4_proxy import disturbance,compare
from merge_exp.round4_control import baseline_path
from round10_common import *
from round10_control import Head,moving_pairs,ordered,certify
from round10_traffic import simulate


def menu(view):
    pool=[]
    for pair in moving_pairs(view).values():
        if not ordered(view,pair):
            continue
        for goal in (0.,1.5,-1.5,2.5):
            plan,reason=certify(view,pair,goal)
            if not plan:
                continue
            from round10_control import rollout
            pos,vel,_=rollout(view.ego,plan)
            path=(time_axis(.1,3.2),pos,vel,0.,3.)
            dc,total,delta=compare(view,path,{},baseline_path(view,.1),"legacy")
            change=disturbance(view,path)
            pool.append(dict(pair=pair.key,target=goal,plan=plan,legacy=[-dc,-total,delta,abs(goal)],
                             local=[change["delay_s"],change["speed_loss_m"],change["peak_extra_braking"],abs(goal)]))
    return pool


def unit(cfg,seed,scene,arm):
    # Pick the first eligible control epoch by time alone, before inspecting any menu or outcome.
    t_min=120 if seed%3 else 60
    target={}
    original=Head.deterministic
    decide=Head.decide
    prefix={}

    def remember(ctrl,view,begin,policy=None,budget=.2):
        result=decide(ctrl,view,begin,policy,budget)
        if not target:
            prefix[view.tick]=(deepcopy(ctrl.__dict__),result)
        return result

    def capture(ctrl,view):
        if view.tick>=t_min*10 and not target:
            target.update(tick=view.tick,ego=view.ego.id,menu=menu(view),view=repr(view))
        return original(ctrl,view)

    Head.deterministic=capture
    Head.decide=remember
    try:
        base=simulate(cfg,scene,seed,arm,stop=t_min+10)
    finally:
        Head.deterministic=original
        Head.decide=decide
    row=dict(seed=seed,scene=scene["name"],arm=arm,split="development" if seed<=104020 else "holdout",
             nominations=0,two_safe=False,shared=False,online_equal=False,different=False,
             h0_goal=False,h1_goal=False,delay=None,status="no_state")
    if not target:
        return row,dict(baseline=base)
    t=target["tick"]*.1
    ramp=[r for r in base["records"] if r["source"]=="R"]
    i=next(i for i,r in enumerate(ramp) if r["id"]==target["ego"])
    successor=ramp[i+1] if i+1<len(ramp) and ramp[i+1]["scheduled"]<=t else None
    expected=successor["id"] if successor else None
    pool=target["menu"]
    row.update(t=t,ego=target["ego"],waiting=expected,nominations=len(pool),status="no_candidate")
    if not pool:
        return row,dict(baseline=base,target=target)
    h0,h1=[min(range(len(pool)),key=lambda i:pool[i][rule]) for rule in ("legacy","local")]
    row.update(h0=h0,h1=h1,different=h0!=h1)
    outcomes=[]
    def restore(ctrl,view,begin,policy=None,budget=.2):
        if view.tick<target["tick"]:
            state,j=prefix[view.tick]
            ctrl.__dict__.update(deepcopy(state))
            return j
        return decide(ctrl,view,begin,policy,budget)

    for option in pool:
        def execute(ctrl,view):
            if view.tick==target["tick"]:
                if repr(view)!=target["view"]:
                    raise RuntimeError("Unmatched prefix")
                pair=moving_pairs(view)[tuple(option["pair"])]
                j=ctrl.attempt(view,pair,option["target"])
                return ctrl.stay(view,-3.) if j is None else j
            return original(ctrl,view)
        Head.deterministic=execute
        Head.decide=restore
        try:
            raw=simulate(cfg,scene,seed,arm,stop=t+90)
        finally:
            Head.deterministic=original
            Head.decide=decide
        entries={r["id"]:r for r in raw["records"]}
        head=entries[target["ego"]]
        release=entries[expected]["admitted" if arm=="A1" else "head"] if expected else None
        passed=[v["id"] for v in entries.values() if v["source"]=="R" and v["crossing"] is not None and t<=v["crossing"]<=t+65]
        safe=head["start"]==t and head["merged"] is not None and not raw["events"] and not raw["counts"].get("no_safe_step")
        goal=bool(safe and head["merged"]<=t+18 and head["id"] in passed and
                  (not expected or (release is not None and head["merged"]-1e-8<=release<=t+25)))
        outcomes.append(dict(raw=raw,goal=goal,safe=safe,passed=passed,release=release))
    row.update(h0_goal=outcomes[h0]["goal"],h1_goal=outcomes[h1]["goal"],
               two_safe=sum(o["safe"] for o in outcomes)>=2)
    matched=any(a["goal"] and b["goal"] and a["passed"]==b["passed"]
                for i,a in enumerate(outcomes) for b in outcomes[i+1:])
    x,y=outcomes[h0],outcomes[h1]
    equal=bool(x["goal"] and y["goal"] and x["passed"]==y["passed"])
    row.update(online_equal=equal,shared=matched,status="matched" if equal else "not_fulfilled")
    if equal:
        left,right=[{v["id"]:v for v in o["raw"]["records"] if v["source"]=="M"} for o in (x,y)]
        cohort=[k for k,v in left.items() if t<=v["scheduled"]<t+30 or (v["admitted"] is not None
                and v["admitted"]<t and (v["crossing"] is None or v["crossing"]>=t))]
        if cohort and all(left[k]["crossing"] is not None and right[k]["crossing"] is not None for k in cohort):
            row["delay"]=mean((right[k]["crossing"]-right[k]["admitted"])-(left[k]["crossing"]-left[k]["admitted"]) for k in cohort)
        row["main_ids"]=cohort
    return row,dict(target=target,results=outcomes)


def micro(cfg,resume):
    out=run_dir("micro",cfg,["control","traffic","micro"],[directory("audit")/"registry.json"])
    if reuse(out,resume):
        return
    roster=[dict(seed=n,scene=cfg["scenarios"][n%2],arm="A1" if (n//2)%2 else "AP") for n in range(104001,104061)]
    write_json(out/"service_registration.json",dict(roster=roster,limits=cfg["service_limits"],
                 selection="first free control decision after 120s (60s every third seed), 10s capture interval"))
    rows=[]
    logs=[]
    for i,job in enumerate(roster,1):
        p=out/"shards"/f'{job["seed"]}.json.gz'
        stamp=p.with_suffix(".meta")
        if resume and p.exists() and stamp.exists() and fingerprint(p)==read_json(stamp)["sha256"]:
            row=unpack(p)["summary"]
        else:
            row,evidence=unit(cfg,**job)
            pack(p,dict(summary=row,**evidence))
            write_json(stamp,dict(sha256=fingerprint(p)))
        logs.append(dict(seed=job["seed"],file=p.relative_to(out).as_posix(),sha256=fingerprint(p)))
        rows.append(row)
        if i%10==0:
            print("micro",i,60,flush=True)
    write_csv(out/"run_ledger.csv",logs)
    write_csv(out/"service_pairs.csv",rows)
    held=rows[20:]
    complete(out,dict(tasks=60,holdout=40,two=sum(r["nominations"]>=2 for r in held),
             **{k:sum(r[k] for r in held) for k in ("two_safe","shared","online_equal","different","h0_goal","h1_goal")},
             comparable=sum(r["online_equal"] and r["different"] and r["delay"] is not None for r in held)))
