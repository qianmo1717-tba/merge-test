"""Run staged experiments, commit verified shards and regenerate summaries."""

import argparse
import csv
import gzip
import hashlib
import importlib.metadata
import json
import math
import os
import pickle
import platform
import re
import sys
import tempfile
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, sleep

# Set these before importing numeric libraries, including in spawned workers.
for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[variable] = "1"

import numpy as np
import yaml

from .fixtures import verify
from .game import STRATEGIES
from .metrics import compare_seed, draw_e1, draw_e3, draw_showcase, e1_summary, interval, paired_summary, write_csv
from .offline import EVENTS, evaluate, fit, generate
from .round3 import ARMS
from .sim import arrivals, simulate

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"
STAGES = ("data", "calibrate", "e1", "e2", "e3")
PACKAGES = ("numpy", "scipy", "scikit-learn", "pandas", "matplotlib", "osqp",
            "PyYAML", "pytest", "threadpoolctl")


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_value(value):
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    if isinstance(value, np.generic):
        return json_value(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def encode(data):
    return json.dumps(json_value(data), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name + "-", delete=False) as stream:
        stream.write(data)
        tmp = Path(stream.name)
    try:
        for retry in range(7):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33) or retry == 6:
                    raise
                if retry == 0:
                    print(f"[write] Windows sharing conflict, retrying {path.name}", file=sys.stderr, flush=True)
                sleep(0.015 * 2 ** retry)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path, data):
    atomic(path, (encode(data) + "\n").encode("utf-8"))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def source_files():
    return {file.relative_to(ROOT).as_posix(): fingerprint(file)
            for file in sorted((ROOT / "src/merge_exp").glob("*.py"))}


def freeze(config):
    settings = yaml.safe_load(config.read_text(encoding="utf-8"))
    if settings.get("extends"):
        inherited = (config.resolve().parent / settings["extends"]).resolve()
        if not inherited.is_relative_to(ROOT):
            raise ValueError("the inherited configuration must be in the project")
        settings = dict(yaml.safe_load(inherited.read_text(encoding="utf-8")), **settings)
    if settings["name"] not in ("smoke", "pilot", "full", "round4-e1") and not re.fullmatch(
        r"(?:round[23]-(?:smoke|safety|e2|e3|dev|main|confirm|admission|proxy)|round4-(?:smoke|dev|e2|old|confirm|extended)|round5-(?:stop(?:-smoke)?|recovery(?:-dev)?)|round6-(?:smoke|alignment|recovery|interaction|confirm)|round[78]-(?:smoke|development|recovery|interaction|confirm))", settings["name"]
    ):
        raise ValueError("invalid run profile")
    if not math.isclose(settings["dt_control"] / settings["dt_sim"],
                        round(settings["dt_control"] / settings["dt_sim"])):
        raise ValueError("controller step must be a multiple of physical step")
    if len(set(settings["seeds"])) != len(settings["seeds"]):
        raise ValueError("duplicate seed")
    if settings["primary"] not in [scene["name"] for scene in settings["scenarios"]]:
        raise ValueError("primary scenario is missing")
    settings.setdefault("road", dict(ramp_start=300, ramp_end=550, section=800,
                                    outlet=900, reaction_time=0.8, brake=4))
    settings.setdefault("enforce_deadline", False)
    settings.setdefault("audit_candidates", False)
    settings.setdefault("trace_continuous", False)
    settings.setdefault("capacity_check", False)
    if settings["name"].startswith(("round2-", "round3-")):
        for flag in ("safety_guard", "branch_reforecast", "branch_holdout"):
            if not isinstance(settings.get(flag), bool):
                raise ValueError(f"{flag} must be an explicit boolean")
        if settings["branch_reforecast"] and not settings["safety_guard"]:
            raise ValueError("continuation reforecast experiments require the shared safety guard")
        if settings.get("proxy_policy") != "audited_proxy_offline":
            raise ValueError("unsupported second-round proxy policy")
        if not settings.get("baseline_run"):
            raise ValueError("second-round model provenance is required")
        if settings["branch_holdout"] and settings["branch_holdout_count"] < 1:
            raise ValueError("branch holdout must have a positive size")
    if settings["name"].startswith("round3-"):
        if not isinstance(settings.get("upstream_gap_search"), bool):
            raise ValueError("upstream_gap_search must be an explicit boolean")
        if settings.get("ramp_admission_limit") not in (1, 2):
            raise ValueError("ramp_admission_limit must be 1 or 2")
        if settings.get("branch_posterior_mode") not in ("branch", "frozen"):
            raise ValueError("unknown branch posterior mode")
        if settings.get("delay_proxy_mode") not in ("legacy", "chain", "calibrated"):
            raise ValueError("unknown delay proxy mode")
        for key in ("upstream_preview_s", "upstream_spacing_s", "upstream_reserve_m", "upstream_hold_s"):
            if settings.get(key, 0) <= 0:
                raise ValueError(f"{key} must be positive")
        if settings["upstream_spacing_s"] < settings["dt_sim"] or settings["upstream_preview_s"] < 4.5:
            raise ValueError("preview must cover the selected lane-change timings")
        if not settings.get("strategies") or not set(settings["strategies"]).issubset(ARMS):
            raise ValueError("unknown round-three strategy IDs")
    if settings["name"] == "round4-e1":
        if not settings.get("baseline_run"):
            raise ValueError("round-four E1 needs pinned baseline identity")
        training_seeds = settings.get("cvae_seeds", [])
        if not training_seeds or len(set(training_seeds)) != len(training_seeds):
            raise ValueError("round-four E1 needs distinct CVAE training seeds")
        if settings.get("cvae_epochs", 0) < 1:
            raise ValueError("CVAE epochs must be positive")
    if settings.get("round4_profile"):
        from .round4_control import ARMS as round4_arms

        approved = set(ARMS) | set(round4_arms) | set(STRATEGIES)
        if settings.get("round8_recovery"):
            from .round8 import ARMS as round8_arms

            approved.update(round8_arms)
            if not set(settings["strategies"]).issubset(set(round8_arms)|{"p3"}):
                raise ValueError("unexpected round-eight recovery arms")
            if not settings.get("round7_continued_arrivals") or settings["deadline_ms"]!=200 or not settings["enforce_deadline"]:
                raise ValueError("round eight requires continuous arrivals and the 200 ms whole-cycle deadline")
            if settings["name"]=="round8-recovery" and (settings["seeds"]!=list(range(91101,91111)) or
                    tuple(settings["strategies"])!=round8_arms):
                raise ValueError("unexpected round-eight independent matrix")
        if settings.get("round7_recovery"):
            from .round7 import ARMS as round7_arms

            approved.update(round7_arms)
            if not settings.get("round7_continued_arrivals") or not settings["enforce_deadline"] or settings["deadline_ms"] != 200:
                raise ValueError("round-seven recovery requires continuous arrivals and the 200 ms cutoff")
            if settings["name"] == "round7-recovery" and (settings["seeds"] != list(range(89101, 89111)) or
                    tuple(settings["strategies"]) != round7_arms):
                raise ValueError("unexpected round-seven independent recovery matrix")
        if settings.get("round6_recovery"):
            from .round6 import ARMS as round6_arms

            approved.update(round6_arms)
            if settings["name"] == "round6-recovery" and (
                    settings["seeds"] != list(range(87101, 87111)) or tuple(settings["strategies"]) != round6_arms
                    or {s["name"] for s in settings["scenarios"]} != {"near_high", "low_high"}):
                raise ValueError("unexpected round-six recovery matrix")
            if not settings["enforce_deadline"] or settings["deadline_ms"] != 200:
                raise ValueError("round-six closed-loop profiles require the 200 ms cutoff")
        if settings.get("round5_recovery"):
            from .round5_recovery import ARMS as recovery_arms

            approved.update(recovery_arms)
            if not (set(settings["strategies"]) | set(settings["e2_arms"])) <= set(recovery_arms):
                raise ValueError("invalid recovery factorial arm")
            if settings["name"]=="round5-recovery" and settings["seeds"]!=list(range(85101,85111)):
                raise ValueError("unexpected independent recovery cohort")
        if settings.get("round5_stop"):
            from .round5_stop import ARMS as stop_arms

            approved.update(stop_arms)
            selected = settings["round5_stop_seeds"]
            if not selected or len(selected) != len(set(selected)) or not set(selected) <= set(range(21301, 21331)):
                raise ValueError("invalid fifth-round short-ramp seeds")
            if not set(settings["e2_arms"]) <= set(stop_arms):
                raise ValueError("invalid fifth-round parking arm")
            if not settings["enforce_deadline"] or settings.get("deadline_ms") != 200:
                raise ValueError("round-five parking requires a 200 ms formal control cutoff")
        if not set(settings["strategies"]) <= approved or not set(settings.get("e2_arms", [])) <= approved:
            raise ValueError("unknown round-four strategy")
        if settings["ramp_admission_limit"] != 1 or not settings["safety_guard"]:
            raise ValueError("round-four closed-loop profiles require A1 and the shared safety guard")
        if settings["round4_proxy"] not in ("legacy", "id_chain", "id_calibrated"):
            raise ValueError("unknown round-four mainline proxy")
        if min(settings[k] for k in ("graph_horizon", "graph_stride", "graph_width",
                                     "graph_candidates", "graph_scored", "graph_retry_s")) <= 0:
            raise ValueError("invalid graph budget")
    return settings


def baseline_artifacts(settings):
    ident = settings.get("baseline_run")
    if not ident:
        return None
    if not re.fullmatch(r"full-[A-Za-z0-9]+", ident):
        raise ValueError("invalid pinned baseline name")
    base = RUNS / ident
    data = read_json(base / "manifest.json")
    entry = data["stages"]["calibrate"]["model"]
    if fingerprint(base / entry["path"]) != entry["sha256"]:
        raise ValueError("pinned model failed its checksum")
    return base, data


def pinned_cvae(settings):
    donor = settings.get("cvae_run")
    if donor is None:
        return None
    if not re.fullmatch(r"round4-e1-[A-Za-z0-9_-]+", donor):
        raise ValueError("invalid CVAE model run ID")
    parent = RUNS / donor
    record = read_json(parent / "manifest.json")["stages"]["e1"]
    if record["status"] != "success":
        raise ValueError("the pinned CVAE deployment stage was unsuccessful")
    expected = record["models/cvae.pt"]
    path = parent / expected["path"]
    if fingerprint(path) != expected["sha256"]:
        raise ValueError("pinned CVAE checkpoint failed verification")
    return path, expected["sha256"]


def get_run(settings, resume, ident):
    frozen = yaml.safe_dump(settings, allow_unicode=True, sort_keys=True).encode("utf-8")
    config_hash = hashlib.sha256(frozen).hexdigest()
    code = source_files()
    code_hash = hashlib.sha256(encode(code).encode()).hexdigest()
    packages = (*PACKAGES, "torch") if settings["name"] == "round4-e1" or settings.get("cvae_run") else PACKAGES
    env = {name: importlib.metadata.version(name) for name in packages}
    pinned = baseline_artifacts(settings)
    metadata = {"profile": config_hash, "code": code_hash, "packages": env,
                "python": platform.python_version()}
    if pinned:
        metadata["baseline_id"] = pinned[1]["run_id"]
        metadata["baseline_config"] = pinned[1]["config_sha256"]
        metadata["baseline_model"] = pinned[1]["stages"]["calibrate"]["model"]["sha256"]
        if settings["name"] == "round4-e1":
            metadata["baseline_datasets"] = {}
            for label in ("train", "validation", "test_same", "test_independent"):
                split = pinned[1]["stages"]["data"][label]
                actual = fingerprint(pinned[0] / split["path"])
                if actual != split["sha256"]:
                    raise ValueError(f"pinned dataset checksum mismatch: {label}")
                metadata["baseline_datasets"][label] = actual
    if fixed := pinned_cvae(settings):
        metadata["cvae_sha256"] = fixed[1]
    if settings.get("round8_recovery"):
        gate_names={"round8-recovery":"round8-window-audit/gate_window.json",
                    "round8-interaction":"round8-review/gate_recovery.json",
                    "round8-confirm":"round8-review/gate_recovery.json"}
        if name:=gate_names.get(settings["name"]):
            gate=RUNS/name
            if not gate.is_file() or read_json(gate).get("passed") is not True:
                raise ValueError(f"{settings['name']} requires the passed gate at {gate}")
            metadata["round8_gate_sha256"]=fingerprint(gate)
    if settings.get("round7_recovery"):
        gate_names = {"round7-recovery": "round7-development/gate_development.json",
                      "round7-interaction": "round7-review/gate_recovery.json",
                      "round7-confirm": "round7-review/gate_recovery.json"}
        if name := gate_names.get(settings["name"]):
            path = RUNS / name
            if not path.is_file() or read_json(path).get("passed") is not True:
                raise ValueError(f"{settings['name']} requires the passed gate at {path}")
            metadata["round7_gate_sha256"] = fingerprint(path)
    if settings.get("round6_recovery"):
        from .round6 import require_gate

        gate = require_gate(RUNS, settings["name"])
        if gate:
            metadata["round6_gate_sha256"] = fingerprint(gate)
    if settings.get("round5_recovery") or settings.get("round6_recovery"):
        gate_path = RUNS / settings["round5_stop_gate"] / "gate_stop.json"
        if read_json(gate_path).get("passed") is not True:
            raise ValueError("the preceding sampled parking gate has not passed")
        metadata["parking_gate_sha256"] = fingerprint(gate_path)
    if settings.get("round5_stop"):
        from .round5_stop import FROZEN_REFERENCE

        metadata["parking_reference_sha256"] = fingerprint(ROOT / FROZEN_REFERENCE)
    if settings["name"].startswith("round3-"):
        metadata["round2_manifest"] = fingerprint(RUNS / "round2-e3-formal/manifest.json")
        metadata["exact_round2_source"] = fingerprint(RUNS / "round3-t0/manifest.json")
    input_hash = hashlib.sha256(encode(metadata).encode()).hexdigest()
    run_name = ident or f"{settings['name']}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}"
    if not run_name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("invalid run id")
    if resume and not ident:
        for path in sorted(RUNS.glob(settings["name"] + "-*"), reverse=True):
            if not (path / "manifest.json").exists():
                continue
            data = read_json(path / "manifest.json")
            if data["input_hash"] == input_hash:
                return path, data
    path = RUNS / run_name
    if (path / "manifest.json").exists():
        manifest = read_json(path / "manifest.json")
        if manifest["input_hash"] != input_hash:
            raise ValueError("selected run has different source, inputs, configuration or environment")
        if not resume:
            raise ValueError("use --resume for an existing run")
        return path, manifest
    path.mkdir(parents=True, exist_ok=False)
    atomic(path / "frozen_config.yaml", frozen)
    lock = "".join(f"{package}=={version}\n" for package, version in env.items())
    atomic(path / "requirements-lock.txt", lock.encode("ascii"))
    manifest = dict(run_id=run_name, status="running", config_sha256=config_hash,
                    source_sha256=code_hash, source_files=code, input_hash=input_hash,
                    environment=dict(python=sys.version, platform=platform.platform(), packages=env),
                    seeds=settings["seeds"], stages={name: {"status": "not_run"} for name in STAGES},
                    tasks={})
    if pinned:
        manifest["pinned_baseline"] = metadata
    write_json(path / "manifest.json", manifest)
    return path, manifest


def stage_data(path, s):
    pinned = baseline_artifacts(s)
    if pinned:
        base, prior = pinned
        out = {}
        for label in ("train", "validation", "test_same", "test_independent"):
            item = prior["stages"]["data"][label]
            if fingerprint(base / item["path"]) != item["sha256"]:
                raise ValueError(f"pinned dataset checksum mismatch: {label}")
            out[label] = dict(retained=item["retained"], k=item["k"], y=item["y"],
                              baseline_path=(base / item["path"]).relative_to(ROOT).as_posix(),
                              baseline_sha256=item["sha256"])
        return out
    files = {}
    for idx, (label, count) in enumerate((
        ("train", s["train"]), ("validation", s["validation"]),
        ("test_same", s["test"]), ("test_independent", s["test"]),
    )):
        data = generate(count, s["data_seed"] + idx, s["dt_sim"], label == "test_independent")
        target = path / "data" / f"{label}.npz"
        target.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryFile() as stream:
            np.savez_compressed(stream, **data)
            stream.seek(0)
            atomic(target, stream.read())
        files[label] = dict(path=target.relative_to(path).as_posix(),
                            sha256=fingerprint(target), retained=len(data["action"]),
                            requested=count, k=int((data["action"] == 0).sum()),
                            y=int((data["action"] == 1).sum()))
    return files


def dataset(path, name):
    with np.load(path / "data" / (name + ".npz"), allow_pickle=False) as material:
        return dict(material.items())


def calibrate(path, s):
    pinned = baseline_artifacts(s)
    if pinned:
        base, prior = pinned
        for filename in ("calibrated.pkl", "parameters.json", "calibration.json"):
            relative = Path("models", filename)
            atomic(path / relative, (base / relative).read_bytes())
        target = path / "models/calibrated.pkl"
        info = dict(model=dict(path=target.relative_to(path).as_posix(), sha256=fingerprint(target)),
                    calibration=prior["stages"]["calibrate"]["calibration"],
                    pinned_run=prior["run_id"])
        if fixed := pinned_cvae(s):
            checkpoint = path / "models/cvae.pt"
            atomic(checkpoint, fixed[0].read_bytes())
            info["cvae"] = dict(path="models/cvae.pt", sha256=fixed[1], source=s["cvae_run"])
        return info
    models, diagnostics = fit(dataset(path, "train"), dataset(path, "validation"),
                              s["max_components"], s["dt_sim"], s["data_seed"])
    target = path / "models" / "calibrated.pkl"
    atomic(target, pickle.dumps(models))
    model_human = []
    for mixture in models.gmm:
        model_human.append(dict(center=mixture.center.tolist(), scale=mixture.scale.tolist(),
                                weights=mixture.model.weights_.tolist(),
                                means=mixture.model.means_.tolist(),
                                covariances=mixture.model.covariances_.tolist()))
    write_json(path / "models" / "parameters.json", dict(
        beta=models.beta, fixed_angle=models.fixed_angle, sigma_z=models.sigma, gmm=model_human,
        logit_coef=models.logit[-1].coef_.tolist(), logit_intercept=models.logit[-1].intercept_.tolist(),
        logit_center=models.logit[0].mean_.tolist(), logit_scale=models.logit[0].scale_.tolist(),
    ))
    write_json(path / "models" / "calibration.json", diagnostics)
    return dict(model=dict(path=target.relative_to(path).as_posix(), sha256=fingerprint(target)),
                calibration=diagnostics)


def load_model(path):
    with (path / "models/calibrated.pkl").open("rb") as stream:
        return pickle.load(stream)


def stage_e1(path, s, model):
    if s.get("round4_profile"):
        from .round4_runs import reuse_e1

        return reuse_e1(path, s, RUNS)
    if s["name"] == "round4-e1":
        from .round4_e1 import run as compare_response_models

        return compare_response_models(path, s, model, RUNS / s["baseline_run"])
    records, traces = [], []
    for index, label in enumerate(("same", "independent")):
        source = RUNS / s["baseline_run"] if s.get("baseline_run") else path
        held_out = dataset(source, "test_" + label)
        if s.get("baseline_run") and s["name"] in ("round2-smoke", "round3-smoke"):
            held_out = {key: value[:s["test"]] for key, value in held_out.items()}
        rows, series = evaluate(held_out, model, s["dt_sim"], label,
                                s["angle_step"], s["data_seed"] + 70 + index)
        records.extend(rows)
        traces.extend(series)
    write_csv(path / "e1_predictions.csv", records)
    write_csv(path / "e1_trajectories.csv", traces)
    summary = e1_summary(records)
    write_csv(path / "e1_summary.csv", summary)
    draw_e1(records, traces, model, path / "figures")
    return {"summary": summary}


def task_matrix(stage, s):
    if stage == "e2":
        if s.get("round5_recovery") or s.get("round6_recovery"):
            from .round5_recovery import event_tasks

            yield from event_tasks(s)
            return
        if s.get("round5_stop"):
            from .round5_stop import events

            yield from events(s)
            return
        if s.get("round4_profile"):
            from .round4_runs import events

            yield from events(s)
            return
        for i, event in enumerate(EVENTS):
            scene = dict(name=event, main_rate=0, ramp_rate=0)
            for seed in range(s["e2_seed"] + 100 * i, s["e2_seed"] + 100 * i + s["e2_per_case"]):
                for strategy in ("two_stage", "single_stage"):
                    yield scene, seed, strategy, event
        if s.get("branch_holdout"):
            scene = dict(name="branch_sensitive", main_rate=0, ramp_rate=0)
            for seed in range(s["branch_holdout_seed"], s["branch_holdout_seed"] + s["branch_holdout_count"]):
                for strategy in ("two_stage", "single_stage"):
                    yield scene, seed, strategy, scene["name"]
    if stage == "e3":
        scenes = (sorted(s["scenarios"], key=lambda q: q["name"] != s["primary"])
                  if s["name"].startswith(("round3-", "round4-", "round5-")) else s["scenarios"])
        for scene in scenes:
            for seed in s["seeds"]:
                for strategy in s.get("strategies", STRATEGIES):
                    yield scene, seed, strategy, None
                if scene["name"] == s["primary"] and seed in s.get("frozen_ablation_seeds", ()):
                    yield scene, seed, "p1_frozen", None


def task_id(stage, task):
    scene, seed, strategy, _ = task
    return f"{stage}-{scene['name']}-{seed}-{strategy}"


def run_task(path, settings, model, task, stage, input_hash, model_hash):
    start = perf_counter()
    target = path / "shards" / (task_id(stage, task) + ".json.gz")
    scene, seed, strategy, event = task
    try:
        donor = None
        if (settings.get("reuse_nonprimary_round2") and scene["name"] != settings["primary"]
                and strategy in ("p0", "p3") and 20001 <= seed <= 20030 and not event):
            out, donor = from_round2(settings, scene, seed, strategy, model_hash)
        else:
            if settings.get("round4_proxy_by_arm"):
                settings = dict(settings, round4_proxy=settings["round4_proxy_by_arm"].get(
                                strategy, settings["round4_proxy"]))
            if strategy.startswith("m2_c_"):
                from .round4_runs import cvae_predictor

                settings = dict(settings, runtime_cvae=cvae_predictor(path / "models/cvae.pt"))
            if settings.get("round7_continued_arrivals") and not event:
                end = settings["warmup"] + settings["count_time"] + settings["followup"]
                out = simulate(settings, scene, seed, strategy, model, arrival_table=arrivals(scene, seed, end))
            else:
                out = simulate(settings, scene, seed, strategy, model, event)
        out["provenance"] = {"input_hash": input_hash, "model_hash": model_hash,
                             "scenario": scene["name"], "seed": seed, "strategy": strategy}
        if donor:
            out["provenance"]["archive_donor"] = donor
        out["arrival_sha256"] = hashlib.sha256(encode(out["arrivals"]).encode()).hexdigest()
        atomic(target, gzip.compress(encode(out).encode("utf-8"), compresslevel=4, mtime=0))
        return dict(status="success", sha256=fingerprint(target), arrival_sha256=out["arrival_sha256"],
                    input_hash=input_hash, model_hash=model_hash, path=target.relative_to(path).as_posix(),
                    elapsed_s=perf_counter() - start, archive_donor=donor)
    except Exception:
        message = traceback.format_exc()
        atomic(path / "errors" / (task_id(stage, task) + ".log"), message.encode("utf-8"))
        return dict(status="failed", error=message.splitlines()[-1], elapsed_s=perf_counter() - start)


def from_round2(settings, scene, seed, strategy, model_hash):
    from .round3 import add_archive_metrics

    source = RUNS / "round2-e3-formal"
    old = yaml.safe_load((source / "frozen_config.yaml").read_text(encoding="utf8"))
    keys = ("dt_sim", "dt_control", "warmup", "count_time", "followup", "angle_step", "road",
            "wait_recheck_s", "samples_per_response", "safety_guard", "branch_reforecast", "enforce_deadline")
    if (any(settings[k] != old[k] for k in keys) or scene not in old["scenarios"]
            or settings["delay_proxy_mode"] != "legacy" or settings["branch_posterior_mode"] != "branch"):
        raise ValueError("nonprimary reuse requires identical second-round control and traffic settings")
    controller = ARMS[strategy][0]
    key = f"e3-{scene['name']}-{seed}-{controller}"
    refs = read_json(source / "manifest.json")["tasks"][key]
    if refs["status"] != "success" or refs["model_hash"] != model_hash or fingerprint(source / refs["path"]) != refs["sha256"]:
        raise ValueError(f"invalid archived donor {key}")
    out = open_shard(source, refs)
    add_archive_metrics(out, settings)
    out["metrics"]["strategy"] = strategy
    return out, {"run_id": source.name, "task_id": key, "sha256": refs["sha256"]}


def valid_task(path, record, model_hash, input_hash):
    if record.get("status") != "success" or record["model_hash"] != model_hash:
        return False
    target = path / record["path"]
    return record["input_hash"] == input_hash and target.is_file() and fingerprint(target) == record["sha256"]


def stage_batch(path, s, model, stage, manifest):
    matrix = list(task_matrix(stage, s))
    records = manifest["tasks"]
    calibration = manifest["stages"]["calibrate"]

    def active_hash(task):
        if task[2].startswith("m2_c_"):
            return hashlib.sha256(encode([calibration["model"]["sha256"],
                   calibration["cvae"]["sha256"]]).encode()).hexdigest()
        return calibration["model"]["sha256"]

    pending = []
    for task in matrix:
        name = task_id(stage, task)
        if not valid_task(path, records.get(name, {}), active_hash(task), manifest["input_hash"]):
            records[name] = {"status": "not_run"}
            pending.append(task)
    write_json(path / "manifest.json", manifest)
    stats = dict(planned=len(matrix), reused=len(matrix) - len(pending), failed=0,
                 success=len(matrix) - len(pending))
    print(f"[{stage}] planned={len(matrix)} pending={len(pending)} reused={stats['reused']}", flush=True)

    def collect(name, result):
        records[name] = result
        stats["failed" if result["status"] == "failed" else "success"] += 1
        done = stats["failed"] + stats["success"]
        if done % 10 == 0 or result["status"] == "failed" or done == len(matrix):
            write_json(path / "manifest.json", manifest)
            print(f"[{stage}] {done}/{len(matrix)} successful={stats['success']} failed={stats['failed']}", flush=True)

    args = (stage, manifest["input_hash"])
    if pending and s["workers"] > 1:
        with ProcessPoolExecutor(max_workers=s["workers"]) as pool:
            futures = {pool.submit(run_task, path, s, model, task, *args, active_hash(task)): task_id(stage, task)
                       for task in pending}
            for future in as_completed(futures):
                collect(futures[future], future.result())
    else:
        for task in pending:
            collect(task_id(stage, task), run_task(path, s, model, task, *args, active_hash(task)))
    write_json(path / "manifest.json", manifest)
    return stats


def open_shard(path, record):
    with gzip.open(path / record["path"], "rt", encoding="utf-8") as stream:
        return json.load(stream)


def stage_fixture(path, s, model):
    fixtures = verify()
    checks = {}
    for event in ("showcase", "front_brake", "no_yield", "short_ramp"):
        scene = dict(name="fixture_" + event, main_rate=0, ramp_rate=0)
        out = simulate(s, scene, 701, "two_stage", model, event)
        events = out["decisions"]
        reasons = [r["reason"] for r in events if r["executed"]]
        passed = bool(not out["metrics"]["ramp_collision"] and not out["metrics"]["ramp_out_of_bounds"])
        if event == "showcase":
            expected = ("observation_start", "posterior_update", "merge", "merged")
            cursor = 0
            for reason in reasons:
                if cursor < len(expected) and reason == expected[cursor]:
                    cursor += 1
            passed &= cursor == len(expected) and any(row["vehicle_id"] == "E" for row in out["crossings"])
            draw_showcase(out, path / "figures")
        checks[event] = dict(passed=passed, metrics=out["metrics"], reasons=list(dict.fromkeys(reasons)))
        atomic(path / "shards" / f"e0-{event}.json.gz", gzip.compress(encode(out).encode("utf-8"), mtime=0))
    fixtures["simulation_checks"] = checks
    fixtures["passed"] &= all(check["passed"] for check in checks.values())
    write_json(path / "fixtures.json", fixtures)
    return fixtures["passed"]


def discharge_check(path, settings):
    profile = dict(settings, warmup=120, count_time=600, followup=60)
    rows = []
    for supply in (None, 1200):
        for seed in settings["seeds"][:3]:
            scene = dict(name="capacity", main_rate=2400, ramp_rate=0, svo="high", supply=supply)
            out = simulate(profile, scene, seed, "deterministic", None)
            exits = sum(row["exited"] is not None and 120 <= row["exited"] < 720 for row in out["vehicles"])
            m = out["metrics"]
            rows.append(dict(commanded_supply=supply, seed=seed, section_flow=m["total_flow"],
                             outlet_flow=exits * 6, main_max_queue=m["main_max_queue"],
                             main_censored=m["main_censored"], collisions=m["collision"]))
    write_csv(path / "capacity_validation.csv", rows)
    return rows


def running_stage_ok(path, data):
    if data.get("status") != "success":
        return False
    file_records = [item for item in data.values() if isinstance(item, dict) and "sha256" in item]
    return all((path / item["path"]).is_file() and fingerprint(path / item["path"]) == item["sha256"]
               for item in file_records)


def run(args):
    settings = freeze(Path(args.config))
    if settings.get("round5_stop") and args.stage not in ("data", "calibrate", "e2"):
        raise ValueError("round-five parking profile supports data, calibrate or e2")
    if settings["name"] == "round4-e1" and args.stage not in ("data", "calibrate", "e1"):
        raise ValueError("the round-four E1 profile supports data, calibrate or e1")
    stages = STAGES if args.stage == "all" else (args.stage,)
    path, manifest = get_run(settings, args.resume, args.run_id)
    print(f"Run directory: {path}", flush=True)
    (path / "figures").mkdir(exist_ok=True)
    (path / "events").mkdir(exist_ok=True)
    if not (path / "fixtures.json").is_file():
        write_json(path / "fixtures.json", verify())
    if not verify()["passed"]:
        raise RuntimeError("numeric fixtures failed")
    model = None
    stages_required = STAGES[:STAGES.index(stages[-1]) + 1]
    for stage in stages_required:
        old = manifest["stages"][stage]
        if stage in ("e1", "e2") and stage not in stages and not args.resume:
            continue
        if stage not in stages and stage not in ("data", "calibrate"):
            continue
        if stage in ("data", "calibrate", "e1") and running_stage_ok(path, old):
            continue
        before = perf_counter()
        manifest["stages"][stage] = {"status": "running"}
        write_json(path / "manifest.json", manifest)
        print(f"[{stage}] started", flush=True)
        try:
            if stage == "data":
                details = stage_data(path, settings)
                if settings["capacity_check"]:
                    manifest["capacity_validation"] = discharge_check(path, settings)
            elif stage == "calibrate":
                details = calibrate(path, settings)
                model = load_model(path)
                if not settings.get("baseline_run") or settings["name"] in ("round2-smoke", "round3-smoke", "round4-smoke"):
                    manifest["e0_passed"] = stage_fixture(path, settings, model)
            else:
                if model is None:
                    model = load_model(path)
                details = (stage_e1(path, settings, model) if stage == "e1"
                           else stage_batch(path, settings, model, stage, manifest))
            status = "failed" if details.get("failed") else "success"
            manifest["stages"][stage] = dict(status=status, elapsed_s=perf_counter() - before, **details)
            print(f"[{stage}] {status} ({perf_counter() - before:.1f}s)", flush=True)
        except Exception as error:
            manifest["stages"][stage] = dict(status="failed", error=str(error), elapsed_s=perf_counter() - before)
            manifest["status"] = "failed"
            write_json(path / "manifest.json", manifest)
            raise
        write_json(path / "manifest.json", manifest)
    statuses = {r["status"] for r in manifest["stages"].values()}
    manifest["status"] = ("failed" if "failed" in statuses or manifest.get("e0_passed") is False
                          else "complete" if statuses == {"success"}
                          else "partial")
    write_json(path / "manifest.json", manifest)
    report(path)
    return int(manifest["status"] == "failed")


def event_outputs(path, manifest, settings):
    metrics, pairs, e2_pairs = [], [], []
    all_tasks = {key: item for key, item in manifest["tasks"].items() if item["status"] == "success"}
    with (path / "events/vehicles.csv").open("w", encoding="utf-8", newline="") as vh, (
        path / "events/crossings.csv"
    ).open("w", encoding="utf-8", newline="") as ch, (
        path / "events/decision_events.jsonl"
    ).open("w", encoding="utf-8") as dh, (path / "events/hazards.csv").open("w", encoding="utf-8", newline="") as hh:
        vh_writer, ch_writer, hh_writer = (csv.writer(h) for h in (vh, ch, hh))
        vehicle_keys = ("vehicle_id", "source", "scheduled", "admitted", "merge_start", "merged", "crossing", "exited")
        if settings["name"].startswith(("round3-", "round4-", "round5-", "round6-")):
            vehicle_keys += ("head_since", "head_window_s", "first_terminal_stop", "terminal_stop_window_s",
                             "terminal_stop_longest_s", "upstream_stop_window_s")
        crossing_keys = ("vehicle_id", "source", "time", "counted")
        hazard_keys = ("time", "type", "vehicle_ids", "ramp_related")
        for writer, keys in ((vh_writer, vehicle_keys), (ch_writer, crossing_keys), (hh_writer, hazard_keys)):
            writer.writerow(("task_id", *keys))
        current_group, group = None, {}

        def compare_group(outputs):
            if not outputs:
                return
            baseline_key = next((name for name in ("deterministic", "p3", "p0") if name in outputs), None)
            if baseline_key:
                b = outputs[baseline_key]
                for order, out in outputs.items():
                    if order != baseline_key:
                        assert out["arrival_sha256"] == b["arrival_sha256"]
                        pairs.append(compare_seed(out, b, settings))
            elif "two_stage" in outputs and "single_stage" in outputs and outputs["two_stage"]["metrics"]["event"]:
                a, b = [outputs[strategy]["metrics"] for strategy in ("two_stage", "single_stage")]
                row = dict(scenario=a["scenario"], seed=a["seed"])
                for key in ("merge_rate", "merge_wait", "switch_rate", "false_accept_fraction",
                            "safety_disposals", "ramp_collision", "planning_p95_ms"):
                    row[key] = a[key] - b[key] if a[key] is not None and b[key] is not None else None
                e2_pairs.append(row)

        fixtures = {p.stem.removesuffix(".json"): {"path": p.relative_to(path).as_posix()}
                    for p in (path / "shards").glob("e0-*.json.gz")}
        for ident, rec in sorted((all_tasks | fixtures).items()):
            out = open_shard(path, rec)
            m = out["metrics"]
            metrics.append(dict(task_id=ident, **m))
            key = ident.rsplit("-", 1)[0]
            if key != current_group:
                compare_group(group)
                current_group, group = key, {}
            if ident.startswith(("e2-", "e3-")):
                group[m["strategy"]] = out
            for writer, source, keys in ((vh_writer, "vehicles", vehicle_keys),
                                         (ch_writer, "crossings", crossing_keys),
                                         (hh_writer, "hazards", hazard_keys)):
                writer.writerows((ident, *(row.get(k) for k in keys)) for row in out[source])
            for row in out["decisions"]:
                dh.write(encode(dict(task_id=ident, **row)) + "\n")
            if "showcase" in ident:
                write_csv(path / "events/fixture_trace.csv", out["trace"])
        compare_group(group)
    write_csv(path / "seed_metrics.csv", metrics)
    write_csv(path / "paired_seeds.csv", pairs)
    write_csv(path / "e2_paired_events.csv", e2_pairs)
    e2 = []
    random = np.random.default_rng(settings["bootstrap_seed"] + 1)
    for case in sorted({row["scenario"] for row in e2_pairs}):
        matched = [row for row in e2_pairs if row["scenario"] == case]
        for key in matched[0]:
            if key not in ("scenario", "seed"):
                e2.append(dict(scenario=case, metric=key, **interval(
                    [row[key] for row in matched], random, settings["bootstrap_draws"],
                )))
    write_csv(path / "e2_summary.csv", e2)
    ps = paired_summary(pairs, settings)
    write_csv(path / "paired_summary.csv", ps)
    draw_e3(ps, path / "figures")
    return metrics, ps


def report(path):
    from .report import write_report

    manifest = read_json(path / "manifest.json")
    settings = yaml.safe_load((path / "frozen_config.yaml").read_text(encoding="utf-8"))
    (path / "events").mkdir(exist_ok=True)
    metrics, pairs = event_outputs(path, manifest, settings)
    if settings["name"] == "round4-e1":
        from .round4_e1 import write_report as write_e1_report

        write_e1_report(path, manifest)
    elif settings.get("round5_recovery") or settings.get("round6_recovery"):
        from .round5_recovery import summarize

        summarize(path, settings, manifest, metrics, pairs)
    elif settings.get("round5_stop"):
        from .round5_stop import summarize

        summarize(path, settings, manifest, metrics, pairs)
    elif settings.get("round4_profile"):
        from .round4_runs import summarize

        summarize(path, settings, manifest, metrics, pairs)
    elif settings["name"].startswith("round3-"):
        from .round3 import summarize

        summarize(path, settings, manifest, metrics, pairs)
    else:
        write_report(path, settings, manifest, metrics, pairs)
    if settings.get("baseline_run") and not settings["name"].startswith(("round3-", "round4-", "round5-", "round6-")):
        from .round2 import summarize

        summarize(path, settings, manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    case = commands.add_parser("verify-case")
    case.add_argument("--output", type=Path)
    execute = commands.add_parser("run")
    execute.add_argument("--config", required=True)
    execute.add_argument("--stage", default="all", choices=(*STAGES, "all"))
    execute.add_argument("--resume", action="store_true")
    execute.add_argument("--run-id")
    summary = commands.add_parser("report")
    summary.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "verify-case":
        fixtures = verify()
        if args.output:
            write_json(args.output, fixtures)
        print(json.dumps(fixtures, indent=2))
        return int(not fixtures["passed"])
    if args.command == "report":
        report(args.run_dir)
        return 0
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
