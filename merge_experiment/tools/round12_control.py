"""Absolute-time tracking and guarded shared execution."""
from copy import copy
from dataclasses import replace
from time import perf_counter
import numpy as np
from merge_exp.driver import LENGTH, clip, safety_distance
from merge_exp.round5_recovery import recovery_wait
from merge_exp.round8 import moving_pairs,real_windows
from merge_exp.planner import bounded_jerk, integrate
from merge_exp.safety import sampled_stop
from round10_control import Head,certify,ordered,rollout


def screen(e,pair):
    a,b=pair.front,pair.rear
    if b.s>550 or a.s+10*(a.v+.5)<e.s:
        return "remote"
    if a.s-b.s<28:
        return "28m"
    if e.v<.25 and b.v>12 and b.s>e.s-80:
        return "80m"
    if not any(a.s+a.v*h>e.s+max(0,e.v*h-1.5*h*h)+16 and
               b.s+b.v*h<min(548,e.s+e.v*h+1.25*h*h)-16 and
               a.s-b.s+(a.v-b.v)*h>38 for h in (2,4,6,8,10,12)):
        return "38m_envelope"
    return ""


def periodic(e):
    return 30 if e.v<.25 else 12


def predict(car,t):
    a=min(.5,max(-3,car.a))
    h=min(1,t)
    return car.s+car.v*t+a*h*(t-.5*h),max(0,car.v+a*h)


def band(g,t,speed,road):
    front,vf=predict(g.front,t)
    rear,vr=predict(g.rear,t)
    return (rear+LENGTH+safety_distance(vr,speed,road),
            min(road.ramp_end-LENGTH/2,front-LENGTH-safety_distance(speed,vf,road)))


def nominate(view,pairs,dense=False):
    """Jerk-limited prefix lattice. Overlap tests nominate only, never authorize."""
    e=view.ego
    if not pairs:
        return []
    times=np.arange(51)*.2 if dense else np.arange(21)*.5
    dt=times[1]
    targets=np.linspace(-3,2.5,23) if dense else np.array([-3,-2,-1,0,.75,1.5,2,2.5])
    acc=e.a+np.clip(targets[:,None]-e.a,-2.5*times,2.5*times)
    jerk=np.diff(acc,axis=1)/dt
    vel=np.c_[np.full(len(targets),e.v),e.v+np.cumsum(dt*acc[:,:-1]+.5*dt**2*jerk,axis=1)]
    pos=np.c_[np.full(len(targets),e.s),e.s+np.cumsum(dt*vel[:,:-1]+.5*dt**2*acc[:,:-1]+jerk*dt**3/6,axis=1)]
    # Once a sample stops we search again from the measured stopped state.
    ok=(np.minimum.accumulate(vel,axis=1)>=0)&(np.maximum.accumulate(vel,axis=1)<=31)&(pos+3*vel-10<=547.6)
    candidates=[]
    for g in pairs:
        a,b=g.front,g.rear
        if b.s>547.6 or a.s+10*a.v+125<e.s:
            continue
        front=a.s+a.v*times+min(.5,max(-3,a.a))*np.minimum(1,times)*(times-.5*np.minimum(1,times))
        rear=b.s+b.v*times+min(.5,max(-3,b.a))*np.minimum(1,times)*(times-.5*np.minimum(1,times))
        possible=ok&(front>pos)&(rear<pos)
        if not possible.any():
            continue
        for h in (1.5,3.):
            sf=front+a.v*h-.65*min(h,1.8)*(2*h-min(h,1.8))
            sr=rear+b.v*h+.85*min(h,1.8)*(2*h-min(h,1.8))
            vf=np.maximum(0,a.v-1.3*min(h,1.8))
            vr=min(31,b.v+1.7*min(h,1.8))
            u=np.minimum(547.6,sf-LENGTH-2-.8*vel-np.maximum(0,vel**2-vf**2)/8)
            l=sr+LENGTH+2+.8*vr+np.maximum(0,vr**2-vel**2)/8
            estimated=pos+vel*h
            possible&=(estimated+1.25*h*h>=l)&(estimated-1.5*h*h<=u)
        rows,cols=np.nonzero(possible)
        if not len(cols):
            continue
        for idx in np.argsort(cols+.05*np.abs(targets[rows]))[:(12 if dense else 3)]:
            i,k=int(rows[idx]),int(cols[idx])
            s,v=float(pos[i,k]),float(vel[i,k])
            if k and sampled_stop(s,v,float(acc[i,k]),.1,.2,547.6,mode="comfort").status!="safe":
                continue
            low,high=band(g,times[k],v,view.road)
            candidates.append(dict(pair=g.key,due=view.tick+2*round(times[k]*5),at=view.tick,s=s,v=v,
                lower=low,upper=high,vlo=max(0,v-1),vhi=min(31,v+1),
                target=float(targets[i]),legacy=screen(e,g),launch=0.))
            if not dense:
                break
    return sorted(candidates,key=lambda c:(c["due"],abs(c["target"])))


class Controller(Head):
    def __init__(self,mode,seed,local=False,factors="111",dense=False):
        super().__init__(local)
        self.mode=mode
        self.seed=seed
        self.f,self.track,self.retry=map(int,factors)
        self.dense=dense
        self.goal=None
        self.last_pairs=None
        self.trace=[]
        self.menu=[]
        self.pick=None
        self.policy=None
        if mode not in ("W10","TRACK","BASE","P3"):
            from round12_policy import Policy
            self.policy=Policy(mode,seed)

    def reset(self,ident):
        if ident!=self.owner:
            self.goal=None
            self.last_pairs=None
            self.menu=[]
            if self.policy:
                self.policy.pending=None
        super().reset(ident)

    def attempt(self,view,pair,target,duration=3.):
        from round12_guard import renew
        command=super().attempt(view,pair,target,duration)
        if command is not None:
            reason,offset=renew(view,self.shift)
            if reason:
                self.counts["launch"]-=1
                self.counts["reanchor_"+reason]+=1
                self.last_reason="reanchor_"+reason
                self.trace.append(dict(tick=view.tick,ego=view.ego.id,pair=pair.key,reason=self.last_reason,
                    target=target,offset=offset,actual_s=view.ego.s,actual_v=view.ego.v,room=547.6-view.ego.s))
                self.shift=None
                return None
        return command

    def issue(self,view,g):
        for target in dict.fromkeys((g["launch"],0.,1.5,-1.5,2.5)):
            cmd=self.attempt(view,moving_pairs(view).get(g["pair"]),target)
            if cmd is not None:
                self.goal=None
                return cmd
        self.goal=None
        return None

    def align(self,view,g,pairs):
        e=view.ego
        pair=pairs.get(g["pair"])
        n=(g["due"]-view.tick)//2
        if pair is None or n<0:
            self.last_reason="lost_pair"
            self.goal=None
            return None
        if g.get("branch_key") and view.tick<g["at"]+10:
            self.last_reason="prefix"
            return self.stay(view,g["branch_key"][1])
        if not n:
            return self.issue(view,g)
        t=.2*n
        low,high=band(pair,t,g["v"],view.road)
        # The ramp does not yet overlap. Use the projected overlap constraints
        # translated back to launch position as a soft terminal objective.
        l,u=band(pair,t+1.5,g["v"],view.road)
        low=max(low-6,l-1.5*g["v"]-2.8)
        high=min(high+6,u-1.5*g["v"]+3.4)
        g=dict(g,lower=low,upper=high,valid=view.tick)
        if low>high or low>e.s+e.v*t+1.25*t*t or high<e.s+e.v*t-1.5*t*t:
            self.goal=None
            self.last_reason="lost_corridor"
            return None
        best=None
        for target in (g["target"],0.,(g["v"]-e.v)/t,2*(clip(g["s"],low,high)-e.s-e.v*t)/(t*t)):
            s,v,a=e.s,e.v,e.a
            effort=0.
            for _ in range(n):
                j=bounded_jerk(a,target,.2)
                effort+=.2*j*j
                for _ in range(2):
                    s,v,a=integrate(s,v,a,j,.1)
            cost=((s-clip(s,low,high))/10)**2+((v-clip(v,g["vlo"],g["vhi"]))/2.5)**2
            cost+=.01*effort/2.5+.02*((s-g["s"])/10)**2+.01*(g["v"]-v)**2
            if best is None or cost<best[0]:
                best=(cost,target)
        self.goal=g if self.track else None
        self.last_reason="track" if self.track else "approach"
        return self.stay(view,best[1])

    def plan(self,view):
        e=view.ego
        tick=view.tick
        if self.mode=="W10":
            return self.deterministic(view)
        if self.mode=="P3":
            from merge_exp.game import decide
            if tick>=self.next_search:
                self.counts["p3"]+=1
                self.next_search=tick+10
                opt,_=decide(view,None,None,.1,0,None,"deterministic")
                if opt.mode=="merge":
                    cmd=self.attempt(view,opt.gap,opt.accel)
                    if cmd is not None:
                        return cmd
            return self.stay(view,-3.)
        pairs=moving_pairs(view)
        if self.policy and self.policy.recommended:
            r=self.policy.recommended
            self.goal=None
            self.next_search=tick+2
            command=self.attempt(view,pairs.get(r["pair"]),r["target"]) if r["pair"] else self.stay(view,e.a+.2*r["jerks"][0])
            self.policy.logs[-1].update(accepted=command is not None,issued=command)
            if command is not None:
                self.last_reason="recourse"
                return command
        if self.goal:
            command=self.align(view,self.goal,pairs)
            if command is not None:
                return command
            self.counts[self.last_reason]+=1
            if self.retry:
                self.next_search=tick
        near=tuple(k for k,g in pairs.items() if g.rear.s<e.s+10 and g.front.s>e.s-30)
        if self.retry and near!=self.last_pairs:
            self.next_search=tick
        self.menu=[]
        if tick<self.next_search:
            return self.stay(view,recovery_wait(view)[0])
        self.last_pairs=near
        self.next_search=tick+(30 if self.retry else periodic(e))
        if e.v>=.25:
            self.next_search=min(self.next_search,tick+10)
        self.counts["search"]+=1
        pairs={k:g for k,g in pairs.items() if g.rear.s<548 and g.front.s+10*g.front.v+125>e.s}
        if not self.f:
            pairs={k:g for k,g in pairs.items() if not screen(e,g)}
            if e.v<=.25 and not any(g.front.s-g.rear.s>100 for g in pairs.values()):
                pairs={}
        self.menu=self.policy.search(view,pairs,self.deadline,nominate) if self.policy else nominate(view,pairs.values(),self.dense)
        # Retain an immediate physical test even when coarse constant-speed nomination failed.
        for key,g in pairs.items():
            if ordered(view,g) and (self.f or g.front.s-g.rear.s>65) and not any(
                    c["due"]==tick and c["pair"]==key for c in self.menu):
                l,u=band(g,0,e.v,view.road)
                if l<=e.s+8 and u>=e.s-8 and e.s+3*e.v-13<548:
                    self.menu.insert(0,dict(pair=key,due=tick,at=tick,s=e.s,v=e.v,lower=l,upper=u,
                        vlo=e.v,vhi=e.v,target=0.,legacy=screen(e,g),launch=0.))
        self.counts["nominal"]+=len(self.menu)
        if self.menu and self.policy:
            self.menu=self.policy.rank(view,self.menu,pairs)
        if self.pick is not None and self.menu:
            self.menu=self.menu[self.pick:self.pick+1]
            self.pick=None
        for candidate in self.menu:
            self.goal=candidate
            if not self.track and candidate["due"]>tick:
                self.next_search=min(self.next_search,tick+min(10,candidate["due"]-tick))
            j=self.align(view,candidate,pairs)
            if j is not None:
                return j
        return self.stay(view,recovery_wait(view)[0])

    def decide(self,view,started,budget=.2):
        self.reset(view.ego.id)
        if view.tick%2:
            return self.command
        if self.local:
            from merge_exp.round8 import visible_main
            view=replace(view,main=tuple(visible_main(view)))
        prior=(copy(self.shift),self.goal,self.next_search,self.last_pairs,self.counts.copy(),self.menu,self.pick)
        self.deadline=started+min(budget*.45,.09)
        self.last_reason="wait"
        if self.policy:
            self.policy.update(view)
        j=self.follow(view) if self.shift else self.plan(view)
        if self.policy:
            self.policy.selected=(self.goal or {}).get("branch_key")
            self.policy.observe(view,j,self)
        if perf_counter()-started>budget:
            if self.policy:
                self.policy.pending=None
                self.policy.logs.append(dict(kind="timeout",tick=view.tick,ego=view.ego.id))
            self.shift,self.goal,self.next_search,self.last_pairs,self.counts,self.menu,self.pick=prior
            self.counts["deadline"]+=1
            if self.shift:
                cached=self.shift.commands[1:]
                js,_=certify(view,moving_pairs(view).get(self.shift.pair),self.shift.target,
                    (view.tick-self.shift.started)*.1,3.,cached)
                if js:
                    self.shift.commands=js
                j=js[0] if js else self.emergency(view)
            else:
                j=self.stay(view,-3.)
            self.last_reason="deadline"
        self.command=j
        if self.goal or self.menu or self.last_reason!="wait":
            self.trace.append(dict(tick=view.tick,ego=view.ego.id,actual_s=view.ego.s,actual_v=view.ego.v,
                room=547.6-view.ego.s,command=j,reason=self.last_reason,
                **(self.goal or (self.menu[0] if self.menu else {}))))
        return j

