"""Rebuild historical baselines without changing archives."""
from concurrent.futures import ProcessPoolExecutor
import subprocess
import pandas as pd
import round10_common as old
from round10_physical import rebuild
from round11_common import *


def audit(cfg,resume=True,workers=2):
    out=run_dir("audit",cfg,["audit"],[PLAN.parent/"round11_preflight.py",ROOT/"tools/round10_physical.py"])
    if reuse(out,resume):
        return
    results=subprocess.check_output([sys.executable,"-B","-X","utf8",str(PLAN.parent/"round11_preflight.py")])
    atomic(out/"preflight.txt",results)
    scores=pd.read_csv(old.directory("a")/"action_scores.csv")
    g=scores[(scores.split=="independent")&(scores.model=="gmm")]
    width=g.groupby("order").width.mean()
    diff=(g.brier_online-g.brier_frozen).mean()
    assert round(diff,6)==.000003 and list(width.iloc[[0,-1]].round(2))==[42.74,42.69]
    jobs=[]
    for line in ("admission","pressure"):
        src=old.directory(line)
        for r in csv_rows(src/"run_ledger.csv"):
            task=r["task"]
            jobs.append((cfg,line,task,src/r["file"],r["sha256"],out/"shards"/(task+".gz"),False))
    rows=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for a in pool.map(rebuild,jobs):
            rows.append(a)
            if len(rows)%20==0:
                print("R10 raw replay",len(rows),flush=True)
    write_csv(out/"recount.csv",rows)
    assert not sum(r["wrong_order_steps"] for r in rows)
    bad=[r for r in rows if r.get("ramp_neighbor_deficit_steps")]
    assert len(bad)==6
    complete(out,dict(rebuilt=len(rows),deficits=len(bad),width=width.to_list(),brier=diff))


if __name__=="__main__":
    audit(config(ROOT/"configs/round11.yaml"))

