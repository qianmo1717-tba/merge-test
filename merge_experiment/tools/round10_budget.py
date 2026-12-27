"""Secondary unbatched, common-budget test. No model selection or refitting."""
import pickle
from time import perf_counter_ns
import pandas as pd
from merge_exp.response import basis
from round10_common import *


def budget(cfg,resume):
    src=directory("data")
    out=run_dir("budget",cfg,["budget"],[src/"completion.json",directory("a")/"completion.json"])
    if reuse(out,resume):
        return
    import torch
    from merge_exp.cvae import ResidualPredictor
    torch.set_num_threads(1)
    write_json(out/"protocol.json",dict(secondary=True,split="independent",samples=64,diagnostic_budget_ms=2,
        full_deadline_ms=200,includes="K and Y conditional density and trajectory draws, no batch",
        fallback="archived single Gaussian for missed density, evaluated offline",weights="driver clustered"))
    phi=basis(.1)
    with np.load(src/"independent.npz") as f:
        d={k:f[k] for k in f.files}
    rows=[]
    for seed in cfg["initializations"]:
        file=out/f"{seed}.csv"
        check=out/f"{seed}.sha256"
        if resume and file.exists() and check.exists() and fingerprint(file)==check.read_text():
            rows.extend(csv_rows(file))
            continue
        with (src/f"gmm-{seed}.pkl").open("rb") as f:
            model,normal=pickle.load(f)
        vae=ResidualPredictor.load(src/f"cvae-{seed}.pt")
        part=[]
        for i,x in enumerate(d["x"]):
            y=int(d["action"][i])
            ref=d["reference"][i]
            z=d["z"][i]
            back=-normal[y].condition(x).likelihood(z,ref[y,:10],phi[:10],.1,model.sigma)
            for name in (("gmm","cvae") if i%2 else ("cvae","gmm")):
                rng=np.random.default_rng([seed,i,151])
                draws=np.random.default_rng([seed,i,155])
                start=perf_counter_ns()
                logs=[]
                for k in (0,1):
                    c=model.gmm[k].condition(x) if name=="gmm" else vae.condition(x,k,rng,64)
                    logs.append(c.likelihood(z,ref[k,:10],phi[:10],.1,model.sigma))
                    coeff,w=c.samples(64,draws)
                    a=ref[k]+coeff@phi.T
                    v=d["initial"][i,1]+np.cumsum(a,axis=1)*.1
                    s=d["initial"][i,0]+np.cumsum(v*.1-a*.005,axis=1)
                ms=(perf_counter_ns()-start)*1e-6
                part.append(dict(driver=d["driver"][i],event=d["event"][i],model=name,init=seed,
                    ms=ms,nll=-logs[y],diagnostic_nll=-logs[y] if ms<=2 else back,
                    full_nll=-logs[y] if ms<=200 else back))
        write_csv(file,part)
        atomic(check,fingerprint(file).encode())
        rows.extend(part)
        print("Offline model latency",seed,len(part),flush=True)
    frame=pd.DataFrame(rows)
    for key in ("ms","nll","diagnostic_nll","full_nll"):
        frame[key]=frame[key].astype(float)
    assert len(frame)==18000
    frame.to_csv(out/"unbatched.csv",index=False)
    by=frame.groupby(["model","driver"]).mean(numeric_only=True)
    result={}
    for name,g in frame.groupby("model"):
        result[name]=dict(n=len(g),miss2=int((g.ms>2).sum()),miss200=int((g.ms>200).sum()),
                          median_ms=float(g.ms.median()),p99_ms=float(g.ms.quantile(.99)))
    for k in ("nll","diagnostic_nll","full_nll"):
        result[k]=ci(by.loc["cvae",k]-by.loc["gmm",k])
    complete(out,result)
