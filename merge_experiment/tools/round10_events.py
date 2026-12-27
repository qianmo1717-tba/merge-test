"""Matched isolated closed loops with evidence-weighted recourse and guarded physical execution."""
from collections import Counter
from dataclasses import asdict, replace
from functools import lru_cache
import pickle
from time import perf_counter

from merge_exp.belief import Beliefs,yield_probability,posterior
from merge_exp.driver import Road,ObservableState,Driver,Vehicle,WIDTH,LENGTH,pulse,safety_distance
from merge_exp.response import Context,nominal,basis,earliest_merge
from merge_exp.sim import initial_event,random_stream
from merge_exp.planner import projected_ego,bounded_jerk,time_axis
from merge_exp.round4_proxy import compare
from merge_exp.safety import check_first_step
from round10_common import *
from round10_control import Head,moving_pairs,ordered,lead_step,certify,rollout

KINDS=("natural_gap","branch_sensitive","switch_gap","gap_loss","restart","short_ramp")
MAP={"C0":(False,False,False,"none"),"C1":(False,False,False,"gmm"),
     "C2":(True,False,False,"gmm"),"C3":(True,True,False,"gmm"),"C4":(True,True,True,"gmm"),
     "C5":(False,True,True,"gmm"),"C6":(True,True,True,"cvae"),"C7":(False,True,True,"cvae"),
     "C8":(True,True,True,"gmm")}


@lru_cache(maxsize=1)
def models():
    import torch
    from merge_exp.cvae import ResidualPredictor
    torch.set_num_threads(1)
    folder=directory("data")
    with (folder/"gmm-101011.pkl").open("rb") as f:
        gmm,_=pickle.load(f)
    return gmm,ResidualPredictor.load(folder/"cvae-101011.pt")


def opportunity(ctx,ref,conds,seed,tick):
    phi=basis(.1)
    times=time_axis(.1,4)
    rng=random_stream(seed,tick,ctx.rear.id,"trajectory")
    opportunities=[]
    masses=[]
    invalid=[]
    for b,cond in enumerate(conds):
        draws,w=cond.samples(64,rng)
        acc=ref.a[b,:40]+draws@phi.T
        velocity=ctx.rear.v+np.cumsum(acc,axis=1)*.1
        s=ctx.rear.s+np.cumsum(velocity*.1-acc*.005,axis=1)
        ev=np.maximum(0,ctx.ego.v+ctx.signal*np.minimum(1,times))
        es=ctx.ego.s+ctx.ego.v*times+ctx.signal*np.minimum(1,times)*(times-.5*np.minimum(1,times))
        front=ctx.leader.s+ctx.leader.v*times+.5*min(ctx.leader.a,0)*np.minimum(1,times)**2
        ok=(es-s-LENGTH>=2+.8*velocity+np.maximum(0,velocity**2-ev**2)/8)
        ok&=(front-es-LENGTH>=2+.8*ev+np.maximum(0,ev**2-ctx.leader.v**2)/8)&(es<=547.6)
        bad=((acc< -3)|(acc>2.5)|(velocity<0)|(velocity>31)).any(1)
        possible=np.logical_or.reduce([ok[:,k:k+16].all(1) for k in (14,19,24)])
        opportunities.append(float(w@(possible&~bad)))
        invalid.append(float(w@bad))
        z=acc[:,:10].sum(1)*.1+rng.normal(0,models()[0].sigma,64)
        l0,l1=[c.likelihood(z,ref.a[k,:10],phi[:10],.1,models()[0].sigma) for k,c in enumerate(conds)]
        bins=np.digitize(l1-l0,[-np.log(2),np.log(2)])
        masses.append(np.bincount(bins,weights=w,minlength=3))
    return opportunities,np.array(masses),invalid


def continuation_menu(view,ctx,ref,signals):
    """MPC recourse under K and Y after the identical one-second prefix."""
    a=view.ego.a
    js=[]
    for _ in range(5):
        command=bounded_jerk(a,ctx.signal,.2)
        js.append(command)
        a+=command*.2
    s,v,acc=rollout(view.ego,js)
    e=replace(view.ego,s=s[-1],v=v[-1],a=acc[-1])
    outcomes=[]
    for action in (0,1):
        cars=[]
        for car in view.main:
            if car.id==ctx.rear.id:
                new=replace(car,s=ref.s[action,9],v=ref.v[action,9],a=ref.a[action,9])
            else:
                new=replace(car,s=car.s+car.v+.5*car.a,v=max(0,car.v+car.a))
            cars.append(new)
        predicted=replace(view,ego=e,main=tuple(cars),tick=view.tick+10)
        values={"hold":0.}
        for pair in moving_pairs(predicted).values():
            if not ordered(predicted,pair):
                continue
            for target in signals:
                js2,why=certify(predicted,pair,target)
                if js2:
                    path=rollout(e,js2)
                    projected=4+(view.road.section-path[0,-1])/max(2,path[1,-1])
                    label="current" if pair.rear.id==ctx.rear.id else "switch"
                    values[label]=max(values.get(label,0),float(projected<=30)+.25-.03*abs(target))
        outcomes.append(values)
    return outcomes


class Choice:
    def __init__(self,arm,seed):
        self.arm=arm
        self.seed=seed
        self.online,self.pre,self.branch,self.predictor=MAP[arm]
        self.belief=Beliefs(1.)
        self.log=[]
        self.observation=None
        self.target=0.
        self.key=None
        self.response=None
        self.advice=None
        self.calls=Counter()

    def update(self,view):
        if self.observation is None:
            return
        tick,ctx,ref,p,conds=self.observation
        if view.tick<tick+10:
            return
        self.observation=None
        b=next((c for c in view.main if c.id==ctx.rear.id),None)
        if not b:
            self.calls["missing"]+=1
            return
        z=b.v-ctx.rear.v
        logs=np.array([c.likelihood(z,ref.a[k,:10],basis(.1)[:10],.1,models()[0].sigma) for k,c in enumerate(conds)])
        if self.online:
            self.belief.update(b.id,tick,view.tick,p,logs)
            self.calls["updates"]+=1
        if self.branch and self.response:
            selected=int(np.digitize(logs[1]-logs[0],[-np.log(2),np.log(2)]))
            self.advice=(ctx.rear.id,self.response[selected])
            self.calls["observed_branch"]+=1
        self.log.append(dict(tick=view.tick,kind="evidence",rear=b.id,z=z,log_ratio=logs[1]-logs[0],
                             bin=int(np.digitize(logs[1]-logs[0],[-np.log(2),np.log(2)])),
                             posterior=self.belief.get(b.id).tolist()))

    def choose(self,view):
        self.update(view)
        cache={}
        rows=[]
        model,vae=models()
        for key,pair in moving_pairs(view).items():
            if pair.front.s<view.ego.s-135 or pair.rear.s>view.ego.s+90:
                continue
            for signal in (0.,1.5,-1.5):
                j=bounded_jerk(view.ego.a,signal,.2)
                if not check_first_step(view,j,.1,.2,hold_accel=signal,wait=.8,sampled=True).safe:
                    continue
                ctx=Context(view.ego,pair.rear,pair.front,pair.follower,signal,view.road)
                ref=nominal(ctx,.1,cache=cache)
                if not any(ref.feasible):
                    self.calls["outside"]+=1
                    continue
                p=yield_probability(ref.delta,ref.gain,self.belief.angles,model.beta,ref.feasible)
                mass=self.belief.get(pair.rear.id)
                py=float(mass@p)
                natural=earliest_merge(ctx,ref.s[0],ref.v[0],.1)
                yielded=natural-ref.gain
                rows.append(dict(ctx=ctx,key=key,signal=signal,ref=ref,p=p,mass=mass,py=py,natural=natural,
                                 rank=natural-py*ref.gain if self.pre else natural))
        rows.sort(key=lambda r:(r["rank"],abs(r["signal"]),r["key"]))
        kept=[]
        for r in rows:
            if not any(k["key"]==r["key"] for k in kept):
                kept.append(r)
        for r in rows:
            if len(kept)>=4:
                break
            if all(k is not r for k in kept):
                kept.append(r)
        choice=[]
        for i,r in enumerate(rows):
            info=dict(tick=view.tick,kind="candidate",key=r["key"],prefix=r["signal"],p_y=r["py"],
                      frozen=float(self.belief.prior@r["p"]),rank=r["rank"],rear=r["key"][1])
            if all(k is not r for k in kept):
                self.log.append(dict(info,reason="budget"))
                continue
            ctx=r["ctx"]
            rng=random_stream(self.seed,view.tick,ctx.rear.id,"density")
            conds=[model.gmm[b].condition(ctx.features()) if self.predictor=="gmm" else
                   vae.condition(ctx.features(),b,rng,64) for b in (0,1)]
            chances,bins,bad=opportunity(ctx,r["ref"],conds,self.seed,view.tick)
            self.calls[self.predictor]+=2
            py=r["py"]
            opportunity_score=(1-py)*chances[0]+py*chances[1]
            loss=.015*abs(r["signal"])+.04*py*r["ref"].delta
            masses=np.array([1-py,py])@bins
            assert abs(masses.sum()-1)<1e-7
            score=opportunity_score-loss
            alternates=[]
            if self.branch:
                self.calls["branch"]+=1
                menu=continuation_menu(view,ctx,r["ref"],(0.,r["signal"]))
                self.calls["branch_mpc_paths"]+=sum(len(o)-1 for o in menu)
                expected=0.
                for b,prob in enumerate(masses):
                    if prob<1e-12:
                        alternates.append("unobserved")
                        continue
                    updated=posterior(r["mass"],r["p"],np.log(np.maximum(1e-300,bins[:,b])))
                    next_y=float(updated@r["p"])
                    conditional=py*bins[1,b]/prob
                    value=(1-conditional)*chances[0]+conditional*chances[1]
                    options={"delay":.12*next_y-.04,"hold":0.}
                    for label in ("current","switch"):
                        expected_gain=(1-conditional)*menu[0].get(label,0.)+conditional*menu[1].get(label,0.)
                        if expected_gain>0:
                            options[label]=expected_gain+.1*value-.06*(label=="switch")
                    best=max(options,key=options.get)
                    alternates.append(best)
                    expected+=prob*options[best]
                score=expected-loss
                if self.advice:
                    prev,decision=self.advice
                    if (decision=="switch" and ctx.leader.id==prev) or (decision=="current" and ctx.rear.id==prev):
                        score+=.01
                r["response"]=alternates
            if self.arm=="C8":
                s,v,_,_=projected_ego(view.ego,r["signal"],.1,40)
                dc,_,delay=compare(view,(time_axis(.1,4),s,v,1.,3.),{},None,"legacy")
                if dc<0 or delay>1e-8:
                    score=-1e6
                    self.calls["proxy_refusal"]+=1
            self.log.append(dict(info,reason="scored",opportunity=opportunity_score,invalid=bad,branches=alternates,
                                 weights=masses.tolist(),score=score))
            if score>-1e5:
                choice.append((score,-r["rank"],-i,r,conds))
        self.key=None
        self.target=-1.5
        if choice:
            _,_,_,r,conds=max(choice,key=lambda x:x[:3])
            self.key=r["key"]
            self.target=r["signal"]
            self.response=r.get("response")
            self.observation=(view.tick,r["ctx"],r["ref"],r["p"],conds)
            self.log.append(dict(tick=view.tick,kind="chosen",key=self.key,target=self.target,p_y=r["py"]))
        self.calls["replan"]+=1

    def __call__(self,head,view):
        if view.tick%10==0 and view.tick<40:
            self.choose(view)
        if view.tick>=40:
            self.update(view)
            return head.deterministic(view)
        pairs=moving_pairs(view)
        pair=pairs.get(self.key)
        if ordered(view,pair):
            for target in (self.target,0.,1.5):
                cmd=head.attempt(view,pair,target)
                if cmd is not None:
                    self.observation=None
                    return cmd
        command=head.stay(view,self.target)
        if self.observation and abs(command-bounded_jerk(view.ego.a,self.target,.2))>1e-7:
            self.observation=None
            self.calls["rewritten_prefix"]+=1
        return command


def episode(seed,kind,arm):
    road=Road()
    main,ego=initial_event(kind,seed,road)
    init=[asdict(v) for v in [ego,*main]]
    drivers={c.id:Driver(random_stream("event-driver",kind,seed,c.id).uniform(25,29)) for c in main}
    truth={v.id:float(random_stream(kind,seed,v.id,"preference").uniform(0,45)) for v in main}
    action={}
    choice=Choice(arm,seed)
    head=Head()
    trace=[]
    shifts=[]
    merge=cross=None
    hazards=Counter()
    timings=[]
    for tick in range(380):
        view=ObservableState(tick,road,ego,tuple(main))
        if merge is None:
            start=perf_counter()
            j=head.decide(view,start,None if arm=="C0" else choice)
            if tick%2==0:
                timings.append((perf_counter()-start)*1000)
            if head.shift and head.shift.started==tick:
                shifts.append([tick,*head.shift.pair])
            if choice.observation and choice.observation[0]==tick and head.last_reason!="deadline":
                _,ctx,ref,_,_=choice.observation
                key=ctx.rear.id
                rng=random_stream(kind,seed,key,tick,"environment")
                py=yield_probability(ref.delta,ref.gain,truth[key],7,ref.feasible)
                action[key]=(tick,rng.random()<py,rng.uniform(0,.55),rng.uniform(.55,1.05))
        else:
            j=0.
        if tick%2==0:
            trace.append([tick,ego.s,ego.v,ego.d,j,choice.key,head.last_reason,[[c.id,c.s,c.v] for c in main]])
        leader=None
        cars=[]
        new_ego=None
        active=sorted(main+([ego] if abs(ego.d)<=WIDTH else []),key=lambda c:-c.s)
        for c in active:
            if leader and "E" in (c.id,leader.id) and merge is None:
                gap=leader.s-c.s-LENGTH
                hazards["collision"]+=gap<0
                hazards["gap"]+=gap<safety_distance(c.v,leader.v,road)-1e-7
            if c is ego and merge is None:
                leader=c
                continue
            extra=0.
            if c.id in action:
                when,yes,delay,peak=action[c.id]
                extra=pulse((tick-when)*.1,delay,peak) if yes else 0.
            new=lead_step(c,leader,drivers.get(c.id,Driver()),forced=-2.6 if kind=="gap_loss" and tick<10 and c.id=="A" else None,extra=extra)
            if new.a< -3.01:
                hazards["brake_steps"]+=1
            if c is ego:
                new_ego=new
            elif new.s<900:
                cars.append(new)
            leader=c
        main=cars
        if merge is None:
            new_ego=head.step(ego,tick)
            if new_ego.d>=-1e-7:
                merge=(tick+1)*.1
            elif new_ego.s+LENGTH/2>550+1e-7:
                hazards["bounds"]+=1
        if new_ego.s>=800:
            cross=tick*.1+.1*(800-ego.s)/(new_ego.s-ego.s)
            break
        ego=new_ego
    safe=not any(hazards[k] for k in ("collision","gap","bounds")) and not head.counts["no_safe_step"]
    return dict(seed=seed,kind=kind,arm=arm,initial=init,trace=trace,decisions=choice.log,counts=dict(choice.calls+head.counts),
                hazards=dict(hazards),shifts=shifts,merge=merge,cross=cross,safe=safe,ms=np.percentile(timings,[50,95,99]).tolist())


def event(cfg,resume):
    src=directory("data")
    out=run_dir("event",cfg,["control","events"],[src/"completion.json"])
    if reuse(out,resume):
        return
    models()
    registration=dict(arms=MAP,events={str(i):KINDS[(i-102001)//30] for i in range(102001,102181)},
                     scope="isolated, evidence-weighted prefix selection through 4 s, deterministic fallback thereafter")
    write_json(out/"registry.json",registration)
    table=[]
    ledger=[]
    for sid,kind in registration["events"].items():
        n=int(sid)
        path=out/"shards"/f"{n}.json.gz"
        stamp=path.with_suffix(".meta")
        if resume and stamp.exists() and path.exists() and fingerprint(path)==read_json(stamp)["sha256"]:
            group=unpack(path)
        else:
            group=[episode(n,kind,arm) for arm in MAP]
            pack(path,group)
            write_json(stamp,dict(sha256=fingerprint(path),finished=now()))
        assert [r["arm"] for r in group]==list(MAP) and all(r["initial"]==group[0]["initial"] for r in group)
        ledger.append(dict(seed=n,kind=kind,arms=len(group),file=path.relative_to(out).as_posix(),sha256=fingerprint(path)))
        for r in group:
            scores=[d for d in r["decisions"] if d["kind"]=="candidate"]
            table.append(dict(seed=n,kind=kind,arm=r["arm"],safe=r["safe"],completed=r["safe"] and r["merge"] is not None,
                    crossed=r["cross"] is not None,restricted_s=r["merge"] or 38,shift=r["shifts"],proposals=len(scores),
                    scored=sum(d["reason"]=="scored" for d in scores),probability_changed=any(abs(d["p_y"]-d["frozen"])>1e-8 for d in scores),
                    braking=r["hazards"].get("brake_steps",0),p99=r["ms"][2],
                    **{k:r["counts"].get(k,0) for k in ("gmm","cvae","branch","updates","launch_checks","deadline","minimum_risk")}))
        if n%10==0:
            print("C",len(table),"/1620",flush=True)
    write_csv(out/"window_funnel.csv",table)
    write_csv(out/"run_ledger.csv",ledger)
    complete(out,dict(tasks=len(table),events=len(ledger),safe_completed=sum(r["completed"] for r in table)))
