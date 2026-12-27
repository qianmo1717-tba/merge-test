"""Bounded real moving-gap search compatible with the shared execution guard."""

from dataclasses import dataclass
from time import perf_counter

import numpy as np

from .corridor import position_bounds
from .driver import LENGTH, WIDTH
from .game import Gap
from .planner import lane_position, time_axis
from .round4_graph import Window, roll_states
from .round5_recovery import visible_main
from .round7 import settings_for_arm as round7_arm
from .safety import sampled_stop
from .spacetime import Candidate

ARMS=("w00","w01","w10","w11")


def settings_for_arm(settings, arm):
    historical={"w00":"c00","w01":"c10","w10":"c00","w11":"c00"}
    if arm not in historical:
        return settings
    # The older round-four W1/W2 IDs intentionally retain their original behavior.
    return dict(round7_arm(settings,historical[arm]),round8_moving=arm in ("w10","w11"),
                round8_reanchor=arm=="w11")


def moving_pairs(view, *, local=False):
    cars=tuple(visible_main(view) if local else sorted(view.main,key=lambda c:(-c.s,c.id)))
    return {(a.id,b.id): Gap(a,b,cars[i+2] if i+2<len(cars) else None)
            for i,(a,b) in enumerate(zip(cars,cars[1:]))}


@dataclass(frozen=True)
class MovingWindow(Window):
    approach_target: float=0.
    alignment_interval: tuple=()
    nominal_min_margin: float=0.


def opposing_predictions(pairs,launch,times,front):
    """Vectorized forecast using the same bounded continuation as adverse_corridor."""
    cars=[pair.front if front else pair.rear for pair in pairs]
    s0,v0,a0=np.asarray([(c.s,c.v,c.a) for c in cars],dtype=float).T
    start=launch[:,None]
    acc=np.clip(a0,-3,.5)
    stop=np.divide(-v0,acc,out=np.full_like(v0,np.inf),where=acc<0)
    active=np.minimum(start,np.minimum(1.,stop))
    v=np.maximum(0,v0+acc*active)
    s=s0+v0*active+.5*acc*active**2+v*(start-active)
    actual_a=np.where(start==0,a0,np.where((start<1)&(v>0),acc,0.))
    adverse=np.minimum(-1.3,actual_a) if front else np.maximum(1.7,actual_a)
    end=v/-adverse if front else np.maximum(0.,31.-v)/adverse
    span=np.minimum(np.minimum(times,1.8),end[...,None])
    speed=np.maximum(0.,v[...,None]+adverse[...,None]*span)
    position=s[...,None]+v[...,None]*span+.5*adverse[...,None]*span**2+speed*(times-span)
    return position[:,None],speed[:,None]


def real_windows(view,dt,period,settings,pairs=None,deadline=None,*,expanded=False):
    """Construct gap windows on a fixed launch grid and intersect reachable ego paths."""
    started=perf_counter()
    pairs=tuple((moving_pairs(view,local=settings.get("round8_local_only",False)) if pairs is None else pairs).values())
    counts=dict(real_pairs=len(pairs),real_paths_checked=0,real_corridor_empty=0,real_reachable_clear=0,
                real_exit_rejected=0,real_budget_exhausted=False,real_terminated_at_s=None)
    if not pairs:
        return [],counts,None
    dt_ticks=round(period/dt)
    shift_count=int(settings.get("round8_max_start_steps",48))
    stride=int(settings.get("round8_start_stride_steps",3))
    slots=np.arange(0,shift_count+1,stride)
    ego=view.ego
    initial=np.asarray([ego.s,ego.v,ego.a],dtype=float)
    prefix_targets=np.asarray((-3.,-2.,-1.,0.,1.,1.75,2.5) if not expanded else
                               (-3.,-2.5,-2.,-1.5,-1.,-.5,0.,.5,1.,1.5,2.,2.5))
    alignment_targets=np.asarray((-2.,-.8,0.,1.1,2.5) if not expanded else (-3.,-2.,-1.,0.,.7,1.4,2.,2.5))
    duration=3.0
    tail=view.road.ramp_end-LENGTH/2
    cycles=round((duration+period)/period)
    times=time_axis(dt,cycles*period)
    shared=(np.abs(lane_position(times,duration))<=WIDTH)&(times<=duration+period+1e-8)
    prefix,commands=roll_states(np.broadcast_to(initial,(len(prefix_targets),3)),prefix_targets,shift_count,dt,period)
    first=np.broadcast_to(initial,(len(prefix_targets),1,3))
    states=np.concatenate((first,prefix),axis=1)
    max_speed=np.maximum.accumulate(states[...,1],axis=1)
    n=len(prefix_targets)*len(alignment_targets)
    ranked=[]
    nearest=None
    cutoff=deadline if deadline is not None else float("inf")
    for block in np.array_split(slots, max(1,int(np.ceil(len(slots)/4)))):
        if perf_counter()>=cutoff:
            counts["real_budget_exhausted"]=True
            break
        counts["real_terminated_at_s"]=float(block[-1]*period)
        q=block*dt_ticks
        attainable=states[:,q].transpose(1,0,2)
        good=(attainable[...,0]<tail)&(max_speed[:,q].T<=31.+1e-7)
        if not good.any():
            continue
        from_align=np.repeat(attainable,len(alignment_targets),axis=1)
        flat_targets=np.tile(alignment_targets,len(block)*len(prefix_targets))
        points,lat_jerk=roll_states(from_align.reshape(-1,3),flat_targets,cycles,dt,period)
        points=points.reshape(len(block),n,-1,3)
        lat_jerk=lat_jerk.reshape(len(block),n,-1)
        position=points[...,0][:,:,None,:]
        speed=points[...,1][:,:,None,:]
        front=opposing_predictions(pairs,block*period,times,True)
        rear=opposing_predictions(pairs,block*period,times,False)
        lower,upper,front_limit,road_limit=position_bounds(view.road,speed,shared,times<=duration+1e-8,front,rear)
        reachable=np.repeat(good,len(alignment_targets),axis=1)&(points[...,1].max(axis=-1)<=31.+1e-7)
        lanes=front[0]-rear[0]
        adjacent=(lanes[:,:, :,shared]>=LENGTH).all(axis=-1)
        margin=np.minimum(upper-position,position-lower).min(axis=-1)
        width=(upper-lower).min(axis=-1)
        valid=reachable[:,:,None]&adjacent
        counts["real_paths_checked"]+=int(valid.sum())
        counts["real_corridor_empty"]+=int(((width<0)&valid).sum())
        admissible=valid&(margin>=.05)
        counts["real_reachable_clear"]+=int(admissible.sum())

        def construct(i,j,k,cert=None):
            launch=int(block[i]); parent=j//len(alignment_targets); pair=pairs[k]
            assumed=attainable[i,parent]
            span=launch*dt_ticks
            s,v,_=assumed
            full=np.concatenate((prefix[parent,:span],points[i,j]))
            accepted_front=float(np.min(front_limit[i,j,k]-position[i,j,0]))
            accepted_rear=float(np.min(position[i,j,0]-lower[i,j,k]))
            accepted_road=float(np.min(road_limit-position[i,j,0]))
            ident=f'{view.tick}:moving:{pair.front.id}:{pair.rear.id}:{launch}:{parent}:{j%len(alignment_targets)}'
            c=Candidate(ident,*pair.key,(0.,0.),(launch*period,launch*period),float(s),float(v),duration,
                         tuple(float(x) for x in commands[parent,:launch]),cert.jerks if cert else (),
                         float(flat_targets[i*n+j]),"K",(accepted_front,accepted_rear,accepted_road),
                         view.tick*dt+(launch+1)*period)
            fits=from_align[i,admissible[i,:,k],1]
            reach=(float(fits.min()),float(fits.max())) if len(fits) else (float(v),float(v))
            return MovingWindow(c,tuple(np.r_[commands[parent,:launch],lat_jerk[i,j]]),*map(tuple,full.T),launch,
                                cert.margin if cert else None,cert.status if cert else None,
                                float(prefix_targets[parent]),reach,float(margin[i,j,k]))

        if valid.any():
            flat=int(np.argmax(np.where(valid,margin,-np.inf)))
            i,j,k=np.unravel_index(flat,margin.shape)
            score=float(margin[i,j,k])
            if nearest is None or score>nearest.nominal_min_margin:
                nearest=construct(i,j,k)
        picks=sorted(zip(*np.nonzero(admissible)),key=lambda t:(block[t[0]],-margin[t],t))[:8]
        seen=set()
        for i,j,k in picks:
            if perf_counter()>=cutoff:
                counts["real_budget_exhausted"]=True
                break
            signature=block[i],k,j//len(alignment_targets)
            if signature in seen:
                continue
            seen.add(signature)
            aligned=attainable[i,j//len(alignment_targets)]
            stop=sampled_stop(*aligned,dt,period,tail,mode="comfort",keep_commands=True)
            if stop.status!="safe":
                counts["real_exit_rejected"]+=1
                continue
            w=construct(i,j,k,stop)
            ranked.append((w.shift_step,-w.nominal_min_margin,w.info.candidate_id,w))
        if len(ranked)>=settings.get("round8_rank_cap",6):
            break
    counts["real_search_ms"]=(perf_counter()-started)*1000
    return [r[-1] for r in sorted(ranked)[:settings.get("round8_rank_cap",6)]],counts,nearest
