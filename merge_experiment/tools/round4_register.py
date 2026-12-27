"""Register the fourth-round confirmation inputs before opening their results."""

import argparse
from shutil import copyfile
from pathlib import Path

from merge_exp.cli import fingerprint, freeze, pinned_cvae, read_json, source_files, task_id, task_matrix, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--proxy-audit", type=Path, required=True)
    parser.add_argument("--development", type=Path, required=True)
    args = parser.parse_args()
    config_dir = Path(__file__).resolve().parents[1] / "configs"
    proxy_path = args.proxy_audit/"manifest.json"
    proxy = read_json(proxy_path)
    development_path = args.development/"manifest.json"
    development = read_json(development_path)
    if proxy["status"] != "complete" or any(development["stages"][stage]["status"] != "success"
                                          for stage in ("e2", "e3")):
        raise ValueError("development events and proxy holdout must finish before registration")
    profiles = (("e2","round4_e2.yaml"), ("e3","round4_old.yaml"), ("e3","round4_confirm.yaml"),
                ("e3","round4_det.yaml"), ("e3","round4_extended.yaml"))
    outputs = {}
    for stage, name in profiles:
        path = config_dir/name
        settings = freeze(path)
        if settings["round4_proxy"] != proxy["selection"]:
            raise ValueError(f"frozen proxy does not match audited decision in {name}")
        tasks = [(task_id(stage,t), t[1], t[2]) for t in task_matrix(stage,settings)]
        outputs[name] = dict(stage=stage, sha256=fingerprint(path), seeds=settings["seeds"],
                            event_seeds=settings.get("event_seeds"), deadline_ms=settings["deadline_ms"],
                            tasks=tasks, profile=settings, cvae_hash=pinned_cvae(settings)[1])
    args.out.mkdir(parents=True,exist_ok=False)
    project = config_dir.parent
    sources = source_files()
    recorded = {**sources, "run.ps1": fingerprint(project/"run.ps1"),
                "pyproject.toml": fingerprint(project/"pyproject.toml")}
    for name in ("round4_register.py","round4_proxy_audit.py","round4_same_state.py"):
        recorded[f"tools/{name}"] = fingerprint(project/"tools"/name)
    for name in outputs:
        recorded[f"configs/{name}"] = outputs[name]["sha256"]
    for name, digest in recorded.items():
        target = args.out/"source"/name
        target.parent.mkdir(parents=True,exist_ok=True)
        copyfile(project/name,target)
        if fingerprint(target) != digest:
            raise ValueError(f"changed file while archiving {name}")
    write_json(args.out/"manifest.json",dict(status="frozen_before_confirmation", records=outputs,
            source=sources, archived_files=recorded, primary="m2_c_o - p3", parallel="m2_g_o - p3",
            proxy_manifest_sha256=fingerprint(proxy_path),
            development_manifest_sha256=fingerprint(development_path),
            family_alpha=0.05, paired_inference="seed bootstrap, single-sided Bonferroni 3 metrics",
            safety=("ramp_collision","ramp_out_of_bounds","ramp_gap_violation","unchecked_first_steps","guard_minimum_risk")))
    print("Registered",sum(len(v["tasks"]) for v in outputs.values()),"tasks before confirmation.",flush=True)


if __name__ == "__main__":
    main()

