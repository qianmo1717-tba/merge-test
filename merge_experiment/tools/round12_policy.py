"""V3 search. Fixed observation kernel, conditional paths and evidence-specific controls."""
from collections import Counter
from dataclasses import replace
from functools import lru_cache
import pickle
from time import perf_counter
import numpy as np
from merge_exp.belief import Beliefs,yield_probability,posterior
from merge_exp.driver import Driver,LENGTH,safety_distance
from merge_exp.response import Context,nominal,basis
from merge_exp.planner import bounded_jerk,time_axis,projected_ego
from merge_exp.round4_proxy import compare
from merge_exp.sim import random_stream
from merge_exp.safety import sampled_stop
from round12_common import directory,read_json
from round12_joint import H,logpdf,identity,evidence,noise
from round10_control import certify,ordered,rollout,moving_pairs,lead_step
from round11_policy import select


@lru_cache(maxsize=1)
def models():
    import torch
    from merge_exp.cvae import ResidualPredictor
    torch.set_num_threads(1)
    folder=directory("data")
    seed=read_json(folder/"model_manifest.json")["selected_for_control"]
    with (folder/f"gmm-{seed}.pkl").open("rb") as stream:
        model,_=pickle.load(stream)
    noise()
    return model,ResidualPredictor.load(folder/f"cvae-{seed}.pt")


def prefix(ego,signal):
    a=ego.a
    js=[]
    for i in range(65):
        j=bounded_jerk(a,signal if i<5 else 0.,.2)
        js.append(j)
        a+=.2*j
    return js,rollout(ego,js)


def available(pos,speed,front,vf,rear,vr):
    """Every path counts once even if multiple starts pass the three-second sweep."""
    upper=front-LENGTH-2-.8*speed-np.maximum(0,speed**2-vf**2)/8
    lower=rear+LENGTH+2+.8*vr+np.maximum(0,vr**2-speed**2)/8
    good=(pos>=lower)&(pos<=upper)&(pos<=547.6)&(speed<=31)
    invalid=np.pad(np.cumsum(~good,axis=1),((0,0),(1,0)))
    starts=np.arange(0,101,5)
    return invalid[:,starts+30]==invalid[:,starts+14]


def conditional_windows(ctx,ref,conds,seed,tick,num,path):
    rng=random_stream(seed,tick,ctx.rear.id,ctx.signal,"joint")
    pos,speed,_=path
    steps=np.arange(1,131)*.1
    front=ctx.leader
    h=np.minimum(steps,1)
    vf=front.v+h*np.clip(front.a,-3,.5)
    sf=front.s+(front.v+vf)*h*.5+vf*(steps-h)
    q=[]
    q4=[]
    union=[]
    bins=[]
    examples=[]
    invalid=[]
    coarse=[]
    for b,cond in enumerate(conds):
        draws,w=cond.samples(num,rng)
        acc=np.broadcast_to(ref.a[b],(len(w),130)).copy()
        acc[:,:40]+=draws@basis(.1).T
        vr=ctx.rear.v+np.cumsum(acc,axis=1)*.1
        rear=ctx.rear.s+np.cumsum(.1*vr-.005*acc,axis=1)
        bad=((acc< -3)|(acc>2.5)|(vr<0)|(vr>31)).any(axis=1)
        ok=available(pos,speed,sf,vf,rear,vr)&~bad[:,None]
        hit=ok.any(axis=1)
        either=hit.copy()
        c=ctx.follower
        if c:
            # A car yielding in the first gap is the front of the second.
            # Propagate the observed follower using bounded IDM at half-second knots.
            sc=np.full(len(w),float(c.s))
            vc=np.full(len(w),float(c.v))
            chain_s=[]
            chain_v=[]
            for i in range(0,130,5):
                gap=np.maximum(.1,rear[:,i]-sc-LENGTH)
                desired=2+np.maximum(0,1.3*vc+vc*(vc-vr[:,i])/3.4641)
                a=np.clip(1.5*(1-(vc/27)**4-(desired/gap)**2),-3,2.5)
                t=np.arange(1,6)*.1
                vel=np.maximum(0,vc[:,None]+a[:,None]*t)
                points=sc[:,None]+(vc[:,None]+vel)*t*.5
                sc,vc=points[:,-1],vel[:,-1]
                chain_s.append(points)
                chain_v.append(vel)
            either|=available(pos,speed,rear,vr,np.hstack(chain_s),np.hstack(chain_v)).any(1)&~bad
        q.append(float(w@hit))
        q4.append(float(w@ok[:,:3].any(1)))
        union.append(float(w@either))
        invalid.append(float(w@bad))
        coarse.append(np.flatnonzero(ok.any(0)).tolist())
        obs=(acc[:,:10]-ref.a[0,:10])@H.T+rng.multivariate_normal(np.zeros(2),noise(),size=len(w))
        logs=[logpdf(c,ref.a[k]-ref.a[0],obs) for k,c in enumerate(conds)]
        groups=evidence(logs[1]-logs[0])
        bins.append(np.bincount(groups,weights=w,minlength=3))
        for i in range(len(w)):
            examples.append((int(groups[i]),b,float(w[i]),float(rear[i,9]),float(vr[i,9]),float(acc[i,9]),bool(bad[i])))
    return q,q4,union,np.array(bins),examples,invalid,coarse


def continuation(view,ctx,path,example,legacy):
    _,_,_,s,v,a,invalid=example
    e=replace(view.ego,s=path[0,9],v=path[1,9],a=path[2,9])
    options={}
    refs={}
    for name,target in (("stop",-3.),("delay",0.)):
        j=bounded_jerk(e.a,target,.2)
        x,y,z=rollout(e,[j])[:,-1]
        stop=sampled_stop(x,y,z,.1,.2,547.6,mode="comfort",keep_commands=True)
        if stop.status=="safe":
            refs[name]=dict(pair=None,jerks=[j,*stop.jerks],x=x,v=y)
    cars=list(view.main)
    baseline=list(cars)
    cost=0.
    for i in range(10):
        lead=reflead=None
        for k,c in enumerate(cars):
            base=baseline[k]
            baseline[k]=lead_step(base,reflead,Driver())
            new=lead_step(c,lead,Driver())
            if c.id==ctx.rear.id and not invalid:
                frac=(i+1)/10
                new=replace(new,s=ctx.rear.s+(s-ctx.rear.s)*frac,v=ctx.rear.v+(v-ctx.rear.v)*frac,a=a)
            cars[k]=new
            lead,reflead=c,base
            cost+=.1*((max(0,baseline[k].v-new.v)/10)**2+(max(0,baseline[k].a-new.a)/3)**2)
    future=replace(view,ego=e,tick=view.tick+10,main=tuple(cars))
    main=sum(c.s<800<=c.s+max(0,c.v)*64 for c in cars)
    for name,r in refs.items():
        options[name]=(float(main),-1.-cost-.002*abs(r["jerks"][0]))
    if invalid:
        return options,refs
    for pair in moving_pairs(future).values():
        if not ordered(future,pair):
            continue
        for target in (0.,1.5,-1.5):
            js,why=certify(future,pair,target)
            if not js:
                continue
            route=rollout(e,js)
            if legacy:
                ps,pv,_,_=projected_ego(e,target,.1,40)
                dc,_,delay=compare(future,(time_axis(.1,4),ps,pv,1.,3.),{},None,"legacy")
                if dc<0 or delay>1e-8:
                    continue
            actual=list(cars)
            control=list(baseline)
            loss=cost
            feasible=True
            for h in range(32):
                lead=reference=None
                for k,vehicle in enumerate(actual):
                    original=control[k]
                    if h>=14 and vehicle.id==pair.rear.id:
                        lead=replace(e,s=route[0,h],v=route[1,h],a=route[2,h],d=0.)
                    now=lead_step(vehicle,lead,Driver())
                    ref=lead_step(original,reference,Driver())
                    if now.a< -3.01 or (lead and lead.s-vehicle.s-LENGTH<safety_distance(vehicle.v,lead.v,view.road)-1e-7):
                        feasible=False
                        break
                    loss+=.1*((max(0,ref.v-now.v)/10)**2+(max(0,ref.a-now.a)/3)**2)
                    actual[k],control[k]=now,ref
                    lead,reference=vehicle,original
                if not feasible:
                    break
            if not feasible:
                continue
            key="/".join(pair.key)+"/"+str(target)
            sec=4.2+(800-route[0,-1])/max(2,route[1,-1])
            through=sum(c.s<800<=c.s+max(c.v,0)*60.8 or c.s>=800 and prior.s<800 for c,prior in zip(actual,cars))
            comfort=float(np.mean(route[2]**2)/9+np.mean(np.square(js))/6.25+3.5**2*720/3**5/100)
            options[key]=(float(through+(sec<=65)),-loss-sec/65-.02*comfort)
            refs[key]=dict(pair=pair.key,jerks=js,target=target,disturbance=loss,comfort=comfort)
    return options,refs

from round11_policy import Policy as PriorPolicy


class Policy(PriorPolicy):
    def __init__(self,mode,seed):
        super().__init__(mode,seed)
        self.selected=None
        self.frozen=mode in ("FROZEN","FROZEN_CVAE")
        self.active=None
        self.recommended=None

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
        if self.mode in ("CVAE","FROZEN_CVAE"):
            self.calls["cvae"]+=1
            rng=random_stream(self.seed,tick,ctx.rear.id,"cvae")
            return [vae.condition(ctx.features(),i,rng,8) for i in (0,1)]
        self.calls["gmm"]+=1
        return [m.condition(ctx.features()) for m in gm.gmm]

    def prepare(self,view,pairs,deadline,num=8,offline=False):
        self.pool={}
        self.selected=None
        self.calls["post" if self.mode=="POST" else "pre"]+=1
        e=view.ego
        nearby=sorted(pairs.values(),key=lambda g:abs((g.front.s+g.rear.s)/2-e.s))
        if not offline:
            nearby=[g for g in nearby if g.rear.s<=e.s+60 and g.front.s>=e.s-120][:2]
            if not nearby or (e.v<.25 and e.s>=546.6):
                self.calls["no_prefix"]+=1
                return self.pool
        paths={u:prefix(e,u) for u in (0.,1.5,-1.5)}
        for signal in paths:
            js,path=paths[signal]
            if sampled_stop(*path[:,9],.1,.2,547.6,mode="comfort").status!="safe":
                continue
            for g in nearby:
                if perf_counter()>deadline:
                    self.calls["unexamined"]+=1
                    break
                if not offline and (g.front.s<e.s-120 or g.rear.s>e.s+60):
                    continue
                pred=self.prediction(view,g,signal)
                if not pred:
                    self.calls["unsupported"]+=1
                    continue
                ctx,ref,p,py=pred
                ref=replace(ref,a=nominal(ctx,.1,local=13.).a)
                conds=self.distribution(ctx,view.tick)
                q,q4,union,bins,samples,invalid,coarse=conditional_windows(ctx,ref,conds,self.seed,view.tick,num,path)
                w=np.array([1-py,py])@bins
                assert abs(w.sum()-1)<1e-9
                prior=float(self.belief.prior@p)
                meta=identity(py,prior,*[x if valid else None for x,valid in zip(q,ref.feasible)])
                meta.update(tick=view.tick,ego=e.id,kind="forecast",pair=g.key,target=signal,p_y=py,prior=prior,
                    weights=w.tolist(),union=union,invalid=invalid,coarse=coarse,q4=q4,
                    theta=float(np.degrees(np.arctan(ref.delta/ref.gain))) if ref.gain>0 and ref.delta>0 and all(ref.feasible) else None,
                    split=False,chosen=False,actions=[],menus=[],shared=None,branch=None)
                self.pool[g.key,signal]=(meta,ctx,ref,p,conds,bins,samples)
        for key,(m,*_) in self.pool.items():
            rivals=[r[0] for k,r in self.pool.items() if k[0]!=key[0] and k[1]==key[1]]
            if rivals and m["D"]:
                rival=max(x["gap"] for x in rivals)
                m["threshold"]=(rival-m["qk"])/m["D"]
                m["fixed_flip"]=(m["frozen_gap"]-rival)*(m["gap"]-rival)<0
        return self.pool

    def search(self,view,pairs,deadline,nominate):
        if self.mode=="POST":
            pool=nominate(view,pairs.values())
            self.prepare(view,pairs,deadline)
            return pool
        self.prepare(view,pairs,deadline)
        priority={}
        for (key,signal),(m,*_) in self.pool.items():
            priority[key]=max(priority.get(key,0.),m["gap"])
        ranked=sorted(pairs,key=lambda k:-priority.get(k,0))
        kept=ranked[:3]
        natural=next((k for k,g in pairs.items() if ordered(view,g)),None)
        if natural and natural not in kept:
            kept.append(natural)
        pool=nominate(view,[pairs[k] for k in kept])
        for (key,signal),(m,ctx,ref,*_) in self.pool.items():
            if key not in kept or not m["gap"]:
                continue
            js,path=prefix(view.ego,signal)
            for step in sorted(set(m["coarse"][0]+m["coarse"][1])):
                n=max(5,round(step*2.5))
                s,v,a=path[:,2*n-1]
                if sampled_stop(s,v,a,.1,.2,547.6,mode="comfort").status!="safe":
                    continue
                pool.append(dict(pair=key,due=view.tick+2*n,at=view.tick,s=s,v=v,lower=s-1,upper=s+1,
                                 vlo=v-1,vhi=v+1,target=signal,legacy="",launch=0.,conditional=True))
                break
        return pool

    def rank(self,view,choices,pairs):
        ranked=[]
        used=set()
        self.calls["open" if self.mode=="OPEN" else "branch"]+=1
        for c in sorted(choices,key=lambda v:v["due"]):
            k=c["pair"]
            if k not in pairs:
                continue
            if c["due"]==view.tick:
                ranked.append(((1e4,0.),c))
                continue
            available_keys=[key for key in self.pool if key[0]==k]
            if not available_keys:
                continue
            key=min(available_keys,key=lambda v:abs(v[1]-c["target"]))
            if key in used or len(used)>=2:
                continue
            used.add(key)
            m,ctx,ref,p,conds,bins,samples=self.pool[key]
            if c["due"]-view.tick<10 or self.pending:
                ranked.append(((0.,0.),c))
                continue
            weights=m["weights"]
            js,path=prefix(view.ego,key[1])
            menus=[]
            refs=[]
            inferred=[]
            for i,w in enumerate(weights):
                if w<=1e-12:
                    menus.append({})
                    refs.append({})
                    inferred.append(None)
                    continue
                hypo=posterior(self.belief.get(ctx.rear.id),p,np.log(np.maximum(bins[:,i],1e-300)))
                inferred.append(float(hypo@p))
                examples=[v for v in samples if v[0]==i and v[2]>0]
                sample=max(examples,key=lambda v:(v[-1],v[3]))
                options,plans=continuation(view,ctx,path,sample,self.mode=="LEGACY_COST")
                menus.append(options)
                refs.append(plans)
            self.calls["recourse"]+=1
            shared,value,actions=select(weights,menus)
            if self.mode=="OPEN" and shared is not None:
                common=set.intersection(*(set(menu) for w,menu in zip(weights,menus) if w>1e-12))
                best=max(sorted(common),key=lambda k:tuple(sum(w*np.array(menu[k]) for w,menu in zip(weights,menus) if w>1e-12)))
                actions=[best if w>1e-12 else None for w in weights]
            objective=shared if self.mode=="OPEN" else value
            m.update(menus=menus,actions=actions,trajectories=refs,shared=shared,branch=value,
                     proposed_p=inferred,split=len(set(actions)-{None})>1,prefix=js[:5])
            if objective is not None:
                score=(objective[0],objective[1]-.01*np.mean(np.square(js[:5]))-.01*(c["due"]-view.tick))
                ranked.append((score,dict(c,branch_key=key)))
        ranked.sort(key=lambda item:item[0],reverse=True)
        if ranked:
            self.selected=ranked[0][1].get("branch_key")
        return [c for score,c in ranked]

    def update(self,view):
        self.pool={}
        self.recommended=None
        self.selected=None
        if not self.pending:
            return
        start,ctx,ref,p,conds,plan=self.pending
        if view.tick<start+10:
            return
        self.pending=None
        lookup={c.id:c for c in view.main}
        b,a=lookup.get(ctx.rear.id),lookup.get(ctx.leader.id)
        if not b or not a:
            self.calls["missing"]+=1
            return
        delta=H@ref.a[0,:10]
        # Subtract the common realized leader displacement from the two gap changes.
        gap=(a.s-b.s)-(ctx.leader.s-ctx.rear.s)
        obs=np.array([b.v-ctx.rear.v,gap-(a.s-ctx.leader.s)+ctx.rear.v])-delta
        logs=[float(logpdf(c,ref.a[k]-ref.a[0],obs)) for k,c in enumerate(conds)]
        before=self.belief.get(b.id)
        group=int(evidence(logs[1]-logs[0]))
        supported=max(logs)>-40 and all(ref.feasible)
        if supported and not self.frozen:
            assert self.belief.update(b.id,start,view.tick,p,logs)
            self.calls["updated"]+=1
        if supported and plan and plan["actions"]:
            self.recommended=plan["trajectories"][group].get(plan["actions"][group])
        self.logs.append(dict(kind="actual",ego=view.ego.id,tick=view.tick,start=start,rear=b.id,
             z=obs.tolist(),gap=gap,log_k=logs[0],log_y=logs[1],bin=group,supported=supported,
             before=before.tolist(),after=self.belief.get(b.id).tolist(),p=p.tolist(),suggestion=self.recommended))

    def observe(self,view,j,head):
        key=head.shift.pair if head.shift else head.goal["pair"] if head.goal else None
        if head.last_reason=="deadline":
            self.pending=None
            return
        plan=None
        for k,(m,*_) in self.pool.items():
            chosen=k==self.selected and k[0]==key
            self.logs.append(dict(m,chosen=chosen,command=j,actual_pair=key))
            if chosen:
                plan=m
        if self.pending and not plan:
            return
        pairs=moving_pairs(view)
        g=pairs.get(key) or next((v for v in pairs.values() if ordered(view,v) and view.ego.s-v.rear.s<80),None)
        if g and (key or view.tick%10==0):
            signal=plan["target"] if plan else view.ego.a+.2*j
            pred=self.prediction(view,g,signal)
            if pred:
                ctx,ref,p,py=pred
                self.pending=(view.tick,ctx,ref,p,self.distribution(ctx,view.tick),plan)
                self.calls["sent"]+=1

