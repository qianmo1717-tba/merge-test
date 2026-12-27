"""Shared physical-step and stopping checks for second-round control."""

from dataclasses import dataclass
from math import inf, isfinite

from .driver import LENGTH, RAMP_D, WIDTH, advance, clip, safety_distance
from .planner import ACC, JERK, bounded_jerk, integrate, lane_position

EMERGENCY_A = -6.0
EMERGENCY_J = 10.0


@dataclass(frozen=True)
class Check:
    safe: bool
    reason: str = ""
    step: int = 0
    front: float = inf
    rear: float = inf
    tail: float = inf
    stop_mode: str | None = None
    stop_position: float | None = None
    stop_steps: int = 0
    stop_status: str | None = None


@dataclass(frozen=True)
class Stop:
    mode: str
    status: str
    position: float | None
    margin: float | None
    steps: int
    jerks: tuple = ()
    follower_margin: float = inf


def stop_end(s, v, a, limit, rate):
    if v <= 1e-10 and a <= 0:
        return s
    phase = max(0, (a - limit) / rate)
    sn, vn, _ = integrate(s, v, a, -rate, phase) if phase else (s, v, a)
    return sn + vn ** 2 / (-2 * limit)


def brake_command(acceleration, control, mode):
    if mode == "comfort":
        return bounded_jerk(acceleration, ACC[0], control)
    if mode == "emergency":
        return clip((EMERGENCY_A - acceleration) / control, -EMERGENCY_J, EMERGENCY_J)
    raise ValueError(f"unknown stop mode: {mode}")


def sampled_stop(s, v, a, dt, control, end=inf, *, mode="emergency",
                 follower=None, road=None, elapsed=0.0, max_cycles=80, keep_commands=False):
    """Reserve an exit with the actual held jerk and physical-step integrator."""
    commands = [] if keep_commands else None
    rear = inf
    steps = 0
    if not all(isfinite(x) for x in (s, v, a)) or v < 0 or v > 31.0 + 1e-7:
        return Stop(mode, "unknown", None, None, 0)
    for _ in range(max_cycles + 1):
        if v <= 1e-8 and a <= 0:
            margin = end - s
            return Stop(mode, "safe" if min(margin, rear) >= -1e-7 else "unsafe",
                        s, margin, steps, tuple(commands or ()), rear)
        if steps >= max_cycles * round(control / dt):
            break
        jerk = brake_command(a, control, mode)
        if commands is not None:
            commands.append(jerk)
        for _ in range(round(control / dt)):
            steps += 1
            s, v, a = integrate(s, v, a, jerk, dt)
            if v > 31.0 + 1e-7:
                return Stop(mode, "unknown", None, None, steps)
            if follower is not None:
                sf, vf = advance(follower.s, follower.v, min(0.0, follower.a),
                                 elapsed + steps * dt)
                rear = min(rear, s - sf - LENGTH - safety_distance(vf, v, road))
    return Stop(mode, "unknown", None, None, steps)


def check_first_step(view, jerk, dt, control, merge=None, elapsed=0, emergency=False,
                     hold_accel=None, wait=0, require_stop=True, *, sampled=False,
                     continuation=(), stop_mode="emergency", stop_control=None):
    """Evaluate one command at physical increments and reserve a stopping exit."""
    e, road = view.ego, view.road
    j_limit = EMERGENCY_J if emergency else JERK
    a_limit = EMERGENCY_A if emergency else min(ACC[0], e.a)
    f = r = inf
    tail = road.ramp_end - LENGTH / 2 - e.s
    if abs(jerk) > j_limit + 1e-7:
        return Check(False, "jerk_bound", tail=tail)
    s, v, a = e.s, e.v, e.a
    for h in range(1, round(control / dt) + 1):
        t = h * dt
        s, v, a = integrate(s, v, a, jerk, dt)
        if v > 31.0 or a < a_limit - 1e-6 or a > max(ACC[1], e.a) + 1e-6:
            return Check(False, "longitudinal_bound", h, f, r, tail)
        d = e.d if merge is None else lane_position(elapsed + t, merge)
        tail = min(tail, road.ramp_end - LENGTH / 2 - s) if d < -1e-7 else tail
        if d < -1e-7 and tail < -1e-7:
            return Check(False, "ramp_front_edge", h, f, r, tail)
        if view.ramp_follower and abs(d - RAMP_D) <= WIDTH:
            follower = view.ramp_follower
            sf, vf = advance(follower.s, follower.v, min(0.0, follower.a), t)
            clearance = s - sf - LENGTH - safety_distance(vf, v, road)
            if clearance < -1e-7:
                return Check(False, "ramp_follower_margin", h, f, clearance, tail)
        if abs(d) <= WIDTH:
            for car in view.main:
                if abs(car.s - s) > 165:
                    continue
                ac = clip(car.a, -3, 0.5)
                v_other = max(0, car.v + ac * t)
                s_other = car.s + (v_other + car.v) * t / 2
                if s_other >= s:
                    f = min(f, s_other - s - LENGTH - safety_distance(v, v_other, road))
                else:
                    r = min(r, s - s_other - LENGTH - safety_distance(v_other, v, road))
            if min(f, r) < -1e-7:
                return Check(False, "target_lane_margin", h, f, r, tail)
    if merge is None and require_stop and sampled:
        ticks = round(control / dt)
        remaining_cycles = len(continuation) if continuation else round(max(0, wait) / control)
        follower = view.ramp_follower
        for cycle in range(remaining_cycles):
            j = continuation[cycle] if continuation else bounded_jerk(a, hold_accel, control)
            if abs(j) > JERK + 1e-7:
                return Check(False, "stop_prefix_jerk_bound", ticks * (cycle + 1), f, r, tail)
            for step in range(1, ticks + 1):
                s, v, a = integrate(s, v, a, j, dt)
                h = (cycle + 1) * ticks + step
                tail = min(tail, road.ramp_end - LENGTH / 2 - s)
                if v > 31.0 + 1e-7 or a < min(ACC[0], e.a) - 1e-6 or a > max(ACC[1], e.a) + 1e-6:
                    return Check(False, "stop_prefix_longitudinal_bound", h, f, r, tail)
                if tail < -1e-7:
                    return Check(False, "stop_prefix_front_edge", h, f, r, tail)
                if follower is not None:
                    sf, vf = advance(follower.s, follower.v, min(0.0, follower.a), h * dt)
                    r = min(r, s - sf - LENGTH - safety_distance(vf, v, road))
                    if r < -1e-7:
                        return Check(False, "stop_prefix_follower_margin", h, f, r, tail)
        physical = ticks * (1 + remaining_cycles)
        cert = sampled_stop(s, v, a, dt, stop_control or control, road.ramp_end - LENGTH / 2,
                            mode=stop_mode, follower=follower, road=road, elapsed=physical*dt)
        details = dict(stop_mode=cert.mode, stop_position=cert.position,
                       stop_steps=cert.steps, stop_status=cert.status)
        if cert.status == "unknown":
            return Check(False, "sampled_stop_unknown", physical, f, r, tail, **details)
        tail, r = min(tail, cert.margin), min(r, cert.follower_margin)
        if cert.status == "unsafe":
            reason = "sampled_stop_follower_margin" if cert.follower_margin < -1e-7 else "lost_sampled_stopping_reserve"
            return Check(False, reason, physical, f, r, tail, **details)
        return Check(True, front=f, rear=r, tail=tail, **details)
    if merge is None and require_stop:
        for _ in range(round(max(0, wait) / dt)):
            j = bounded_jerk(a, hold_accel, dt)
            s, v, a = integrate(s, v, a, j, dt)
        stop_tail = road.ramp_end - LENGTH / 2 - stop_end(s, v, a, EMERGENCY_A, EMERGENCY_J)
        if stop_tail < -1e-7:
            return Check(False, "lost_stopping_reserve", round(control / dt), f, r, stop_tail)
        tail = min(tail, stop_tail)
    return Check(True, front=f, rear=r, tail=tail)


def emergency_jerk(vehicle, control):
    return brake_command(vehicle.a, control, "emergency")
