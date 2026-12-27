"""Common first second, conditional motion integration and constrained continuation menus."""
from collections import Counter
from dataclasses import replace
from functools import lru_cache
import pickle
import numpy as np
from merge_exp.belief import Beliefs,yield_probability,posterior
from merge_exp.driver import Driver,LENGTH
from merge_exp.response import Context,nominal,basis
from merge_exp.planner import bounded_jerk,time_axis,projected_ego
from merge_exp.round4_proxy import compare
from merge_exp.sim import random_stream
from merge_exp.safety import sampled_stop
from round11_common import directory,read_json
from round10_control import certify,ordered,rollout,moving_pairs,lead_step


@lru_cache(maxsize=1)
def models():
    import torch
    from merge_exp.cvae import ResidualPredictor
    torch.set_num_threads(1)
    folder=directory("data")
    seed=read_json(folder/"model_manifest.json")["selected_for_control"]
    with (folder/f"gmm-{seed}.pkl").open("rb") as f:
        gmm,_=pickle.load(f)
    return gmm,ResidualPredictor.load(folder/f"cvae-{seed}.pt")


def evidence(ratio):
    return np.where(ratio < -np.log(2),0,np.where(ratio>np.log(2),2,1))


def select(weights,menus):
    active=[(w,m) for w,m in zip(weights,menus) if w>1e-12]
    if not active or any(not m for w,m in active):
        return None,None,[]
    common=set.intersection(*(set(m) for w,m in active))
    open_value=max((tuple(sum(w*np.array(m[k]) for w,m in active)) for k in sorted(common)),default=None)
    decisions=[max(m,key=m.get) if w>1e-12 else None for w,m in zip(weights,menus)]
    value=tuple(sum(w*np.array(max(m.values())) for w,m in active))
    if open_value is not None:
        assert tuple(np.round(value,9))>=tuple(np.round(open_value,9))
    return open_value,value,decisions


def menu(view,ctx,ref,conditional,legacy):
    a=view.ego.a
    js=[]
    for _ in range(5):
        j=bounded_jerk(a,ctx.signal,.2)
        js.append(j)
        a+=.2*j
    s,v,a=rollout(view.ego,js)
    if max(s)>547.6 or max(v)>31:
        return {}
    ego=replace(view.ego,s=float(s[-1]),v=float(v[-1]),a=float(a[-1]))
    cars=list(view.main)
    for h in range(10):
        new=[]
        lead=None
        for car in cars:
            if car.id==ctx.rear.id:
                def mix(x):
                    return float(x[0,h]*(1-conditional)+x[1,h]*conditional)
                nxt=replace(car,s=mix(ref.s),v=mix(ref.v),a=mix(ref.a))
            else:
                nxt=lead_step(car,lead,Driver())
            new.append(nxt)
            lead=car
        cars=new
    future=replace(view,ego=ego,main=tuple(cars),tick=view.tick+10)
    options={}
    for name,target in (("delay",0.),("stop",-3.)):
        j=bounded_jerk(ego.a,target,.2)
        x,y,z=rollout(ego,[j])[:,-1]
        if sampled_stop(x,y,z,.1,.2,547.6,mode="comfort").status=="safe":
            options[name]=(0.,-1.-.01*abs(j)-.01*(name=="stop"))
    for pair in moving_pairs(future).values():
        if not ordered(future,pair):
            continue
        label="current" if pair.rear.id==ctx.rear.id else "switch"
        for target in (0.,1.5,-1.5):
            seq,_=certify(future,pair,target)
            if seq:
                path=rollout(ego,seq)
                sec=4+(800-path[0,-1])/max(2,path[1,-1])
                if legacy:
                    ps,pv,_,_=projected_ego(ego,target,.1,40)
                    dc,_,delay=compare(future,(time_axis(.1,4),ps,pv,1.,3.),{},None,"legacy")
                    if dc<0 or delay>1e-8:
                        continue
                damage=max(0,pair.rear.v-path[1,-1])/10
                options[label+str(target)]=(float(sec<=65),-sec/65-.02*np.mean(np.square(seq))-damage)
    return options


class Policy:
    def __init__(self,mode,seed):
        self.mode=mode
        self.seed=seed
        self.belief=Beliefs(1.)
        self.pending=None
        self.logs=[]
        self.calls=Counter()
        self.trials=[]
        self.last=None

    def prediction(self,view,g,signal):
        ctx=Context(view.ego,g.rear,g.front,g.follower,signal,view.road)
        ref=nominal(ctx,.1)
        if not any(ref.feasible):
            return None
        p=yield_probability(ref.delta,ref.gain,self.belief.angles,models()[0].beta,ref.feasible)
        return ctx,ref,p,float(self.belief.get(g.rear.id)@p)

    def distribution(self,ctx,tick):
        self.calls["predict"]+=1
        gm,vae=models()
        if self.mode=="CVAE":
            rng=random_stream(self.seed,tick,ctx.rear.id,"cvae")
            return [vae.condition(ctx.features(),i,rng,64) for i in (0,1)]
        return [m.condition(ctx.features()) for m in gm.gmm]

    def rank(self,view,choices,pairs):
        pool=[]
        for c in choices:
            pred=self.prediction(view,pairs[c["pair"]],c["target"])
            if pred:
                ctx,ref,p,py=pred
                rank=(c["due"]-view.tick)*.1-(0 if self.mode=="POST" else py*ref.gain)
                pool.append((rank,c,pred))
        pool.sort(key=lambda x:x[0])
        # Reserve the earliest natural window and a different adjacent pair.
        kept=[]
        if pool:
            first=min(pool,key=lambda x:x[1]["due"])
            kept.append(first)
            kept.extend([x for x in pool if x[1]["pair"]!=first[1]["pair"]][:1])
            kept.extend(x for x in pool if x not in kept and len(kept)<3)
        self.trials=[]
        scores=[]
        for rank,c,(ctx,ref,p,py) in kept:
            conds=self.distribution(ctx,view.tick)
            chances,bins,invalid=opportunity(ctx,ref,conds,self.seed,view.tick)
            weights=np.array([1-py,py])@bins
            assert abs(weights.sum()-1)<1e-8
            menus=[]
            predicted=[]
            for i,mass in enumerate(weights):
                if mass<=1e-12:
                    menus.append({})
                    predicted.append(None)
                    continue
                conditional=py*bins[1,i]/mass
                inferred=posterior(self.belief.get(ctx.rear.id),p,np.log(np.maximum(1e-300,bins[:,i])))
                predicted.append(float(inferred@p))
                menus.append(menu(view,ctx,ref,conditional,self.mode=="LEGACY_COST"))
            shared,branch,actions=select(weights,menus)
            self.calls["recourse"]+=1
            value=shared if self.mode=="OPEN" else branch
            # A now-executable merge does not need to wait for evidence.
            direct=c["due"]==view.tick and ordered(view,pairs[c["pair"]])
            if direct:
                value=(1.,0.)
            score=None
            if value is not None:
                gap=(1-py)*chances[0]+py*chances[1]
                score=(value[0],value[1]+.2*gap-.02*abs(ctx.signal)-.01*(c["due"]-view.tick)-.04*py*ref.delta)
                scores.append((score,c))
            self.trials.append(dict(**c,weights=weights.tolist(),p_y=py,proposed_p=predicted,menus=menus,
                actions=actions,shared=shared,branch=branch,score=score,invalid=invalid,rank=rank,
                direct=direct,split=len(set(actions)-{None})>1,prior=float(self.belief.prior@p)))
        scores.sort(key=lambda x:x[0],reverse=True)
        return [v[1] for v in scores]

    def update(self,view):
        self.trials=[]
        if self.pending is None:
            return
        start,ctx,ref,p,conds=self.pending
        if view.tick<start+10:
            return
        self.pending=None
        car=next((x for x in view.main if x.id==ctx.rear.id),None)
        if car is None:
            self.calls["missing"]+=1
            return
        z=car.v-ctx.rear.v
        logs=[cond.likelihood(z,ref.a[b,:10],basis(.1)[:10],.1,models()[0].sigma) for b,cond in enumerate(conds)]
        before=self.belief.get(car.id)
        if self.mode!="FROZEN":
            assert self.belief.update(car.id,start,view.tick,p,logs)
            self.calls["updated"]+=1
        after=self.belief.get(car.id)
        self.logs.append(dict(kind="actual",ego=view.ego.id,tick=view.tick,start=start,rear=car.id,z=z,
                              log_k=logs[0],log_y=logs[1],bin=int(evidence(logs[1]-logs[0])),
                              before=before.tolist(),after=after.tolist()))

    def observe(self,view,j,head):
        key=head.shift.pair if head.shift else head.goal["pair"] if head.goal else None
        if head.last_reason=="deadline":
            self.pending=None
            return
        for row in self.trials:
            self.logs.append(dict(kind="forecast",ego=view.ego.id,tick=view.tick,chosen=row["pair"]==key,
                                  command=j,**row))
        if self.pending or not key:
            return
        pair=moving_pairs(view).get(key)
        if pair:
            signal=view.ego.a+.2*j
            prediction=self.prediction(view,pair,signal)
            if prediction:
                ctx,ref,p,_=prediction
                self.pending=(view.tick,ctx,ref,p,self.distribution(ctx,view.tick))
                self.calls["sent"]+=1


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
        bins=evidence(l1-l0)
        masses.append(np.bincount(bins,weights=w,minlength=3))
    return opportunities,np.array(masses),invalid


