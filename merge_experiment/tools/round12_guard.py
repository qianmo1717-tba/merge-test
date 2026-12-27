"""Launch check for the moving horizon, with the same safety distances as the executor."""
from dataclasses import replace
from merge_exp.driver import Driver
from round10_control import lead_step,rollout,certify,moving_pairs


def renew(view,shift):
    # Reject launches whose cached controls fail when the 1.8 s disturbance
    # envelope is anchored at a subsequent control epoch, with an unimpeded rear vehicle and nonaccelerating front.
    from merge_exp.planner import lane_position
    from merge_exp.driver import WIDTH
    import numpy as np
    path=rollout(view.ego,shift.commands)
    lateral=lane_position(np.arange(1,31)*.1,shift.duration)
    cars=[c for c in view.main if c.id in shift.pair]
    e=view.ego
    commands=shift.commands
    for k in range(28):
        from merge_exp.driver import advance
        for i,x in enumerate(cars):
            # Upper envelope for unimpeded IDM over the registered driver support.
            free=1.75*max(0.,1-(x.v/29.)**4)
            accel=min(x.a+.25,max(x.a-.25,free))
            if x.id==shift.pair[0]:
                accel=min(0.,x.a)
            s,v=advance(x.s,x.v,accel,.1)
            cars[i]=replace(x,s=s,v=v,a=accel if v else 0.)
        e=replace(e,s=path[0,k],v=path[1,k],a=path[2,k],d=lateral[k])
        if k%2:
            current=replace(view,tick=view.tick+k+1,main=tuple(cars),ego=e)
            pair=moving_pairs(current).get(shift.pair)
            js,why=certify(current,pair,shift.target,(k+1)*.1,shift.duration)
            if not js:
                js,why=certify(current,pair,shift.target,(k+1)*.1,shift.duration,commands[1:])
            if not js:
                return why,k+1
            commands=js
            path[:,k+1:]=rollout(e,js)
    return "",0

