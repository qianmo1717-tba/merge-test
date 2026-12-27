"""Generate driver-disjoint contexts and fit residual models without holdout access."""
from dataclasses import replace
import io
import pickle
from scipy.optimize import least_squares
from merge_exp import offline
from merge_exp.driver import Driver, idm
from merge_exp.response import JointMixture, basis, roll, Context, Vehicle, Road
from round12_common import *


def build(n,seed,external):
    rows=offline.generate(n,seed,.1,external)
    assert len(rows["action"])==n
    if external:
        rng=np.random.default_rng([seed,901])
        # Reintegrate with a shifted following law, pulse timing and measurement noise.
        for i,arr in enumerate(rows["snapshot"]):
            cars=[Vehicle(name,"R" if name=="E" else "M",*v) if np.isfinite(v[0]) else None
                  for v,name in zip(arr,"EBAC")]
            ctx=Context(*cars,rows["x"][i,7],Road())
            f=Driver(rng.normal(27.3,1.8),rng.uniform(1.,1.9),rng.uniform(1.4,2.7),
                     rng.uniform(1.25,1.85),rng.uniform(1.5,2.6))
            a,s,_,_=roll(ctx,.1,40,int(rows["action"][i]),f,rng.uniform(.2,.85),rng.uniform(.4,1.25))
            rows["positions"][i]=s
            rows["a"][i]=a+rng.normal(0,.045,40)+basis(.1)@rng.normal(0,[.05,.07,.06])
        rows["z"]=rows["a"][:,:10].sum(1)*.1
        rows["r"]=(rows["a"]-rows["reference"][np.arange(n),rows["action"]])@np.linalg.pinv(basis(.1)).T
    return rows


def weak_fit(tr):
    x=tr["x"]
    mask=(tr["action"]==0)&(x[:,1]>45)&(x[:,9]==0)&(tr["scene"]!="front_brake")
    s=tr["snapshot"][mask]
    y=tr["a"][mask,5]
    def error(params):
        f=Driver(*params)
        desired=np.array([idm(b[1],a[1],a[0]-b[0]-4.8,f) for _,b,a,_ in s])
        return np.clip(desired,s[:,1,2]-1.5,s[:,1,2]+1.5)-y
    fit=least_squares(error,[27,1.5,2,1.3,2],bounds=([22,.7,1,.7,1],[32,2.5,4,2,4]),loss="soft_l1")
    return dict(weak_n=len(s),driver=fit.x.tolist(),rmse=float(np.mean(fit.fun**2)**.5))


def data(cfg,resume):
    import torch
    from merge_exp.cvae import train
    torch.set_num_threads(1)
    torch.use_deterministic_algorithms(True)
    out=run_dir("data",cfg,["models"],[PLAN.parent/"round12_protocol.json"])
    if reuse(out,resume):
        return
    parts={}
    dataset={}
    for i,(key,n) in enumerate(zip(("train","validation","same","independent"),(6000,1500,3000,3000))):
        path=out/f"{key}.npz"
        rows=build(n,cfg["ranges"]["models"][0]+i,key=="independent")
        buff=io.BytesIO()
        np.savez_compressed(buff,**rows)
        atomic(path,buff.getvalue())
        parts[key]=rows
        dataset[key]=dict(seed=cfg["ranges"]["models"][0]+i,n=n,drivers=len(set(rows["driver"])),sha256=fingerprint(path))
        print("data",key,n,flush=True)
    assert sum(p["drivers"] for p in dataset.values())==len(set(np.concatenate([d["driver"] for d in parts.values()])))
    write_json(out/"dataset_manifest.json",dict(source="local simulation, grouped by driver before scoring",
               observed_external=False,license="project-generated synthetic events",splits=dataset,
               observation="first 1 s of 4 s motion, nonoverlapping interactions"))
    tr,va=parts["train"],parts["validation"]
    calibration=weak_fit(tr)
    history=[]
    models=[]
    for seed in cfg["initializations"]:
        print("training",seed,flush=True)
        fitted,info=offline.fit(tr,va,4,.1,seed)
        gauss=tuple(JointMixture(tr["x"][tr["action"]==b],tr["r"][tr["action"]==b],1,seed) for b in range(2))
        path=out/f"gmm-{seed}.pkl"
        atomic(path,pickle.dumps((fitted,gauss),protocol=5))
        state,records=train(tr,va,seed,epochs=70,patience=10)
        history.extend(records)
        path2=out/f"cvae-{seed}.pt"
        buff=io.BytesIO()
        torch.save(state,buff)
        atomic(path2,buff.getvalue())
        models.append(dict(seed=seed,fit=info,gmm=fingerprint(path),cvae=fingerprint(path2),
                           epoch=state["best_epoch"],validation=state["validation_objective"]))
    write_csv(out/"training.csv",history)
    write_json(out/"model_manifest.json",dict(weak_idm=calibration,reference="shared archived nominal IDM",
               seeds=models,latent=3,selected_for_control=cfg["initializations"][0],sigma="validation only"))
    complete(out,dict(events=13500,initializations=3,weak_n=calibration["weak_n"]))
