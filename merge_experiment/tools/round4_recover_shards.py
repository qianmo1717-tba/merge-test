"""Recover atomically published shards after a failed Windows manifest replace."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

import yaml

from merge_exp.cli import encode, fingerprint, read_json, source_files, task_id, task_matrix, write_json


def recover(path, stage):
    manifest_path=path/"manifest.json"
    data=read_json(manifest_path)
    settings=yaml.safe_load((path/"frozen_config.yaml").read_text(encoding="utf8"))
    if data["source_files"]!=source_files() or data["config_sha256"]!=fingerprint(path/"frozen_config.yaml"):
        raise ValueError("working tree or configuration changed")
    models=data["stages"]["calibrate"]
    for kind in ("model","cvae"):
        assert fingerprint(path/models[kind]["path"])==models[kind]["sha256"]
    pending, recovered, skipped=[],[],[]
    for task in task_matrix(stage,settings):
        scene,seed,arm,event=task
        key=task_id(stage,task)
        record=data["tasks"].get(key,{})
        if record.get("status")=="success":
            if fingerprint(path/record["path"])!=record["sha256"]:
                raise ValueError(f"invalid committed shard: {key}")
            skipped.append(key)
            continue
        file=path/"shards"/(key+".json.gz")
        if not file.exists():
            pending.append(key)
            continue
        with gzip.open(file,"rt",encoding="utf8") as stream:
            out=json.load(stream)
        model=models["model"]["sha256"]
        if arm.startswith("m2_c_"):
            model=hashlib.sha256(encode([model,models["cvae"]["sha256"]]).encode()).hexdigest()
        context=dict(scenario=scene["name"],seed=seed,strategy=arm)
        provenance=dict(**context,model_hash=model,input_hash=data["input_hash"])
        m=out["metrics"]
        arrivals=hashlib.sha256(encode(out["arrivals"]).encode()).hexdigest()
        vehicles=[v["vehicle_id"] for v in out["vehicles"]]
        crossings=[v["vehicle_id"] for v in out["crossings"]]
        if (out["provenance"]!=provenance or any(m[k]!=v for k,v in context.items()) or m["event"]!=event
                or arrivals!=out["arrival_sha256"] or not m["count_conserved"]
                or len(set(vehicles))!=len(vehicles) or len(set(crossings))!=len(crossings)
                or not set(crossings)<=set(vehicles) or not set(r["id"] for r in out["arrivals"])<=set(vehicles)
                or any(sum(row["counted"] and row["source"]==source for row in out["crossings"])!=m[count]
                       for source,count in (("M","main_count"),("R","ramp_count")))):
            raise ValueError(f"orphan shard provenance or conserved counts are inconsistent: {key}")
        digest=fingerprint(file)
        new=dict(status="success",sha256=digest,arrival_sha256=arrivals,model_hash=model,
                 input_hash=data["input_hash"],path=file.relative_to(path).as_posix(),elapsed_s=None,
                 archive_donor=None,recovered_after_manifest_failure=True)
        data["tasks"][key]=new
        recovered.append(dict(task_id=key,sha256=digest,arrivals=arrivals))
    audit=path/"manifest_recovery.json"
    if audit.exists():
        raise ValueError("recovery audit already exists")
    write_json(audit,dict(original_manifest_sha256=fingerprint(manifest_path),source=data["source_sha256"],
               prior_stage=data["stages"][stage],already_committed=len(skipped),
               recovered=recovered,pending=pending))
    write_json(manifest_path,data)
    print(f"{stage}: verified {len(skipped)} committed, recovered {len(recovered)} complete shards, "
          f"{len(pending)} remaining.",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    p.add_argument("--stage",choices=("e2","e3"),required=True)
    args=p.parse_args()
    recover(args.run,args.stage)
