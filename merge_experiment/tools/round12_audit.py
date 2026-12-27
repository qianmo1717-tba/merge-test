"""R11 locked baseline, physical replay accounting and first divergence."""
from round12_common import *
import subprocess
import pandas as pd
from round11_verify import trajectory,independent
from round11_diagnostics import first_cut
from round11_runs import metrics


def audit(cfg,resume=True):
    src=ROOT/cfg["baseline"]
    check=PLAN.parent/"round12_preflight.py"
    out=run_dir("audit",cfg,["audit"],[check,src/"completion.json",src/"seed_metrics.csv"])
    if reuse(out,resume):
        return
    atomic(out/"preflight.txt",subprocess.check_output([sys.executable,"-B","-X","utf8",str(check)]))
    hashes=[]
    for f in [src/"completion.json",*(RUNS/"round11-safety").glob("*/completion.json")]:
        doc=read_json(f)
        for name,h in doc["files"].items():
            assert fingerprint(f.parent/name)==h
        hashes.append(dict(path=str(f),sha=fingerprint(f),summary=doc["summary"]))
    write_json(out/"historical.json",hashes)
    paired={}
    table=[]
    cuts=[]
    saved={r["task"]:r for r in csv_rows(src/"seed_metrics.csv")}
    for i,row in enumerate(csv_rows(src/"run_ledger.csv")):
        path=src/row["file"]
        raw=unpack(path)
        row["samples"]=int(row["samples"])
        row["unsafe"]=int(row["unsafe"])
        safety=trajectory(raw,path,row)
        m,_,_=metrics(raw)
        list(independent(raw,m))
        for metric in ("new_entry","chain5","chain","ramp","main","pending720","unsafe"):
            assert m[metric]==int(saved[row["task"]][metric])
        table.append(dict(**safety,seed=row["seed"],source=row["file"],chain=m["chain5"]))
        if row["arm"] in ("TRACK_AP","FULL_AP"):
            paired.setdefault(row["task"].rsplit("-",1)[0],{})[row["arm"]]=path
            if row["arm"]=="TRACK_AP":
                cuts.extend(first_cut(raw,path))
        if i%20==19:
            print("R11 checked",i+1,flush=True)
    rows=[]
    for key,pair in paired.items():
        x,y=[unpack(pair[k]) for k in ("FULL_AP","TRACK_AP")]
        assert x["schedule"]==y["schedule"]
        a,b=[np.memmap(pair[k].with_suffix(".bin"),dtype="<f8",mode="r").reshape(-1,6) for k in ("FULL_AP","TRACK_AP")]
        indices=np.where((a[:min(len(a),len(b))]!=b[:min(len(a),len(b))]).any(1))[0]
        command=next((u[0] for u,v in zip(x["decisions"],y["decisions"]) if u[:2]!=v[:2] or abs(u[2]-v[2])>1e-9),None)
        shift=next((u["id"] for u,v in zip(x["records"],y["records"]) if u.get("pair")!=v.get("pair") or u["start"]!=v["start"]),None)
        forecast=[v for v in x["branches"] if v["kind"]=="forecast"]
        first=next((v for v in forecast if abs(v["p_y"]-v["prior"])>1e-10),{})
        rows.append(dict(task=key,seed=x["seed"],scene=x["scene"]["name"],command=command,shift=shift,
                     physical_tick=a[indices[0],0] if len(indices) else None,exact=len(a)==len(b) and not len(indices),
                     forecasts=len(forecast),changed_p=sum(abs(v["p_y"]-v["prior"])>1e-10 for v in forecast),
                     first_prediction=first.get("tick"),first_pair=first.get("pair"),updates=x["calls"].get("updated",0),
                     nominal=x["counts"].get("nominal",0),launch=x["counts"].get("launch",0),
                     negative=x["counts"].get("empty_band",0),dynamic=x["counts"].get("dynamic",0)))
    write_csv(out/"first_divergence.csv",rows)
    write_csv(out/"baseline_safety.csv",table)
    write_csv(out/"historical_constraints.csv",cuts)
    complete(out,dict(tasks=len(table),identical=sum(r["exact"] for r in rows),commands=sum(r["command"] is not None for r in rows),
                      forecasts=sum(r["forecasts"] for r in rows),changed=sum(r["changed_p"] for r in rows)))


if __name__=="__main__":
    cfg=config(ROOT/"configs/round12.yaml")
    REVIEW.mkdir(exist_ok=True)
    atomic(REVIEW/"resolved_config.yaml",yaml.safe_dump(cfg,allow_unicode=True).encode())
    audit(cfg)
    from round12_models import data
    data(cfg,True)

