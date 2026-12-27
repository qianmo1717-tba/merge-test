"""Restricted real-pair rolling control. The planner accepts only observable vehicles."""
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
from time import perf_counter

import numpy as np
from merge_exp.driver import LENGTH, WIDTH, RAMP_D, Vehicle, advance, clip, idm, safety_distance
from merge_exp.planner import bounded_jerk, integrate, lane_position, time_axis, mpc, margins
from merge_exp.corridor import adverse_path, position_bounds
from merge_exp.round8 import moving_pairs, real_windows
from merge_exp.safety import sampled_stop, check_first_step, emergency_jerk


def ordered(view, pair):
    if not pair or not pair.front or not pair.rear or any(x.source=="boundary" for x in (pair.front,pair.rear)):
        return False
    return (pair.front.s>view.ego.s>pair.rear.s and pair.key in moving_pairs(view))


def rollout(ego,commands):
    s,v,a=ego.s,ego.v,ego.a
    result=[]
    for j in commands:
        for _ in range(2):
            s,v,a=integrate(s,v,a,j,.1)
            result.append((s,v,a))
    return np.asarray(result).T


def certify(view,pair,target,elapsed=0.,duration=3.,cached=None):
    """Solve at control steps and check actual physical samples, including one following cycle."""
    if not ordered(view,pair):
        return None,"order"
    e=view.ego
    t=time_axis(.1,round(duration-elapsed+.2,1))
    front=adverse_path(pair.front,t,True)
    rear=adverse_path(pair.rear,t,False)
    overlap=np.abs(lane_position(t+elapsed,duration))<=WIDTH
    if cached is None:
        a=e.a
        js=[]
        for _ in range(len(t)//2):
            j=bounded_jerk(a,target,.2)
            js.append(j)
            a+=j*.2
        s,v,_=rollout(e,js)
        lower,upper,_,_=position_bounds(view.road,v,overlap,t+elapsed<=duration+1e-8,front,rear)
        if (lower>upper).any():
            return None,"empty_band"
        result=mpc(.2,len(t)*.1).solve(e,s[1::2],v[1::2],lower[1::2],upper[1::2])
        if result is None:
            return None,"dynamic"
        js=[]
        a=e.a
        for j in result:
            bounded=clip(float(j),(-3.-a)/.2,(2.5-a)/.2)
            js.append(bounded)
            a+=bounded*.2
    else:
        js=cached
        if len(js)*2!=len(t):
            return None,"expired"
    s,v,a=rollout(e,js)
    f,b=margins(s,v,front,rear,view.road)
    room=view.road.ramp_end-LENGTH/2
    if (min(f[overlap])<0 or min(b[overlap])<0 or max(s[t+elapsed<=duration+1e-7])>room or
        min(a)<-3.00001 or max(a)>2.50001 or max(v)>31 or max(map(abs,js))>2.50001):
        return None,"sweep"
    if not check_first_step(view,js[0],.1,.2,duration,elapsed,sampled=True).safe:
        return None,"guard"
    return js,"valid"


def lead_step(car,leader,driver,dt=.1,forced=None,extra=0.):
    gap=leader.s-car.s-LENGTH if leader else None
    target=idm(car.v,leader.v if leader else None,gap,driver)-extra
    if forced is not None:
        target=min(target,forced)
    a=clip(clip(target,-3.,2.5),car.a-2.5*dt,car.a+2.5*dt)
    if leader and car.v>leader.v and gap<18:
        risk=(car.v**2-leader.v**2)/(2*max(.2,gap-.45))
        if risk>2.6:
            a=min(a,-min(7,risk))
    s,v=advance(car.s,car.v,a,dt)
    return Vehicle(car.id,car.source,s,v,a if v else 0.,car.d)


def alignment(car,leader,main,release,desired,road):
    """Project the baseline speed into an intersection of reachable intervals."""
    horizon=max(.4,release)
    lo=max(0.,car.v-3*horizon)
    hi=min(31.,car.v+2.5*horizon,leader.v+max(0.,leader.s-car.s-10)/horizon)
    best=None
    for front,rear in zip(main,main[1:]):
        s1=front.s+front.v*horizon-LENGTH-2-.8*car.v
        s0=rear.s+rear.v*horizon+LENGTH+2+.8*rear.v
        low=max(lo,2*(s0-car.s)/horizon-car.v)
        high=min(hi,2*(s1-car.s)/horizon-car.v)
        if low<=high:
            projected=clip(desired,low,high)
            if best is None or abs(projected-desired)<abs(best-desired):
                best=projected
    return best


def follower_step(car,leader,next_leader,driver,road,ref=None):
    gap=leader.s-car.s-LENGTH
    u=clip(idm(car.v,leader.v,gap,driver),-3.,2.5)
    if ref is not None:
        u=clip((ref-car.v)/.8,-3.,2.5)
    a=clip(u,car.a-.25,car.a+.25)
    for attempt in (a,-6.):
        s,v=advance(car.s,car.v,attempt,.1)
        margin=next_leader.s-s-LENGTH-safety_distance(v,next_leader.v,road)
        tail=road.ramp_end-s-LENGTH/2
        if margin>=-1e-8 and tail>=0:
            break
    return Vehicle(car.id,"R",s,v,attempt if v else 0.,RAMP_D),margin


@dataclass
class Shift:
    pair: tuple
    started: int
    duration: float
    target: float
    commands: list


class Head:
    def __init__(self,local=False):
        self.local=local
        self.shift=None
        self.owner=None
        self.command=0.
        self.next_search=0
        self.counts=Counter()
        self.last_reason=""

    def reset(self,ident):
        if ident!=self.owner:
            self.owner=ident
            self.shift=None
            self.next_search=0
            self.command=0.

    def attempt(self,view,pair,target,duration=3.):
        self.counts["launch_checks"]+=1
        js,why=certify(view,pair,target,duration=duration)
        self.counts[why]+=1
        self.last_reason=why
        if js:
            self.shift=Shift(pair.key,view.tick,duration,target,js)
            self.counts["launch"]+=1
            return js[0]
        return None

    def follow(self,view):
        shift=self.shift
        elapsed=(view.tick-shift.started)*.1
        pair=moving_pairs(view).get(shift.pair)
        js,reason=certify(view,pair,shift.target,elapsed,shift.duration)
        if not js:
            self.counts["continuation_"+reason]+=1
            js,reason=certify(view,pair,shift.target,elapsed,shift.duration,shift.commands[1:])
        if js:
            shift.commands=js
            return js[0]
        self.counts["no_certified_continuation"]+=1
        self.last_reason="minimum_risk"
        return self.emergency(view)

    def emergency(self,view):
        j=emergency_jerk(view.ego,.2)
        duration=self.shift.duration if self.shift else None
        elapsed=(view.tick-self.shift.started)*.1 if self.shift else 0.
        if not check_first_step(view,j,.1,.2,duration,elapsed,emergency=True,sampled=True).safe:
            self.counts["no_safe_step"]+=1
            self.counts["minimum_risk"]+=1
        else:
            self.counts["verified_emergency"]+=1
        return j

    def stay(self,view,target):
        e=view.ego
        j=bounded_jerk(e.a,target,.2)
        if e.v==0 and e.a==0 and j<=0 and e.s+LENGTH/2<=view.road.ramp_end:
            return 0.
        if check_first_step(view,j,.1,.2,sampled=True,stop_mode="comfort").safe:
            return j
        self.counts["braking_fallback"]+=1
        brake=bounded_jerk(e.a,-3.,.2)
        if check_first_step(view,brake,.1,.2,sampled=True).safe:
            return brake
        return self.emergency(view)

    def deterministic(self,view):
        from merge_exp.round5_recovery import recovery_wait
        e=view.ego
        if view.tick>=self.next_search:
            self.next_search=view.tick+(30 if e.v<.25 else 12)
            self.counts["search"]+=1
            # Necessary coarse reachability screen before invoking the W10 grid.
            pairs={}
            for key,g in moving_pairs(view,local=self.local).items():
                a,b=g.front,g.rear
                if b.s>view.road.ramp_end or a.s-b.s<28 or a.s+10*(a.v+.5)<e.s:
                    continue
                if e.v<.25 and b.v>12 and b.s>e.s-80:
                    continue
                # Reject remote pairs before allocating the finite W10 grid.
                if not any(a.s+a.v*h>e.s+max(0,e.v*h-1.5*h*h)+16 and
                           b.s+b.v*h<min(548,e.s+e.v*h+1.25*h*h)-16 and
                           a.s-b.s+(a.v-b.v)*h>38 for h in (2.,4.,6.,8.,10.,12.)):
                    continue
                pairs[key]=g
            if pairs and (e.v>.25 or any(a.front.s-a.rear.s>100 for a in pairs.values())):
                for pair in pairs.values():
                    if ordered(view,pair) and pair.front.s-pair.rear.s>65:
                        for target in (0.,1.5,-1.5):
                            if (cmd:=self.attempt(view,pair,target)) is not None:
                                return cmd
                cfg=dict(round8_max_start_steps=50,round8_start_stride_steps=3,round8_rank_cap=4)
                found,counts,_=real_windows(view,.1,.2,cfg,pairs,perf_counter()+.028)
                self.counts["real_search"]+=1
                self.counts["real_budget"]+=counts["real_budget_exhausted"]
                self.counts["nominal"]+=len(found)
                for w in found:
                    pair=pairs[w.info.front_id,w.info.rear_id]
                    if w.shift_step:
                        self.next_search=view.tick+min(10,2*w.shift_step)
                        self.last_reason="approach"
                        return self.stay(view,w.approach_target)
                    j=self.attempt(view,pair,w.info.target_accel)
                    if j is not None:
                        return j
            self.counts["no_launch"]+=1
        return self.stay(view,recovery_wait(view)[0])

    def decide(self,view,started,policy=None,budget=.2):
        self.reset(view.ego.id)
        self.last_reason="wait"
        if view.tick%2:
            return self.command
        prior=self.shift
        if self.shift:
            j=self.follow(view)
        elif policy is None:
            j=self.deterministic(view)
        else:
            j=policy(self,view)
        if perf_counter()-started>budget:
            self.counts["deadline"]+=1
            self.shift=prior
            if prior:
                pair=moving_pairs(view).get(prior.pair)
                elapsed=(view.tick-prior.started)*.1
                ok,_=certify(view,pair,prior.target,elapsed,prior.duration,prior.commands)
                j=ok[0] if ok else self.emergency(view)
            else:
                j=self.stay(view,-3.)
            self.last_reason="deadline"
        self.command=j
        return j

    def step(self,e,tick):
        s,v,a=integrate(e.s,e.v,e.a,self.command,.1)
        d=lane_position((tick+1-self.shift.started)*.1,self.shift.duration) if self.shift else RAMP_D
        return Vehicle(e.id,"R",s,v,a,d)
