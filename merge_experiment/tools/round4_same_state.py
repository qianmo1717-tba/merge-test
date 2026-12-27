"""Same-state and deadline diagnostic for the fourth-round closed-loop profiles."""

import argparse
from pathlib import Path

import numpy as np

from merge_exp.cli import fingerprint, freeze, load_model, read_json, source_files, write_json
from merge_exp.driver import ObservableState, Road, Vehicle
from merge_exp.metrics import write_csv
from merge_exp.round4_control import Runtime, all_gaps, prefix_evidence
from merge_exp.round4_graph import windows
from merge_exp.round4_runs import cvae_predictor
from merge_exp.sim import Controller, initial_event, simulate


def static_check(states, settings, model):
    for index, state in enumerate(states):
        source, view, seed = state
        shared, stats = windows(view, settings["dt_sim"], settings["dt_control"], settings)
        pairs = all_gaps(view)
        plans = {}
        for arm in ("m2_g_o", "m2_c_o", "m2_g_f", "m2_c_f", "m2_g_n", "m2_c_n"):
            ctrl = Controller(settings, model, arm, seed, f"static:{source}")
            runtime = Runtime(arm)
            selected = runtime.choose(ctrl, view, shared, pairs, None)
            plans[arm] = (ctrl, runtime.config, selected)
        for w in (c for c in shared if c.shift_step >= round(1 / settings["dt_control"])):
            pair = pairs[(w.info.front_id, w.info.rear_id)]
            predictions = {}
            for arm, (ctrl, option, selected) in plans.items():
                pred = prefix_evidence(ctrl, view, pair, w.jerk[:round(1/ctrl.control)], option)
                if pred is None:
                    continue
                ev, rear, _, _, mass, bins, invalid = pred
                py = float(ctrl.beliefs.get(pair.rear.id) @ ev.p_y)
                mean = float(np.average(rear[0][:, -1], weights=mass)) if mass.sum() > 0 else None
                records = np.bincount(bins, weights=mass, minlength=3)
                predictions[arm] = py, mean
                yield dict(snapshot=source, snapshot_index=index, seed=seed, arm=arm,
                           score_candidate=w.info.candidate_id, front=w.info.front_id, rear=w.info.rear_id,
                           prior_y=py, rear_forecast_mean_s=mean, sampled_invalid_mass=invalid,
                           bin_masses=records.tolist(), natural_windows=stats["natural"],
                           conditional_windows=stats["conditional"],
                           selected=selected[1].info.candidate_id if selected else None,
                           selected_score=selected[0] if selected else None)
            for choice in ("o", "f", "n"):
                a, b = f"m2_g_{choice}", f"m2_c_{choice}"
                if a in predictions and b in predictions:
                    assert abs(predictions[a][0] - predictions[b][0]) < 1e-12


def timing_check(settings, model):
    scene = dict(name="deadline", main_rate=0, ramp_rate=0)
    for seed in (83101, 83102, 83103):
        for arm in ("p3","p1","m2_g_o","m2_c_o"):
            for enforcing in (False,True):
                out = simulate(dict(settings,enforce_deadline=enforcing), scene, seed, arm, model, "deadline")
                m = out["metrics"]
                yield dict(seed=seed, arm=arm, enforce_deadline=enforcing,
                    rejected_plans=sum(bool(r.get("deadline_rejected")) for r in out["decisions"]),
                    deadline_fallback=sum(r["reason"]=="round4_deadline" for r in out["decisions"]),
                    **{k:m[k] for k in ("ramp_merged","timeouts","end_to_end_p95_ms","control_deadline_ms",
                                        "guard_minimum_risk","unchecked_first_steps","ramp_out_of_bounds")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    settings = freeze(args.config)
    root = args.config.resolve().parents[1]
    models = root/"runs"/settings["baseline_run"]
    settings["runtime_cvae"] = cvae_predictor(root/"runs"/settings["cvae_run"]/"models/cvae.pt")
    settings["event_duration"] = 20
    gmm = load_model(models)
    road = Road(**settings["road"])
    out = args.out
    out.mkdir(parents=True, exist_ok=False)
    rows = read_json(args.baseline)
    views = []
    for row in rows:
        v = row["view"]
        view = ObservableState(v["tick"], road, Vehicle(**v["ego"]), tuple(Vehicle(**c) for c in v["main"]),
                               v["supply"], v["main_rate_estimate"], v["outlet_wait"])
        views.append((row["snapshot_id"],view,int(row["snapshot_id"].split("-")[1])))
    for kind in ("switch_gap","restart","branch_sensitive","natural_gap"):
        for seed in (83101,83102,83103):
            main, ego = initial_event(kind,seed,road)
            views.append((f"{kind}-{seed}",ObservableState(0,road,ego,tuple(main)),seed))
    audit = list(static_check(views, settings, gmm))
    deadline = list(timing_check(settings,gmm))
    write_csv(out/"same_state_response.csv", audit)
    write_csv(out/"deadline_ablation.csv", deadline)
    write_json(out/"manifest.json", dict(status="complete", snapshot_count=len(views), rows=len(audit),
               deadline_rows=len(deadline), config_sha256=fingerprint(args.config),
               baseline_sha256=fingerprint(args.baseline), source=source_files(),
               artifacts={file.name:fingerprint(file) for file in out.glob("*.csv")}))
    print(f"[same-state] {len(audit)} response rows, {len(deadline)} deadline pairs",flush=True)


if __name__ == "__main__":
    main()
