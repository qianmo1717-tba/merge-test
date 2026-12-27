"""Discrete absolute-time release sets, retaining holes between speed intervals."""
from merge_exp.driver import LENGTH,safety_distance

def project_set(intervals,normal):
    if not intervals:
        return None
    values={max(lo,min(normal,hi)) for _,_,lo,hi in intervals}
    return min(values,key=lambda v:(-len({t for t,_,l,h in intervals if l<=v<=h}),abs(v-normal),v))


def releases(ctrl,tick,delay):
    if ctrl.shift:
        return [ctrl.shift.started+round(ctrl.shift.duration*10)]
    possible={x["due"]+30 for x in ([ctrl.goal] if ctrl.goal else ctrl.menu) if x["due"]>=tick}
    if not possible:
        return []
    return sorted(possible)


def multi(car,leader,main,times,tick,normal,road):
    ts=[max(.2,(x-tick)*.1) for x in times]
    if not ts:
        return None,[]
    lo=max(0.,car.v-3*min(ts))
    hi=min(31.,car.v+2.5*min(ts))
    for t in ts:
        hi=min(hi,leader.v+max(0.,leader.s-car.s-LENGTH-2)/t,2*(547.6-car.s)/t-car.v)
    out=[]
    if hi>=lo:
        for when,t in zip(times,ts):
            for a,b in zip(main,main[1:]):
                bottom=b.s+b.v*t+LENGTH+safety_distance(b.v,lo,road)
                top=a.s+a.v*t-LENGTH-safety_distance(hi,a.v,road)
                low=max(lo,2*(bottom-car.s)/t-car.v)
                high=min(hi,2*(top-car.s)/t-car.v)
                if low<=high:
                    out.append((when,[a.id,b.id],low,high))
    return project_set(out,normal),out

