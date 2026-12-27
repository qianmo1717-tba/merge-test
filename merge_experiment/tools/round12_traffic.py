"""Continuous paired traffic with FIFO admission, one lateral owner and spatial followers."""
from collections import deque, Counter
from dataclasses import asdict,replace
from time import perf_counter

from merge_exp.sim import arrivals
from merge_exp.driver import Vehicle, Road, ObservableState, RAMP_D, WIDTH, LENGTH, safety_distance, idm
from merge_exp.round3 import follower_entry_speed
from merge_exp.safety import sampled_stop
from round12_common import *
from round10_control import follower_step, alignment, lead_step


def room_to_enter(ramp,arm,booking,road):
    if not ramp:
        return booking.speed
    if arm=="A1" or (arm=="A2" and len(ramp)>=2):
        return None
    tail=ramp[-1]
    v=follower_entry_speed(tail,booking.speed,road)
    if v is None:
        return None
    gap=tail.s-road.ramp_start-LENGTH
    if gap < safety_distance(v,tail.v,road)+1:
        return None
    cert=sampled_stop(road.ramp_start,v,0.,.1,.2,road.ramp_end-LENGTH/2,mode="comfort")
    return v if cert.status=="safe" else None


from array import array
from round12_release import releases,multi
from merge_exp.sim import random_stream,initial_event,Arrival
from merge_exp.driver import Driver,advance,pulse
from merge_exp.response import Context,nominal
from merge_exp.belief import yield_probability
from round12_control import Controller


def project(car,new,ahead,road):
    # Evaluate the follower against the already integrated leader. Use the
    # least restrictive braking command within the existing emergency limit.
    def margin(x,v):
        return ahead.s-x-LENGTH-safety_distance(v,ahead.v,road)
    if margin(new.s,new.v)>=0:
        return new
    lo,hi=-7.,new.a
    for _ in range(15):
        a=(lo+hi)*.5
        s,v=advance(car.s,car.v,a,.1)
        if margin(s,v)>=0:
            lo=a
        else:
            hi=a
    s,v=advance(car.s,car.v,lo,.1)
    return replace(new,s=s,v=v,a=lo if v else 0.)


def respond(cars,ego,tick,road,seed,truth,actions,history):
    # Only visible movement triggers interaction. Driver draws are keyed by
    # identity and onset, independent of controller choice and branch scoring.
    for i,b in enumerate(cars):
        if not -5<=ego.s-b.s<=90 or b.source!="M":
            continue
        old=actions.get(b.id)
        if old and tick-old[0]<30:
            continue
        a=cars[i-1] if i else None
        c=cars[i+1] if i+1<len(cars) else None
        ref=nominal(Context(ego,b,a,c,ego.a,road),.1)
        if not any(ref.feasible):
            continue
        rng=random_stream(seed,b.id,tick,"autonomous")
        py=float(yield_probability(ref.delta,ref.gain,truth[b.id],6.5,ref.feasible))
        draw=float(rng.random())
        response="Y" if draw<py else "K"
        if not all(ref.feasible):
            response="forced_"+response
        actions[b.id]=(tick,response,float(rng.uniform(.15,.65)),float(rng.uniform(.45,1.15)),ego.id)
        history.append([tick,b.id,ego.id,response,py,draw,*actions[b.id][2:4],ego.a])


def simulate(cfg,scene,seed,strategy,end=1020,local=False,stop=None,event=None,initial=None,capture=None,pick=None):
    road=Road(**cfg["road"])
    mode,_,arm=strategy.partition("_")
    if strategy=="LEGACY_COST" or strategy=="LEGACY_COST_AP":
        mode="LEGACY_COST"
        arm="AP"
    if strategy.startswith("FROZEN_CVAE"):
        mode,arm="FROZEN_CVAE","AP"
    arm=arm or "AP"
    intervals=[]
    if event:
        m,e=initial_event(event,seed,road)
        schedule=[Arrival(v.id,v.source,0.,v.v,Driver(random_stream("event-driver",event,seed,v.id).uniform(25,29)),
                      float(random_stream(event,seed,v.id,"preference").uniform(0,45))) for v in [e,*m]]
    else:
        schedule=arrivals(scene,seed,end)
    numbers={a.id:i for i,a in enumerate(schedule)}
    truth={a.id:a.angle for a in schedule}
    actions={}
    history=[]
    physics=array("d")
    minima={}
    start_tick=0
    records={a.id:dict(id=a.id,source=a.source,scheduled=a.time,admitted=None,head=None,first_search=None,
                       start=None,merged=None,crossing=None,exit=None) for a in schedule}
    drivers={a.id:a.driver for a in schedule}
    waiting={"M":deque(),"R":deque()}
    index=0
    cars,ramp=[],[]
    ctrl=Controller(mode,seed,local)
    events,decisions,balances=[],[],[]
    runtime=[]
    traces=[]
    maximum=0
    counts=Counter()
    capacity=scene.get("supply")
    release=-1.
    current=set()
    target_refs={}
    min_gap=1e6

    if event:
        cars,ramp=m,[e]
        index=len(schedule)
        for r in records.values():
            r["admitted"]=0.
    if initial:
        from copy import deepcopy
        start_tick,index,cars,ramp,waiting,target_refs,release,actions,records,ctrl=deepcopy(initial)
        ctrl.pick=pick
    def cross(car,new,t):
        r=records[car.id]
        if car.s<road.section<=new.s:
            assert r["crossing"] is None
            r["crossing"]=t+.1*(road.section-car.s)/(new.s-car.s)

    for tick in range(start_tick,round((stop or end)*10)):
        t=tick*.1
        if capture and capture(tick,index,cars,ramp,waiting,target_refs,release,actions,records,ctrl):
            break
        if tick%600==0:
            balances.append(dict(t=t,external=len(waiting["R"]),internal=len(ramp),
                             merged_uncrossed=sum(v.source=="R" and v.s<road.section for v in cars)))
        while index<len(schedule) and schedule[index].time<=t+1e-9:
            a=schedule[index]
            waiting[a.source].append(a)
            index+=1
        if waiting["M"] and (not cars or cars[-1].s-LENGTH>=max(14,cars[-1].v*.9,safety_distance(cars[-1].v,cars[-1].v,road))):
            a=waiting["M"].popleft()
            v=min(a.speed,cars[-1].v) if cars else a.speed
            cars.append(Vehicle(a.id,"M",0,v))
            records[a.id]["admitted"]=t
        if waiting["R"]:
            v=room_to_enter(ramp,arm,waiting["R"][0],road)
            if v is not None:
                a=waiting["R"].popleft()
                ramp.append(Vehicle(a.id,"R",300,v,0.,RAMP_D))
                records[a.id]["admitted"]=t
                maximum=max(maximum,len(ramp))
        ego=ramp[0] if ramp else None
        if ego:
            begin=perf_counter()
            trip=records[ego.id]
            if trip["head"] is None:
                trip["head"]=t
                trip["head_speed"]=ego.v
                ctrl.reset(ego.id)
            if not tick%2:
                target_refs={}
                if arm in ("AP","SINGLE") and len(ramp)>1:
                    observed=cars
                    if local:
                        from merge_exp.round8 import visible_main
                        observed=list(visible_main(ObservableState(tick,road,ego,tuple(cars))))
                    delay=(ctrl.shift.duration-(tick-ctrl.shift.started)*.1 if ctrl.shift else
                           max(3.,min(9.,(road.ramp_end-ego.s)/max(ego.v,5))))
                    times=releases(ctrl,tick,delay)
                    for i,(lead,r) in enumerate(zip(ramp,ramp[1:])):
                        counts["tunable"]+=1
                        normal=r.v+.2*max(-3.,min(2.5,idm(r.v,lead.v,lead.s-r.s-LENGTH,drivers[r.id])))
                        slots=[x+30*i for x in times]
                        if arm=="SINGLE":
                            target=alignment(r,lead,observed,delay+3*i,normal,road)
                            valid=[]
                        else:
                            target,valid=multi(r,lead,observed,slots,tick,normal,road)
                        if slots or tick%10==0:
                            intervals.append([tick,lead.id,r.id,slots,valid,normal,target])
                        if target is not None:
                            counts["intersection"]+=1
                            if abs(target-normal)>1e-6:
                                target_refs[r.id]=target
                                counts["projected"]+=1
            before=ctrl.counts["search"]
            view=ObservableState(tick,road,ego,tuple(cars),capacity)
            j=ctrl.decide(view,begin)
            if tick%2==0:
                ms=(perf_counter()-begin)*1000
                runtime.append(ms)
                searched=before!=ctrl.counts["search"]
                if searched and trip["first_search"] is None:
                    trip["first_search"]=t
                if ctrl.shift and ctrl.shift.started==tick:
                    trip["start"]=t
                    trip["pair"]=ctrl.shift.pair
                    trip["response"]=None
                decisions.append([tick,ego.id,j,ctrl.last_reason,searched,round(ms,5)])
        if ego and tick%10==0:
            respond(cars,ego,tick,road,seed,truth,actions,history)
        if ego and ctrl.shift and tick==ctrl.shift.started:
            act=actions.get(ctrl.shift.pair[1])
            if act and act[4]==ego.id and tick-act[0]<30:
                trip["response"]=act[1]
                trip["evidence_tick"]=act[0]
        next_cars=[]
        present=set()
        participants=cars
        if ego and abs(ego.d)<=WIDTH:
            participants=sorted(cars+[ego],key=lambda v:-v.s)
        ahead=None
        next_lead=None
        next_ego=ctrl.step(ego,tick) if ego else None
        for c in cars:
            physics.extend((tick,numbers[c.id],c.s,c.v,c.a,c.d))
        for c in ramp:
            physics.extend((tick,numbers[c.id],c.s,c.v,c.a,c.d))
        for place,c in enumerate(participants):
            if ahead:
                gap=ahead.s-c.s-LENGTH
                clearance=gap-safety_distance(c.v,ahead.v,road)
                min_gap=min(min_gap,clearance)
                category=c.source+ahead.source
                minima[category]=min(minima.get(category,1e6),clearance)
                if clearance< -1e-7:
                    counts["deficit_"+category]+=1
                if gap<0:
                    present.add(("collision",c.id,ahead.id))
                if clearance< -1e-7:
                    present.add(("gap",c.id,ahead.id))
            if c is ego:
                next_lead=next_ego
                ahead=c
                continue
            forced=None
            if capacity:
                # The downstream server is FIFO. The earliest permissible
                # departure of rank i depends only on vehicles already present.
                gap_seconds=3600/capacity
                earliest=max(t,release)+place*gap_seconds
                if ahead:
                    earliest=max(earliest,t+(900-participants[0].s)/31+place*gap_seconds)
                dt=earliest-t
                remaining=road.outlet-c.s
                if dt>.1 and remaining<350:
                    forced=2*(remaining-.1-c.v*dt)/(dt*dt)
            response=actions.get(c.id)
            extra=0.
            if response and response[1] in ("Y","forced_Y"):
                extra=pulse((tick-response[0])*.1,response[2],response[3])
            if event=="gap_loss" and tick<10 and c.id=="A":
                forced=-2.6
            new=lead_step(c,ahead,drivers[c.id],forced=forced,extra=extra)
            if capacity and dt>.1 and remaining<350 and new.v>0:
                if remaining<new.s-c.s+new.v**2/8+.05:
                    # Retain a feasible stop when even the earliest slot
                    # requires more time than the free trajectory.
                    if c.v*dt>remaining or new.s>=road.outlet:
                        brake=max(-7.,min(new.a,-c.v*c.v/(2*max(.01,remaining-.01))))
                        x,y=advance(c.s,c.v,brake,.1)
                        new=replace(new,s=x,v=y,a=brake if y else 0.)
            if next_lead:
                protected=project(c,new,next_lead,road)
                counts["following_guard"]+=protected is not new
                new=protected
            if new.a< -3.01:
                counts["main_hard_braking_steps"]+=1
            cross(c,new,t)
            if new.s>=road.outlet:
                when=t+.1*(road.outlet-c.s)/max(1e-9,new.s-c.s)
                records[c.id]["exit"]=when
                if capacity:
                    assert when>=release-1e-6,(c.id,t,when,release)
                    release=when+3600/capacity
            else:
                next_cars.append(new)
            next_lead=new
            ahead=c
        cars=next_cars
        if ego:
            nxt=[next_ego]
            for lead,r in zip(ramp,ramp[1:]):
                new,margin=follower_step(r,lead,nxt[-1],drivers[r.id],road,target_refs.get(r.id))
                if r.id in target_refs:
                    ref,_=follower_step(r,lead,nxt[-1],drivers[r.id],road)
                    counts["speed_changed"]+=abs(new.v-ref.v)>1e-7
                    counts["advance_braking"]+=new.v<ref.v-1e-7
                minima["RR"]=min(minima.get("RR",1e6),margin)
                min_gap=min(min_gap,margin)
                if margin< -1e-7:
                    present.add(("gap",r.id,lead.id))
                if nxt[-1].s-new.s<LENGTH:
                    present.add(("collision",r.id,lead.id))
                if new.a< -3.01:
                    counts["follower_hard_braking_steps"]+=1
                nxt.append(new)
            for v in nxt:
                if v.d< -1e-7 and v.s+LENGTH/2>road.ramp_end+1e-7:
                    present.add(("bounds",v.id,""))
            if nxt[0].d>=-1e-7:
                trip["merged"]=(tick+1)*.1
                cars.append(nxt.pop(0))
                cars.sort(key=lambda v:-v.s)
                ctrl.shift=None
            ramp=nxt
            if tick%10==0 or present or ctrl.shift:
                traces.append([tick,[[v.id,round(v.s,5),round(v.v,5),round(v.a,5),round(v.d,5)] for v in ramp]])
        for reason,i,k in present-current:
            counts[reason]+=1
            events.append(dict(t=t,kind=reason,car=i,neighbor=k))
        current=present
        if event and not cars and not ramp:
            break
    counts.update(ctrl.counts)
    counts["maximum_occupancy"]=maximum
    return dict(scene=scene,seed=seed,arm=strategy,mode=mode,physics=physics,minima=minima,
                releases=intervals,response_history=history,windows=ctrl.trace,branches=ctrl.policy.logs if ctrl.policy else [],
                calls=dict(ctrl.policy.calls) if ctrl.policy else {},stop=stop or end,local=local,records=list(records.values()),
                schedule=[asdict(a) for a in schedule],events=events,counts=dict(counts),balances=balances,
                runtime=np.percentile(runtime,[50,95,99]).tolist() if runtime else [],minimum_clearance=min_gap,
                decisions=decisions,trace=traces)
