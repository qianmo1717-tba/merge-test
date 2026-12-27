"""Causal approach and mainline screening on the sampled A1 controller."""

from dataclasses import dataclass
from time import perf_counter

import numpy as np

from .corridor import advance, adverse_path, position_bounds
from .driver import LENGTH, WIDTH
from .planner import bounded_jerk, integrate, lane_position, time_axis
from .round4_graph import Window, roll_states
from .round5_recovery import recovery_wait
from .round6 import settings_for_arm as round6_arm
from .safety import sampled_stop
from .spacetime import Candidate

ARMS = ("c00", "c10", "c01", "c11")


def settings_for_arm(settings, arm):
    if arm not in ARMS:
        return settings
    return dict(round6_arm(settings, "b11"), round7_early=arm in ("c10", "c11"),
                round7_protection=arm in ("c01", "c11"))


def waiting_target(view, reserve):
    target, remaining, needed = recovery_wait(view)
    target_speed = np.sqrt(2.6 * max(0., remaining - needed - reserve))
    return min(target, max(-3., .8 * (target_speed-view.ego.v))), remaining, needed + reserve


@dataclass(frozen=True)
class EarlyWindow(Window):
    wait_loses_window: bool = False
    start_slack_m: float = 0.
    alignment_acceleration: float = 0.
    velocity_interval: tuple = ()


def forecast_pairs(view, pairs, times, launch):
    first = [adverse_path(advance(g.front, launch), times, True) for g in pairs]
    second = [adverse_path(advance(g.rear, launch), times, False) for g in pairs]
    # Recovery graph edges have conservative boundary vehicles on both sides.
    return np.asarray(first).transpose(1, 0, 2), np.asarray(second).transpose(1, 0, 2)


def admissible_positions(view, points, times, duration, front, rear):
    position, speed = points[..., 0][:, None, :], points[..., 1][:, None, :]
    overlap = (np.abs(lane_position(times, duration)) <= WIDTH) & (times <= duration + .2 + 1e-8)
    low, high, front_bound, road_bound = position_bounds(view.road, speed, overlap, times <= duration + 1e-8,
                                                       front, rear)
    margin = np.minimum(high-position, position-low).min(axis=-1)
    front_margin = (front_bound-position).min(axis=-1)
    rear_margin = (position-low).min(axis=-1)
    tail_margin = np.broadcast_to((road_bound-position).min(axis=-1), margin.shape)
    return margin, front_margin, rear_margin, tail_margin


def early_windows(view, dt, control, config, pairs, deadline=None, mode="combined"):
    """Evaluate a bounded set of ZOH prefixes and conservative natural-K windows."""
    ego = view.ego
    state = np.array([[ego.s, ego.v, ego.a]])
    targets = np.array(config.get("round7_prefix_targets", (-2.5, -.75, 0., 1.25, 2.5)))
    lateral_targets = np.array((-.75, 0., 1.25) if mode != "launch_only" else (0.,))
    shift_slots = tuple(round(t/control) for t in config.get("round7_launch_grid_s", (.6, 1.2, 1.8, 2.4, 3., 3.6, 4.8, 6., 7.2, 8.4)))
    if mode == "speed_only" or mode == "gap_only":
        shift_slots = (round(2.4/control),)
    if mode == "speed_only" or mode == "launch_only":
        independent = sorted(pairs.values(), key=lambda p: abs((p.front.s + p.rear.s)/2 - ego.s))[:1]
    else:
        independent = list(pairs.values())
    counts = dict(early_tested=0, early_plausible=0, early_certified=0, early_expired=0, early_wait_loss=0)
    if not independent:
        return [], counts
    if mode == "gap_only":
        targets = np.array([0.])
        lateral_targets = np.array([0.])
    step = round(control/dt)
    end = view.road.ramp_end - LENGTH/2
    duration = 3.
    times = time_axis(dt, duration+control)
    count = round((duration+control)/control)
    prefix, commands = roll_states(np.repeat(state, len(targets), axis=0), targets, max(shift_slots), dt, control)
    order = np.repeat(np.arange(len(targets)), len(lateral_targets))
    accelerations = np.tile(lateral_targets, len(targets))
    found = []
    for shift in shift_slots:
        if deadline is not None and perf_counter() >= deadline:
            counts["early_expired"] = 1
            break
        offset = shift * step
        reachable = prefix[:, offset-1, :]
        valid = (reachable[:, 0] < end) & (prefix[:, :offset, 1].max(axis=1) <= 31. + 1e-7)
        if not valid.any():
            break
        steps, lateral = roll_states(reachable[order], accelerations, count, dt, control)
        front, rear = forecast_pairs(view, independent, times, shift * control)
        margin, f, r, tail = admissible_positions(view, steps, times, duration, front, rear)
        counts["early_tested"] += margin.size
        positive = (margin >= .15) & valid[order, None] & (steps[..., 1].max(axis=1)[:, None] <= 31. + 1e-7)
        counts["early_plausible"] += int(positive.sum())
        ranked = sorted(zip(*np.nonzero(positive)), key=lambda q: (-margin[q], q))
        for row, p in ranked[:3]:
            if deadline is not None and perf_counter() >= deadline:
                counts["early_expired"] = 1
                break
            segment, pair = order[row], independent[p]
            points = prefix[segment, :offset]
            stopping = sampled_stop(*points[-1], dt, control, end, mode="comfort", keep_commands=True)
            if stopping.status != "safe":
                continue
            waiting = bounded_jerk(ego.a, waiting_target(view, config.get("round7_wait_reserve_m", 20.))[0], control)
            delayed = (ego.s, ego.v, ego.a)
            for _ in range(step):
                delayed = integrate(*delayed, waiting, dt)
            if shift > 1:
                later, _ = roll_states(np.asarray([delayed]), np.asarray([targets[segment]]), shift-1, dt, control)
                delayed = later[0, -1]
            after, _ = roll_states(np.asarray([delayed]), np.asarray([accelerations[row]]), count, dt, control)
            delayed_margin = admissible_positions(view, after, times, duration, front[:, p:p+1], rear[:, p:p+1])[0][0,0]
            lose = delayed_margin < .15
            counts["early_wait_loss"] += int(lose)
            counts["early_certified"] += 1
            full = np.concatenate((points, steps[row]))
            launch_t = shift * control
            ident = f'{view.tick}:early:{pair.key[0]}:{pair.key[1]}:{shift}:{segment}:{row}'
            velocities = steps[positive[:, p], 0, 1]
            c = Candidate(ident, *pair.key, (0., 0. if lose else control), (launch_t, launch_t),
                          float(points[-1,0]), float(points[-1,1]), duration, tuple(commands[segment,:shift]),
                          stopping.jerks, float(accelerations[row]), "K", (float(f[row,p]),float(r[row,p]),float(tail[row,p])),
                          view.tick * dt + launch_t + control)
            w = EarlyWindow(c, tuple(np.r_[commands[segment,:shift], lateral[row]]), *map(tuple,full.T), shift,
                            stopping.margin, stopping.status, bool(lose), float(margin[row,p]), float(targets[segment]),
                            (float(velocities.min()),float(velocities.max())))
            found.append((not lose, launch_t, -margin[row,p], ident, w))
        if len(found) >= 6:
            break
    return [r[-1] for r in sorted(found)[:3]], counts


def protection(view, path, reference, settings):
    from .round4_proxy import disturbance

    data = disturbance(view, path, reference)
    margin = settings.get("round7_delay_margin_s", 0.)
    if not data["observed_cohort"] and data["locally_clear"]:
        return True, data
    data["conservative_delay_s"] = data["delay_s"] + margin
    eligible = (data["observed_cohort"] > 0 and data["delta_count"] >= 0 and
                data["conservative_delay_s"] <= 1e-8 and data["peak_extra_braking"] <= .2 and
                data["speed_loss_m"] <= .10)
    return bool(eligible), data
