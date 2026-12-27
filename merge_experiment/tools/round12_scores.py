"""Score one-step-ahead action beliefs and conditional motion by driver cluster."""
import pickle
from time import perf_counter
import pandas as pd
from merge_exp.belief import angle_prior, posterior, statistics, yield_probability
from merge_exp.response import basis
from merge_exp.round4_e1 import trace_scores
from round12_common import *
from round12_joint import H, logpdf


def evaluate(cfg,folder,split,seed):
    from merge_exp.cvae import ResidualPredictor
    with (folder/f"gmm-{seed}.pkl").open("rb") as f:
        model,gauss=pickle.load(f)
    vae=ResidualPredictor.load(folder/f"cvae-{seed}.pt")
    with np.load(folder/f"{split}.npz") as data:
        d={k:data[k] for k in data}
    rng=np.random.default_rng([seed, int(split=="independent"),34])
    actions=model.logit.predict_proba(d["x"])[:,1]
    phi=basis(.1)
    grids={step:angle_prior(step) for step in cfg["angle_steps"]}
    rows=[]
    traces=[]
    beliefs={}
    for start in range(0,len(actions),64):
        block=d["x"][start:start+64]
        t=perf_counter()
        conds=[vae.conditions(block,k,rng,64) for k in (0,1)]
        cost=(perf_counter()-t)*1000/len(block)
        for offset,x in enumerate(block):
            i=start+offset
            driver=d["driver"][i]
            y=int(d["action"][i])
            mask=tuple(map(bool,d["feasible"][i]))
            delta,gain=d["delta"][i],d["gain"][i]
            info=dict(split=split,driver=driver,event=d["event"][i],init=seed,scene=d["scene"][i],
                      action=y,order=i%5+1,mask="KY" if all(mask) else "K" if mask[0] else "Y",
                      sensitivity=gain>0 and all(mask))
            prob={step:yield_probability(delta,gain,g,model.beta,mask) for step,(g,_) in grids.items()}
            for name in ("gmm","cvae","gaussian"):
                begin=perf_counter()
                if name=="cvae":
                    pair=[a[offset] for a in conds]
                else:
                    pair=[a.condition(x) for a in (gauss if name=="gaussian" else model.gmm)]
                cond_ms=(perf_counter()-begin)*1000+(cost if name=="cvae" else 0.)
                ref=d["reference"][i]
                logs=np.array([c.likelihood(d["z"][i],a[:10],phi[:10],.1,model.sigma) for c,a in zip(pair,ref)])
                old_logs=logs
                observation=H@(d["a"][i,:10]-ref[0,:10])
                logs=np.array([logpdf(c,a-ref[0],observation) for c,a in zip(pair,ref)])
                scores=trace_scores(pair[y],d["initial"][i],d["snapshot"][i],ref[y],d["positions"][i],
                                    phi,.1,64,np.random.default_rng([seed,i,133]))
                rec=dict(**info,model=name,obs_nll=-logs[y],speed_nll=-old_logs[y],false_y=float(logs[1]-logs[0]>np.log(2)),**scores,condition_ms=cond_ms,
                         inference_ms=(perf_counter()-begin)*1000+(cost if name=="cvae" else 0.))
                if name!="gaussian":
                    for step,(grid,prior) in grids.items():
                        key=(driver,name,step)
                        before=beliefs.get(key,prior)
                        online=float(before@prob[step])
                        after=posterior(before,prob[step],logs)
                        assert abs(after.sum()-1)<1e-10
                        beliefs[key]=after
                        if step!=1:
                            rec[f"online_grid_{step}"]=online
                            continue
                        for method,likelihood in (("speed",old_logs),("known",np.where(np.arange(2)==y,0.,-np.inf))):
                            tag=(driver,name,method)
                            previous=beliefs.get(tag,prior)
                            rec["brier_"+method]=float((previous@prob[step]-y)**2)
                            beliefs[tag]=posterior(previous,prob[step],likelihood)
                        stats=statistics(grid,after)
                        lo,hi=stats["posterior_lower"],stats["posterior_upper"]
                        theta=d["angle"][i]
                        probabilities=dict(frozen=float(prior@prob[step]),online=online,
                            logit=actions[i] if all(mask) else float(mask[1]),
                            fixed=float(yield_probability(delta,gain,model.fixed_angle,model.beta,mask)),
                            oracle=float(yield_probability(delta,gain,theta,model.beta,mask)))
                        for label,v in probabilities.items():
                            rec["p_"+label]=v
                            rec["brier_"+label]=(v-y)**2
                            rec["loss_"+label]=-np.log(max(1e-12,v if y else 1-v))
                        rec.update(angle_mae=abs(stats["posterior_mean"]-theta),width=hi-lo,covered=float(lo<=theta<=hi))
                        traces.append(dict(**info,model=name,dv=observation[0],gap_change=observation[1],prior_mean=before@grid,online=online,log_k=logs[0],log_y=logs[1],
                                      normalized=after.sum(),delta=delta,gain=gain,true_angle=theta,**stats))
                rows.append(rec)
    return rows,traces


def score(cfg,resume):
    import torch
    torch.set_num_threads(1)
    data=directory("data")
    out=run_dir("a",cfg,["scores","joint"],[data/"completion.json"])
    if reuse(out,resume):
        return out
    frames=[]
    traces=[]
    for split in ("same","independent"):
        for seed in cfg["initializations"]:
            path=out/f"{split}-{seed}.csv"
            post=out/f"{split}-{seed}-belief.csv"
            lock=path.with_suffix(".json")
            if not (resume and lock.exists() and all(p.exists() and fingerprint(p)==read_json(lock)[p.name] for p in [path,post])):
                rows,history=evaluate(cfg,data,split,seed)
                write_csv(path,rows)
                write_csv(post,history)
                write_json(lock,{p.name:fingerprint(p) for p in [path,post]})
            frames.append(pd.read_csv(path))
            traces.append(pd.read_csv(post))
            print("A/B scored",split,seed,flush=True)
    frame=pd.concat(frames,ignore_index=True)
    pd.concat(traces).to_csv(out/"posterior_trace.csv",index=False)
    keys=["split","driver","event","scene","order","action","mask","sensitivity","model"]
    grouped=frame.groupby(keys,as_index=False).mean(numeric_only=True).drop(columns="init")
    grouped.to_csv(out/"trajectory_scores.csv",index=False)
    pref=grouped[grouped.model!="gaussian"].copy()
    pref.to_csv(out/"action_scores.csv",index=False)
    summary=[]
    for split,part in grouped.groupby("split"):
        means=part.groupby(["driver","model"]).mean(numeric_only=True)
        g=means.xs("gmm",level="model")
        c=means.xs("cvae",level="model")
        for label in ("fixed","logit","frozen","oracle"):
            summary.append(dict(split=split,contrast="online-"+label,metric="brier",**ci(g.brier_online-g["brier_"+label])))
        for label,values in (("cvae-online-frozen",c.brier_online-c.brier_frozen),
                             ("joint-speed",g.brier_online-g.brier_speed),("known-frozen",g.brier_known-g.brier_frozen)):
            summary.append(dict(split=split,contrast=label,metric="brier",**ci(values)))
        for m in ("obs_nll","speed_nll","ade_m","fde_m","physical_invalid","band_m","coverage","inference_ms"):
            summary.append(dict(split=split,contrast="cvae-gmm",metric=m,**ci(c[m]-g[m])))
        summary.append(dict(split=split,contrast="interaction",metric="brier",
            **ci((c.brier_online-c.brier_frozen)-(g.brier_online-g.brier_frozen))))
    write_csv(out/"predictor_factorial.csv",summary)
    pref["decile"]=np.minimum(9,(pref.p_online*10).astype(int))
    pref.groupby(["split","model","decile"]).agg(n=("action","size"),pred=("p_online","mean"),
                observed=("action","mean")).reset_index().to_csv(out/"calibration.csv",index=False)
    pref.groupby(["split","model","order","scene","mask","sensitivity"]).mean(numeric_only=True).reset_index().to_csv(
        out/"by_observation.csv",index=False)
    grouped.groupby(["split","model"]).mean(numeric_only=True).reset_index().to_csv(out/"predictor_means.csv",index=False)
    pref["segment"]=np.select([pref["mask"]!="KY",pref.scene=="front_brake",pref.sensitivity],
                              ["forced","front_brake","sensitive"],default="weak")
    pref[pref.action==0].groupby(["split","model","segment"]).agg(n=("event","size"),false_y=("false_y","mean")).to_csv(out/"false_y.csv")
    pref.groupby(["split","model","segment"]).mean(numeric_only=True).to_csv(out/"segments.csv")
    complete(out,dict(holdout=6000,models=3,initializations=3,posterior_updates=sum(map(len,traces))))
    return out


if __name__=="__main__":
    score(config(ROOT/"configs/round12.yaml"),True)
