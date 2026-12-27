"""Conditional joint observation density and known-action information ceiling."""
from round11_common import *
import pandas as pd
from merge_exp.belief import angle_prior,yield_probability,posterior
from scipy.special import expit
from scipy.stats import multivariate_normal


def features(d):
    # Subtract the nominal K motion from both observations. For the same
    # leader displacement the residual gap is minus the displacement residual.
    residual=d["a"][:,:10]-d["reference"][:,0,:10]
    return np.column_stack((residual.sum(1)*.1,-residual@(np.arange(9.5,0,-1)*.01)))


def conditional(d,k):
    # A full covariance likelihood includes the dependence of gap on speed.
    yy=d["reference"][:,k,:10]-d["reference"][:,0,:10]
    return np.column_stack((yy.sum(1)*.1,-yy@(np.arange(9.5,0,-1)*.01)))


def joint(cfg,resume):
    src=directory("data")
    out=run_dir("joint",cfg,["joint"],[src/"completion.json",directory("a")/"completion.json"])
    if reuse(out,resume):
        return
    def load(split):
        with np.load(src/f"{split}.npz") as a:
            return dict(a)
    tr=load("train")
    val=load("validation")
    def density(d,weight):
        logs=[]
        for k in (0,1):
            x=(features(tr)-conditional(tr,k))[tr["action"]==k]
            cov=np.cov(x.T)
            cov=(1-weight)*cov+weight*np.diag(np.diag(cov))
            logs.append(multivariate_normal.logpdf(features(d)-conditional(d,k),mean=x.mean(0),cov=cov))
        return np.stack(logs,axis=1)
    def loss(d,z):
        return float(np.mean(np.logaddexp(z[:,0],z[:,1])-z[np.arange(len(z)),d["action"]]))
    candidates=[(loss(val,density(val,x)),x) for x in (0,.01,.05,.1)]
    shrink=min(candidates)[1]
    write_json(out/"validation.json",dict(scores=candidates,shrink=shrink))
    angle,prior=angle_prior(1.)
    fits=read_json(src/"model_manifest.json")["seeds"]
    history=pd.read_csv(directory("a")/"posterior_trace.csv")
    records=[]
    for split in ("same","independent"):
        d=load(split)
        joint_logs=density(d,shrink)
        for fit in fits:
            seed=fit["seed"]
            base=history[(history.split==split)&(history.model=="gmm")&(history.init==seed)]
            assert list(base.event)==list(d["event"])
            states={}
            for i,row in enumerate(base.itertuples()):
                p=yield_probability(row.delta,row.gain,angle,fit["fit"]["beta"],tuple(d["feasible"][i]))
                for mode,logs in (("speed",[row.log_k,row.log_y]),("joint",joint_logs[i]),
                                  ("action",[0 if b==row.action else -np.inf for b in range(2)])):
                    key=(row.driver,mode)
                    prior_i=states.get(key,prior)
                    pred=float(prior_i@p)
                    after=posterior(prior_i,p,logs)
                    states[key]=after
                    y=row.action
                    if mode=="speed":
                        assert abs(row.online-pred)<1e-8
                    label="forced" if row.mask!="KY" else "sensitive" if row.sensitivity else "weak"
                    py=float(expit(logs[1]-logs[0]))
                    records.append(dict(split=split,driver=row.driver,event=row.event,init=seed,mode=mode,
                        stratum=label,action=y,span=np.ptp(p),brier=(pred-y)**2,
                        logloss=-np.log(max(1e-12,pred if y else 1-pred)),overlap=2*min(py,1-py),
                        classification=-np.log(max(1e-12,py if y else 1-py)),post_norm=after.sum(),
                        calibrated=py,prior_mean=prior_i@angle,after_mean=after@angle,prob=pred))
    data=pd.DataFrame(records)
    data.to_csv(out/"information.csv",index=False)
    data["bin"]=np.minimum(9,(data.calibrated*10).astype(int))
    data.groupby(["split","mode","bin"]).agg(prob=("calibrated","mean"),actual=("action","mean"),n=("event","nunique")).to_csv(out/"bins.csv")
    scores=data.groupby(["split","mode","stratum","driver","event"],as_index=False).mean(numeric_only=True)
    rows=[]
    for split,part in scores.groupby("split"):
        for label,sub in [("all",part),*part.groupby("stratum")]:
            grouped=sub.groupby(["mode","driver"]).mean(numeric_only=True)
            for mode in ("speed","joint","action"):
                g=grouped.loc[mode]
                diff=g.brier-grouped.loc["speed"].brier
                rows.append(dict(split=split,stratum=label,mode=mode,events=sub.event.nunique(),
                                 brier=g.brier.mean(),loss=g.logloss.mean(),span=g.span.mean(),
                                 overlap=g.overlap.mean(),classification=g.classification.mean(),**ci(diff)))
    write_csv(out/"information_scores.csv",rows)
    complete(out,dict(tasks=len(records),validation_shrink=shrink))

