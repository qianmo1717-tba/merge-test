"""Frozen inputs and atomic, hash-checked Round 11 runs."""
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import platform
import sys

import numpy as np
import yaml
from merge_exp.cli import atomic, fingerprint, read_json, source_files, write_json
from merge_exp.metrics import write_csv

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
REVIEW = RUNS / "round11-review"
PLAN = next((ROOT.parent/"output").glob("*第十一轮完整实验执行方案.md"))


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def cohort(t):
    return "pre_window" if t < 120 else "window" if t < 720 else "continued"


def inside(t):
    return t is not None and 120 <= t < 720


def csv_rows(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def pack(path, data):
    raw = json.dumps(data,default=lambda x:x.tolist(),allow_nan=False,separators=(",",":")).encode()
    atomic(path,gzip.compress(raw,compresslevel=2,mtime=0))


def unpack(path):
    with gzip.open(path,"rt",encoding="utf8") as f:
        return json.load(f)


def config(path):
    settings=yaml.safe_load(path.read_text(encoding="utf8"))
    base=path.parent/settings["extends"]
    cfg={**yaml.safe_load(base.read_text(encoding="utf8")),**settings}
    assert (cfg["dt_sim"],cfg["dt_control"],cfg["deadline_ms"],cfg["count_time"])==(.1,.2,200,600)
    cfg["input_hashes"]={p.name:fingerprint(p) for p in (path,base,PLAN,ROOT/"run.ps1")}
    cfg["legacy_sources"]={p.name:fingerprint(p) for p in (ROOT/"src/merge_exp").glob("*.py") if not p.name.startswith("round11")}
    cfg["input_hashes"]["protocol"]=fingerprint(PLAN.parent/"round11_protocol.json")
    for k in list(cfg):
        if "seed" in k and k not in ("bootstrap_seed","seed_ranges_inclusive"):
            del cfg[k]
    cfg["strategies"]=cfg["arms"]
    cfg["e2_arms"]=cfg["event_arms"]
    cfg["event_classes"]=["natural_gap","branch_sensitive","switch_gap","gap_loss","restart","short_ramp"]
    cfg["scenarios"]=[dict(name=name,svo="high",main_rate=times[0],ramp_rate=times[1]) for name,times in cfg["main_scenarios"].items()]
    cfg["angle_step"]=1
    cfg["output"]=cfg["review"]
    return cfg


def directory(stage):
    ref=RUNS/f"round11-{stage}"/"active.json"
    return ref.parent/read_json(ref)["version"]


def run_dir(stage,cfg,modules,inputs=()):
    sources={p.name:fingerprint(p) for p in [Path(__file__),*(ROOT/"tools"/f"round11_{n}.py" for n in modules)]}
    meta=dict(configuration=cfg,sources=sources,inputs={str(p):fingerprint(p) for p in inputs})
    version=digest(meta)[:14]
    out=RUNS/f"round11-{stage}"/version
    out.mkdir(parents=True,exist_ok=True)
    if not (out/"manifest.json").exists():
        write_json(out/"manifest.json",dict(**meta,started=now(),python=sys.version,hardware=platform.platform()))
        for file in sources:
            atomic(out/"source"/file,(ROOT/"tools"/file).read_bytes())
    write_json(out.parent/"active.json",dict(version=version))
    return out


def complete(out, fields):
    checks={p.relative_to(out).as_posix():fingerprint(p) for p in out.rglob("*")
            if p.is_file() and p.name!="completion.json"}
    write_json(out/"completion.json",dict(finished=now(),summary=fields,files=checks))
    print(out.parent.name,fields,flush=True)


def reuse(out,resume):
    if resume and (out/"completion.json").exists():
        prior=read_json(out/"completion.json")
        if all((out/f).is_file() and fingerprint(out/f)==h for f,h in prior["files"].items()):
            print(out.parent.name,"verified",prior["summary"],flush=True)
            return True
    return False


def ci(values,draws=10000):
    x=np.asarray(values,dtype=float)
    if not len(x) or not np.isfinite(x).all():
        return dict(n=len(x),estimate=None,lower=None,upper=None)
    low=high=None
    if len(x)>1:
        rng=np.random.default_rng(9142)
        means=np.concatenate([rng.choice(x,size=(min(250,draws-i),len(x))).mean(axis=1)
                              for i in range(0,draws,250)])
        low,high=np.quantile(means,[.025,.975])
    return dict(n=len(x),estimate=float(x.mean()),lower=low,upper=high)
