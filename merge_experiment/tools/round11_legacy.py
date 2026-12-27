"""Continuous paired traffic with FIFO admission, one lateral owner and spatial followers."""
from collections import deque, Counter
from dataclasses import asdict,replace
from time import perf_counter

from merge_exp.sim import arrivals
from merge_exp.driver import Vehicle, Road, ObservableState, RAMP_D, WIDTH, LENGTH, safety_distance, idm
from merge_exp.round3 import follower_entry_speed
from merge_exp.safety import sampled_stop
from round10_common import *
from round10_control import Head, follower_step, alignment, lead_step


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


def simulate(cfg,scene,seed,arm,end=1020,local=False,stop=None,controller=None,initial=None,save=None):
    schedule=arrivals(scene,seed,end)
    road=Road(**cfg["road"])
    records={a.id:dict(id=a.id,source=a.source,scheduled=a.time,admitted=None,head=None,first_search=None,
                       start=None,merged=None,crossing=None,exit=None) for a in schedule}
    drivers={a.id:a.driver for a in schedule}
    waiting={"M":deque(),"R":deque()}
    index=0
    cars,ramp=[],[]
    ctrl=controller or Head(local)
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

    def cross(car,new,t):
        r=records[car.id]
        if car.s<road.section<=new.s:
            assert r["crossing"] is None
            r["crossing"]=t+.1*(road.section-car.s)/(new.s-car.s)

    first=0
    if initial:
        first,index,cars,ramp,w1,w2,target_refs,release=initial
        cars,ramp=list(cars),list(ramp)
        waiting={"M":deque(w1),"R":deque(w2)}
    for tick in range(first,round((stop or end)*10)):
        if save and not tick%2:
            save((tick,index,tuple(cars),tuple(ramp),tuple(waiting["M"]),tuple(waiting["R"]),target_refs,release))
        t=tick*.1
        if tick%600==0:
            balances.append(dict(t=t,external=len(waiting["R"]),internal=len(ramp),
                             merged_uncrossed=sum(v.source=="R" and v.s<road.section for v in cars)))
        while index<len(schedule) and schedule[index].time<=t+1e-9:
            a=schedule[index]
            waiting[a.source].append(a)
            index+=1
        if waiting["M"] and (not cars or cars[-1].s-LENGTH>=max(14,cars[-1].v*.9)):
            a=waiting["M"].popleft()
            v=min(a.speed,cars[-1].v+3) if cars else a.speed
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
                if arm=="AP" and len(ramp)>1:
                    delay=(ctrl.shift.duration-(tick-ctrl.shift.started)*.1 if ctrl.shift else
                           max(3.,min(9.,(road.ramp_end-ego.s)/max(ego.v,5))))
                    for i,(lead,r) in enumerate(zip(ramp,ramp[1:])):
                        counts["tunable"]+=1
                        normal=r.v+.2*max(-3.,min(2.5,idm(r.v,lead.v,lead.s-r.s-LENGTH,drivers[r.id])))
                        target=alignment(r,lead,cars,delay+3*i,normal,road)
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
                    trip["response"]="K"
                decisions.append([tick,ego.id,j,ctrl.last_reason,searched,round(ms,5)])
        next_cars=[]
        present=set()
        participants=cars
        if ego and abs(ego.d)<=WIDTH:
            participants=sorted(cars+[ego],key=lambda v:-v.s)
        ahead=None
        for c in participants:
            if ahead and ego and ego.id in (c.id,ahead.id):
                gap=ahead.s-c.s-LENGTH
                clearance=gap-safety_distance(c.v,ahead.v,road)
                min_gap=min(min_gap,clearance)
                if gap<0:
                    present.add(("collision",c.id,ahead.id))
                if clearance< -1e-7:
                    present.add(("gap",c.id,ahead.id))
            if c is ego:
                ahead=c
                continue
            forced=None
            if capacity and ahead is None and release>t:
                dt=max(.1,release-t)
                forced=2*(road.outlet-c.s-c.v*dt)/dt**2
            new=lead_step(c,ahead,drivers[c.id],forced=forced)
            if new.a< -3.01:
                counts["main_hard_braking_steps"]+=1
            cross(c,new,t)
            if new.s>=road.outlet and (not capacity or t+.1>=release):
                when=t+.1*(road.outlet-c.s)/max(1e-9,new.s-c.s)
                records[c.id]["exit"]=when
                if capacity:
                    release=when+3600/capacity
            else:
                if new.s>=road.outlet:
                    new=replace(new,s=road.outlet-1e-5,v=0.)
                next_cars.append(new)
            ahead=c
        cars=next_cars
        if ego:
            nxt=[ctrl.step(ego,tick)]
            for lead,r in zip(ramp,ramp[1:]):
                new,margin=follower_step(r,lead,nxt[-1],drivers[r.id],road,target_refs.get(r.id))
                if r.id in target_refs:
                    ref,_=follower_step(r,lead,nxt[-1],drivers[r.id],road)
                    counts["speed_changed"]+=abs(new.v-ref.v)>1e-7
                    counts["advance_braking"]+=new.v<ref.v-1e-7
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
        if initial and ego and trip["merged"] is not None:
            break
    counts.update(ctrl.counts)
    counts["maximum_occupancy"]=maximum
    return dict(scene=scene,seed=seed,arm=arm,stop=stop or end,local=local,records=list(records.values()),
                schedule=[asdict(a) for a in schedule],events=events,counts=dict(counts),balances=balances,
                runtime=np.percentile(runtime,[50,95,99]).tolist() if runtime else [],minimum_clearance=min_gap,
                decisions=decisions,trace=traces)
