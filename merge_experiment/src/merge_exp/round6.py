"""Round-six recovery arms on the shared sampled, causal A1 controller."""

from dataclasses import replace

from .game import Gap
from .round5_recovery import FRONT, REAR, recovery_pairs, settings_for_arm as historical_settings

ARMS = ("b00", "b01", "b10", "b11")


def settings_for_arm(settings, arm):
    if arm not in ARMS:
        return settings
    return dict(historical_settings(settings, "d11"), round5_recovery=True,
                round6_screen_corridor=arm in ("b10", "b11"),
                round6_direct_backup=arm in ("b01", "b11"))


def direct_gap(view, key, full_coverage=True):
    """Use observed occupancy to distinguish a clear road segment from an open view."""
    front_id, rear_id = key
    pair = recovery_pairs(view).get((front_id or FRONT, rear_id or REAR))
    if pair is None:
        return None
    if not full_coverage:
        return pair
    front, rear = pair.front, pair.rear
    # In this simulator view.main is the current observable roster across the road.
    # The candidate pair is still limited to the local graph visibility interval.
    # If its edge is empty up to ingress, the first unknown rear vehicle can be at ingress.
    if not front_id and not any(v.s >= front.s for v in view.main):
        front = None  # No entry from the downstream outlet.
    if not rear_id and not any(v.s <= rear.s for v in view.main):
        rear = replace(rear, s=0.0)
    return Gap(front, rear, pair.follower)


def require_gate(path, profile):
    from .cli import read_json

    if profile == "round6-recovery":
        gate = path / "round6-alignment/gate_alignment.json"
    elif profile in ("round6-interaction", "round6-confirm"):
        gate = path / "round6-review/gate_recovery.json"
    else:
        return None
    if not gate.is_file() or read_json(gate).get("passed") is not True:
        raise ValueError(f"{profile} requires the passed gate at {gate}")
    return gate
