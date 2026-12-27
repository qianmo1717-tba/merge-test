"""Jerk MPC, Frenet lateral motion and shared safety checks."""

from dataclasses import dataclass
from functools import lru_cache
from math import sqrt

import numpy as np
import osqp
from scipy import sparse

from .driver import LENGTH, RAMP_D, WIDTH, clip

ACC = (-3.0, 2.5)
JERK = 2.5
DURATIONS = (3.0, 3.5, 4.0, 4.5)


@dataclass(frozen=True)
class Control:
    jerk: float = 0.0
    merge_duration: float = 0.0
    emergency: bool = False


def integrate(s, v, a, j, dt):
    next_v = v + a * dt + 0.5 * j * dt ** 2
    if next_v < 0:
        if j == 0:
            dt = min(dt, -v / a)
        else:
            root = sqrt(max(0, a * a - 2 * j * v))
            denominator = root - a
            dt = min(dt, 2 * v / denominator if denominator > 0 else 0)
        return s + max(0, v * dt + 0.5 * a * dt ** 2 + j * dt ** 3 / 6), 0.0, 0.0
    return s + v * dt + 0.5 * a * dt ** 2 + j * dt ** 3 / 6, next_v, a + j * dt


def lane_position(elapsed, duration):
    phase = (clip(elapsed / duration, 0, 1) if np.isscalar(elapsed)
             else np.clip(elapsed / duration, 0, 1))
    return RAMP_D * (1 - phase ** 3 * (10 + phase * (-15 + 6 * phase)))


def bounded_jerk(accel, target, dt):
    return clip((clip(target, *ACC) - accel) / dt, -JERK, JERK)


def stopping_accel(ego, road):
    room = max(0.1, road.ramp_end - LENGTH / 2 - ego.s - 0.25)
    return -ego.v ** 2 / (2 * room)


def predict_vehicle(car, times):
    brake_time = np.minimum(times, 1)
    acc = np.clip(car.a, -3, 0.5)
    if acc < 0:
        brake_time = np.minimum(brake_time, -car.v / acc)
    v = np.maximum(0, car.v + acc * brake_time)
    s = car.s + car.v * brake_time + acc * brake_time ** 2 / 2 + v * (times - brake_time)
    return s, v


@lru_cache(maxsize=32)
def time_axis(dt, horizon=6):
    times = np.arange(1, round(horizon / dt) + 1) * dt
    times.flags.writeable = False
    return times


def projected_ego(ego, target, dt, steps, next_target=None, change_step=0):
    def segment(count, s, v, a, goal):
        time = time_axis(dt, count * dt)
        acc = a + np.clip(clip(goal, *ACC) - a, -JERK * time, JERK * time)
        previous_acc = np.concatenate(([a], acc[:-1]))
        jerk = (acc - previous_acc) / dt
        vel = v + np.cumsum((acc + previous_acc) * dt / 2)
        previous_vel = np.concatenate(([v], vel[:-1]))
        pos = s + np.cumsum(previous_vel * dt + previous_acc * dt ** 2 / 2 + jerk * dt ** 3 / 6)
        crossed = np.flatnonzero(vel < 0)
        if len(crossed):
            i = crossed[0]
            pos[i:] = integrate(pos[i - 1] if i else s, previous_vel[i], previous_acc[i], jerk[i], dt)[0]
            vel[i:] = 0
            acc[i:] = 0
            jerk[i + 1:] = bounded_jerk(0, goal, dt)
            if goal > 0 and i + 1 < count:
                p, speed, a_next, j_next = segment(count - i - 1, pos[i], 0, 0, goal)
                pos[i + 1:], vel[i + 1:], acc[i + 1:], jerk[i + 1:] = p, speed, a_next, j_next
        return pos, vel, acc, jerk

    if next_target is None or change_step >= steps:
        return segment(steps, ego.s, ego.v, ego.a, target)
    if change_step == 0:
        return segment(steps, ego.s, ego.v, ego.a, next_target)
    first = segment(change_step, ego.s, ego.v, ego.a, target)
    second = segment(steps - change_step, *(x[-1] for x in first[:3]), next_target)
    return tuple(np.concatenate((a, b)) for a, b in zip(first, second))


def margins(ego_s, ego_v, lead, rear, road):
    front, back = np.full(len(ego_s), np.inf), np.full(len(ego_s), np.inf)
    if lead is not None:
        s, v = lead
        front = s - ego_s - LENGTH - 2 - ego_v * road.reaction_time
        front -= np.maximum(0, (ego_v ** 2 - v ** 2) / (2 * road.brake))
    if rear is not None:
        s, v = rear
        back = ego_s - s - LENGTH - 2 - v * road.reaction_time
        back -= np.maximum(0, (v ** 2 - ego_v ** 2) / (2 * road.brake))
    return front, back


@lru_cache(maxsize=64)
def merge_window(dt, horizon, begin, duration):
    times = time_axis(dt, horizon)
    elapsed = times - begin
    lateral = lane_position(elapsed, duration)
    shared = (np.abs(lateral) <= WIDTH) & (elapsed <= duration + 0.25)
    ramp_shared = (np.abs(lateral - RAMP_D) <= WIDTH) & (elapsed >= 0)
    until_end = (elapsed <= duration + 1e-9)
    valid = np.flatnonzero(shared)
    overlap = slice(valid[0], valid[-1] + 1) if len(valid) else slice(0, 0)
    return overlap, ramp_shared, until_end, bool(len(valid) and elapsed[-1] >= duration)


def merge_safety(positions, speeds, lead, rear, times, begin, duration, road, ramp_leader=None):
    shared, ramp_shared, until_end, complete = merge_window(
        float(times[0]), float(times[-1]), begin, duration,
    )
    if not complete or np.any(positions[until_end] + LENGTH / 2 > road.ramp_end + 1e-7):
        return np.zeros(np.shape(rear[0])[:-1] if rear is not None else (), dtype=bool), -np.inf, -np.inf
    front, back = margins(positions[shared], speeds[shared],
                          (lead[0][..., shared], lead[1][..., shared]) if lead is not None else None,
                          (rear[0][..., shared], rear[1][..., shared]) if rear is not None else None, road)
    front, back = np.min(front, axis=-1), np.min(back, axis=-1)
    road_safe = True
    if ramp_leader is not None:
        ramp = margins(positions, speeds, ramp_leader, None, road)[0]
        road_safe &= bool(np.all(ramp[ramp_shared] >= 0))
    return road_safe & (front >= -1e-7) & (back >= -1e-7), front, back


class LongitudinalMPC:
    def __init__(self, dt, horizon=6):
        times = time_axis(dt, horizon)
        self.times = times
        self.dt = dt
        self.n = len(times)
        n = self.n
        ages = np.maximum(0, times[:, None] - np.arange(n) * dt)
        cutoff = np.maximum(0, ages - dt)
        self.pos = (ages ** 3 - cutoff ** 3) / 6
        self.vel = (ages ** 2 - cutoff ** 2) / 2
        self.acc = ages - cutoff
        self.design = np.vstack((self.pos, self.vel, self.acc, np.eye(n)))
        self.weights = np.repeat([0.08, 1.0, 0.12, 0.3], n)
        h = self.design.T @ (self.weights[:, None] * self.design)
        self.solver = osqp.OSQP()
        self.solver.setup(
            P=sparse.csc_matrix(2 * np.triu(h)), q=np.zeros(n), A=sparse.csc_matrix(self.design),
            l=np.full(4 * n, -np.inf), u=np.full(4 * n, np.inf),
            verbose=False, eps_abs=1e-4, eps_rel=1e-4, warm_starting=True, max_iter=1800,
        )

    def solve(self, ego, target_s, target_v, lower_s, upper_s):
        self.last_info = None
        n, times = self.n, self.times
        free = np.concatenate((ego.s + ego.v * times + ego.a * times ** 2 / 2,
                               ego.v + ego.a * times, np.full(n, ego.a), np.zeros(n)))
        goal = np.concatenate((target_s, np.broadcast_to(target_v, n), np.zeros(2 * n)))
        low = np.concatenate((lower_s, np.zeros(n), np.full(n, ACC[0]), np.full(n, -JERK)))
        high = np.concatenate((upper_s, np.full(n, 31.0), np.full(n, ACC[1]), np.full(n, JERK)))
        if np.any(low > high):
            return None
        self.solver.update(q=2 * (self.design.T @ (self.weights * (free - goal))),
                           l=low - free, u=high - free)
        self.solver.warm_start(x=np.zeros(n), y=np.zeros(4 * n))
        result = self.solver.solve(raise_error=False)
        self.last_info = result.info
        if result.info.status_val not in (1, 2):
            return None
        return np.clip(result.x, -JERK, JERK)


@lru_cache(maxsize=4)
def mpc(dt, horizon=6):
    return LongitudinalMPC(dt, horizon)


def plan_jerk(ego, target, lead, rear, road, dt_control, dt_sim,
              duration, elapsed=0.0):
    optimizer = mpc(dt_control)
    times = optimizer.times
    s_goal, v_goal, _, _ = projected_ego(ego, target, dt_control, len(times))
    high = np.where(times + elapsed <= duration, road.ramp_end - LENGTH / 2, np.inf)
    low = np.full(len(times), -np.inf)
    lane_overlap = np.abs(lane_position(times + elapsed, duration)) <= WIDTH
    lane_overlap &= times + elapsed <= duration + dt_control
    if lead:
        ls, lv = predict_vehicle(lead, times)
        stop_diff = np.maximum(0, (v_goal ** 2 - lv ** 2) / (2 * road.brake))
        limit = ls - LENGTH - 2 - v_goal * road.reaction_time - stop_diff
        high = np.where(lane_overlap, np.minimum(high, limit), high)
    if rear:
        rs, rv = predict_vehicle(rear, times)
        stop_diff = np.maximum(0, (rv ** 2 - v_goal ** 2) / (2 * road.brake))
        limit = rs + LENGTH + 2 + rv * road.reaction_time + stop_diff
        low = np.where(lane_overlap, limit, low)
    result = optimizer.solve(ego, s_goal, v_goal, low, high)
    if result is None:
        return None
    steps = round(dt_control / dt_sim)
    s, v, a = ego.s, ego.v, ego.a
    for i in range(steps):
        sn, vn, an = integrate(s, v, a, float(result[0]), dt_sim)
        t = elapsed + (i + 1) * dt_sim
        if t <= duration and sn + LENGTH / 2 > road.ramp_end + 1e-7:
            return None
        if abs(lane_position(t, duration)) <= WIDTH:
            ts = np.array([(i + 1) * dt_sim])
            f, b = margins(np.array([sn]), np.array([vn]),
                           predict_vehicle(lead, ts) if lead else None,
                           predict_vehicle(rear, ts) if rear else None, road)
            if min(f[0], b[0]) < -1e-7:
                return None
        s, v, a = sn, vn, an
    return float(result[0])
