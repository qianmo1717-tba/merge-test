"""Round-four staged experiment definitions and reproducible summaries."""

from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

import numpy as np

from .metrics import interval, write_csv
from .offline import EVENTS

NEW_EVENTS = ("natural_gap", "rear_y_blocked", "switch_gap", "gap_loss", "restart",
              "branch_sensitive", "deadline", "outlet_blocked")
SAFETY = ("ramp_collision", "ramp_out_of_bounds", "ramp_gap_violation",
          "guard_minimum_risk", "unchecked_first_steps")
EFFECTS = {
    "W1−P1": {"w1": 1, "p1": -1}, "W2−W1": {"w2": 1, "w1": -1},
    "M2−M1": {"m2_g_o": 1, "m1": -1}, "C−G（在线）": {"m2_c_o": 1, "m2_g_o": -1},
    "C−G（固定）": {"m2_c_f": 1, "m2_g_f": -1}, "在线−固定（GMM）": {"m2_g_o": 1, "m2_g_f": -1},
    "在线−固定（CVAE）": {"m2_c_o": 1, "m2_c_f": -1},
    "交互项": {"m2_c_o": 1, "m2_c_f": -1, "m2_g_o": -1, "m2_g_f": 1},
    "在线−Logit（GMM）": {"m2_g_o": 1, "m2_g_n": -1},
    "在线−Logit（CVAE）": {"m2_c_o": 1, "m2_c_n": -1},
    "概率−确定性": {"m2_g_o": 1, "m2_det": -1},
}


@lru_cache(maxsize=2)
def cvae_predictor(path):
    import torch

    from .cvae import ResidualPredictor

    torch.set_num_threads(1)
    return ResidualPredictor.load(path)


def reuse_e1(path, settings, runs):
    from .cli import atomic, fingerprint, read_json

    base = runs / settings["cvae_run"]
    donor = read_json(base / "manifest.json")["stages"]["e1"]
    out = {}
    for label, item in donor.items():
        if not isinstance(item, dict) or "sha256" not in item or label.startswith("models/"):
            continue
        source = base / item["path"]
        if fingerprint(source) != item["sha256"]:
            raise ValueError(f"invalid E1 reference {source.name}")
        atomic(path / item["path"], source.read_bytes())
        out[label] = item
    return dict(verified_donor=base.name, **out)


def events(config):
    for i, kind in enumerate((*EVENTS, *NEW_EVENTS)):
        if kind not in config.get("e2_events", (*EVENTS, *NEW_EVENTS)):
            continue
        scene = dict(name=kind, main_rate=0, ramp_rate=0)
        if kind == "outlet_blocked":
            scene["supply"] = 1200
            scene["main_rate"] = 1450
        seeds = range(config["e2_seed"] + i*100, config["e2_seed"] + i*100 + config["e2_per_case"])
        if kind in NEW_EVENTS:
            seeds = config["event_seeds"]
        for seed in seeds:
            for arm in config.get("e2_arms", config["strategies"]):
                yield scene, seed, arm, kind


def paired_effects(metrics, settings):
    keys = ("total_flow", "main_count", "ramp_count", "ramp_merged", "ramp_window_admitted",
            "ramp_window_crossed", "head_window_s", "head_longest_window_s",
            "terminal_stop_window_s", "upstream_stop_window_s", "merge_wait", "posterior_updates",
            "ramp_gap_violation", "guard_minimum_risk", "timeouts", "executed_branch_divergence",
            "branch_triggered", "branch_delivered")
    groups = defaultdict(dict)
    for row in metrics:
        groups[row["scenario"], row["seed"]][row["strategy"]] = row
    effects = defaultdict(list)
    paired = []
    for (scene, seed), arms in sorted(groups.items()):
        for name, contrast in EFFECTS.items():
            if not contrast.keys() <= arms.keys():
                continue
            for key in keys:
                vals = [arms[arm].get(key) for arm in contrast]
                if all(v is not None for v in vals):
                    diff = sum(v*w for v,w in zip(vals, contrast.values()))
                    paired.append(dict(scenario=scene, seed=seed, contrast=name, metric=key, difference=diff))
                    effects[scene, name, key].append(diff)
    rng = np.random.default_rng(settings["bootstrap_seed"] + 4)
    estimates = [dict(scenario=scene, contrast=effect, metric=key,
                      **interval(values, rng, settings["bootstrap_draws"]))
                 for (scene, effect, key), values in sorted(effects.items())]
    return paired, estimates


def summarize(path, settings, manifest, metrics, paired):
    from .cli import open_shard, write_json
    from .metrics import draw_e3
    from .report import display, table
    from .round2 import trip_funnel

    branch, candidates, safety, proxy, ramp, runtime, exposure = [], [], [], [], [], [], []
    metric_map = {m["task_id"]: m for m in metrics}
    for task, record in manifest["tasks"].items():
        if record.get("status") != "success":
            continue
        out = open_shard(path, record)
        m = metric_map[task]
        plans, commits, evidence = [], set(), []
        for d in out["decisions"]:
            reason = d["reason"]
            if reason == "round4_search":
                candidates.append(dict(task_id=task, tick=d["tick"], ego_id=d["ego_id"], remaining_m=
                        settings["road"]["ramp_end"] - 2.4 - d["ego_s"],
                        graph_candidates=d["graph_candidates"], **d["graph_counts"]))
            elif reason in ("round4_plan", "round4_shift_rejected", "round4_prefix_rejected", "round4_window_lost"):
                if reason == "round4_plan" and d["executed"]:
                    plans.append(d)
                candidates.append(dict(task_id=task, **d))
            if reason == "round4_shift" and d["executed"]:
                commits.add(d.get("candidate"))
            if reason == "round4_observation":
                evidence.append(d)
            if reason in ("round4_plan", "round4_shift", "round4_shift_rejected"):
                proxy.append(dict(task_id=task, proxy_mode=settings.get("round4_proxy_by_arm", {}).get(
                                  m["strategy"], settings["round4_proxy"]), **d))
            if reason.startswith(("guard_", "verified_", "round4_deadline")) or reason == "initial_feasibility":
                safety.append(dict(task_id=task, **d))
        for incident in out["hazards"]:
            safety.append(dict(task_id=task, reason="physical_event", **incident))
        policy_plans = [d for d in plans if d.get("policy")]
        distinct = [d for d in evidence if d.get("distinct_branches", 0) > 1]
        resolved = [d for d in evidence if d.get("result_candidate") in commits]
        for d in [*policy_plans, *evidence]:
            branch.append(dict(task_id=task, delivered=d.get("result_candidate") in commits, **d))
        m.update(branch_planned=len(policy_plans), branch_triggered=len(evidence),
                 executed_branch_divergence=len(distinct), branch_delivered=len(resolved))
        exposure.append(dict(task_id=task, **{k: m[k] for k in (
                      "branch_planned", "branch_triggered", "executed_branch_divergence", "branch_delivered")}))
        ramp.append(trip_funnel(out, task, settings))
        runtime.append(dict(task_id=task, **{k:v for k,v in m.items()
                       if k.endswith(("_ms", "_samples")) or k in ("timeouts", "timeout_fraction")}))
    observations, effects = paired_effects(metrics, settings)
    for name, rows in (("candidate_funnel", candidates), ("branch_audit", branch), ("safety_audit", safety),
                       ("proxy_online_scores", proxy), ("ramp_funnel", ramp), ("runtime_summary", runtime),
                       ("seed_metrics", metrics), ("branch_exposure", exposure),
                       ("mechanism_paired_seeds", observations), ("mechanism_summary", effects)):
        write_csv(path / f"{name}.csv", rows)
    stages = manifest["stages"]
    assessments = {}
    current = [r for r in metrics if r["scenario"] == settings["primary"] and r["task_id"].startswith("e3-")]
    for strategy in ("m2_c_o", "m2_g_o"):
        subset = [m for m in current if m["strategy"] == strategy]
        refs = [m for m in current if m["strategy"] == "p3"]
        estimates = {r["metric"]:r for r in paired if r["scenario"] == settings["primary"] and r["strategy"] == strategy}
        q,n,d = [estimates.get(k,{}) for k in ("delta_total_flow","delta_main_count","delta_main_delay")]
        hazard = sum(any(m.get(k) for k in SAFETY) for m in subset)
        complete = len(subset) == len(refs) == len(settings["seeds"]) and all(
                   i.get("n") == len(settings["seeds"]) for i in (q,n,d))
        passed = bool(complete and q["lower_one_sided"] is not None and q["lower_one_sided"] > 0
                      and n["lower_one_sided"] >= 0 and d["upper_one_sided"] <= 0 and not hazard)
        is_formal = settings["name"] == "round4-confirm"
        assessments[strategy] = dict(formal=is_formal, eligible=bool(complete), passed=passed if is_formal else None,
                                     unsafe_seeds=hazard, flow=q, main_count=n, delay=d)
    write_json(path/"joint_assessment.json", assessments)
    lines = ["# 高速公路匝道汇入控制第四轮实验", "",
             f"运行 {manifest['run_id']}。A1，计数窗 [{settings['warmup']}, "
             f"{settings['warmup']+settings['count_time']}) 秒，随访 {settings['followup']} 秒。", "",
             "## 阶段任务", "",
             *table(["阶段", "状态", "计划", "成功", "失败"],
                    [(name,v["status"],v.get("planned",""),v.get("success",""),v.get("failed",""))
                     for name,v in stages.items()]), "", "## 主工况车流与安全", ""]
    summary = []
    for arm in settings["strategies"]:
        group = [m for m in current if m["strategy"] == arm]
        if group:
            summary.append((arm,len(group), *(sum(m.get(k,0) for m in group) for k in
                   ("ramp_window_appointments","ramp_window_admitted","ramp_window_crossed","ramp_count")),
                   sum(any(m.get(k) for k in SAFETY) for m in group), sum(m.get("timeouts",0) for m in group)))
    lines.extend(table(["策略","种子","窗内预约","窗内预约入网","窗内预约过线","全窗匝道过线",
                        "有安全事件的种子","超时步"], summary))
    lines.extend(["", "## 预登记配对", "",
                  *table(["策略","指标","配对数","均差","单侧下界","单侧上界"],
                    [(arm,key,r.get("n",0),display(r.get("estimate")),display(r.get("lower_one_sided")),
                      display(r.get("upper_one_sided"))) for arm,item in assessments.items()
                     for key in ("flow","main_count","delay") for r in (item[key],)]),
                  "", "正式独立确认以 M2-C-O 相对 P3 为主比较，M2-G-O 为预登记并行比较。联合门槛需同时满足流率、主路计数、同批车延误和安全条件。",
                  "", "机制消融的同种子差与差中之差见 mechanism_summary.csv。分支触发及兑现分母见 branch_exposure.csv。",
                  "首步和整个求解周期的计时口径见 runtime_summary.csv。E1 和 E0 历史回放证据另有独立工件。", ""])
    (path/"report.md").write_text("\n".join(lines),encoding="utf-8")
