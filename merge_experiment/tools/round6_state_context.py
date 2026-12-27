"""Index historical control decisions and saved exogenous slices for D11 snapshots."""

from bisect import bisect_right
from collections import defaultdict
from hashlib import sha256
import json

from merge_exp.cli import encode, read_json
from merge_exp.metrics import write_csv
from round6_audit import RUNS


def store():
    out = RUNS / "round6-diagnosis"
    snapshots = read_json(out / "d11_snapshots.json")
    tasks = {f'e3-{d["scenario"]["name"]}-{d["seed"]}-d11' for d in snapshots}
    events = defaultdict(list)
    path = RUNS / "round5-recovery/events/decision_events.jsonl"
    with path.open(encoding="utf8") as source:
        for line in source:
            row = json.loads(line)
            if row["task_id"] in tasks:
                events[row["task_id"], row["ego_id"]].append(row)
    rows = []
    for shot in snapshots:
        ident = shot["requested"]["vehicle_id"]
        task = f'e3-{shot["scenario"]["name"]}-{shot["seed"]}-d11'
        history = events[task, ident]
        prior = history[:bisect_right([r["tick"] for r in history], shot["tick"])]
        search = next((r for r in reversed(prior) if r["reason"] == "round4_search"), {})
        wait = next((r for r in reversed(prior) if r["reason"] == "round5_hold"), {})
        plan = next((r for r in reversed(prior) if r["reason"] == "round4_plan"), {})
        arrivals = sorted(shot["queue"] + shot["future"], key=lambda a: (a["time"], a["id"]))
        rows.append(dict(task=task, snapshot_id=shot["snapshot_id"], tick=shot["tick"],
                         historical_head=ident, replay_head=shot["ego"]["id"], matched=shot["head_state_matched"],
                         last_event=prior[-1]["reason"] if prior else None,
                         last_search_tick=search.get("tick"), next_search_tick=search.get("next_search_tick"),
                         last_plan_id=plan.get("candidate"), last_plan_tick=plan.get("tick"),
                         last_plan_expires_s=plan.get("expires_at"), last_wait_tick=wait.get("tick"),
                         wait_target_accel_mps2=wait.get("acceleration_target"),
                         queued=len(shot["queue"]), arrivals_in_saved_slice=len(shot["future"]),
                         next_saved_arrival=arrivals[0]["id"] if arrivals else None,
                         first_unreleased_at_s=shot["future"][0]["time"] if shot["future"] else None,
                         exogenous_slice_sha256=sha256(encode(arrivals).encode()).hexdigest(),
                         snapshot_future_limit_s=shot["time"] + 60))
    write_csv(out / "d11_snapshot_context.csv", rows)


if __name__ == "__main__":
    store()
