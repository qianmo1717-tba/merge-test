"""Perturb the observed launch, alignment speed and adjacent gap on two pilot chains."""

from dataclasses import replace

import numpy as np

from merge_exp.cli import freeze, write_json
from merge_exp.corridor import adverse_corridor
from merge_exp.driver import LENGTH
from merge_exp.metrics import write_csv
from merge_exp.planner import bounded_jerk, integrate
from merge_exp.round4_graph import roll_states
from merge_exp.round5_recovery import recovery_pairs
from merge_exp.round7 import EarlyWindow, waiting_target
from merge_exp.safety import sampled_stop
from merge_exp.spacetime import Candidate
from round5_candidate_audit import guarded_trial, reconstruct
from round5_review import csvrows
from round6_replay import model_at
from round7_audit import ROOT, RUNS
from round7_develop import load_gzip


def replay_witnesses():
    dev=RUNS/"round7-development"
    seeds=[r for r in csvrows(dev/"pilot_actual_chains.csv") if r["scene"]=="near_high" and r["arm"]=="c10" and r["path"]=="early"]
    legacy=freeze(ROOT/"configs/round5_recovery_dev.yaml")
    model=model_at(legacy["baseline_run"])
    rows=[]
    for witness in seeds:
        run=load_gzip(dev/"shards"/(witness["task"]+".json.gz"))
        reference=next(p["path"] for p in run["actual_plans"] if p["path"]["info"]["candidate_id"]==witness["candidate"])
        source=Candidate(**reference["info"])
        raw=next(s for s in run["snapshots"] if s["tick"]==int(witness["candidate"].split(":",1)[0]))
        view=reconstruct(raw,legacy)
        pairs=recovery_pairs(view)
        plan_pair=pairs[source.front_id,source.rear_id]
        base=guarded_trial(legacy,raw,None,model,None)
        shift_step=reference["shift_step"]
        times=round((source.lateral_duration+.2)/.2)
        target=reference["alignment_acceleration"]
        end=view.road.ramp_end-LENGTH/2
        original=EarlyWindow(**dict(reference,info=replace(source,expires_at=(shift_step+1)*.2)))

        def path(mode, pair):
            if mode=="recorded":
                return original
            initial=(view.ego.s,view.ego.v,view.ego.a)
            prefix=[]
            commands=[]
            if mode=="delay_one_cycle":
                wait=bounded_jerk(initial[2],waiting_target(view,25.)[0],.2)
                commands.append(wait)
                for _ in range(2):
                    initial=integrate(*initial,wait,.1)
                    prefix.append(initial)
            speed_target=0. if mode=="lower_speed" else 2.5 if mode=="higher_speed" else target
            before,js=roll_states(np.array([initial]),np.array([speed_target]),shift_step-len(commands),.1,.2)
            prefix.extend(before[0]); commands.extend(js[0]); align=prefix[-1]
            cert=sampled_stop(*align,.1,.2,end,mode="comfort",keep_commands=True)
            after,ks=roll_states(np.array([align]),np.array([source.target_accel]),times,.1,.2)
            all_s=np.vstack((np.asarray(prefix),after[0]))
            info=replace(source,candidate_id=source.candidate_id+":"+mode+":"+":".join(pair.key),
                         front_id=pair.key[0],rear_id=pair.key[1],s_align=float(align[0]),v_align=float(align[1]),
                         expires_at=(shift_step+1)*.2,prefix=tuple(commands),fallback=cert.jerks)
            return EarlyWindow(info,tuple(commands)+tuple(ks[0]),*map(tuple,all_s.T),shift_step,cert.margin,cert.status,
                               False,0.,speed_target,(float(align[1]),float(align[1])))

        choices=[(mode,plan_pair) for mode in ("recorded","delay_one_cycle","lower_speed","higher_speed")]
        order=list(pairs)
        idx=order.index(plan_pair.key)
        choices.extend(("adjacent_gap",pairs[order[i]]) for i in (idx-1,idx+1) if 0<=i<len(order))
        for mode,pair in choices:
            candidate=path(mode,pair)
            band=adverse_corridor(view,candidate,pair,.1,.2,forecast_launch=shift_step*.2)[0]
            width=band.width[np.isfinite(band.width)]
            details=guarded_trial(legacy,raw,candidate,model,base) if candidate.comfort_stop_status=="safe" else {}
            rows.append(dict(seed=int(witness["seed"]),id=witness["id"],time_s=raw["time"],mode=mode,
                             front=pair.key[0],rear=pair.key[1], nominal_launch_s=raw["time"]+shift_step*.2,
                             alignment_speed_mps=candidate.info.v_align, comfort_exit=candidate.comfort_stop_status,
                             width_m=float(width.min()) if len(width) else None,**details))
    write_csv(dev/"actual_early_route_counterfactual.csv",rows)
    write_json(dev/"gate_early_witness.json",dict(status="complete",witnesses=len(seeds),cases=len(rows),
                actual_starts=sum(r["mode"]=="recorded" and bool(r.get("committed")) for r in rows),
                replays_with_mainline_comparable=sum(bool(r.get("verified")) for r in rows)))


if __name__=="__main__":
    replay_witnesses()
