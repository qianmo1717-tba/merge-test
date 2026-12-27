"""Position bounds for lateral execution and causal future-slot screening."""

from dataclasses import dataclass, replace

import numpy as np

from .driver import LENGTH, WIDTH
from .planner import lane_position, predict_vehicle, time_axis


@dataclass(frozen=True)
class Corridor:
    times: np.ndarray
    position: np.ndarray
    speed: np.ndarray
    lower: np.ndarray
    upper: np.ndarray
    front_upper: np.ndarray
    road_upper: np.ndarray
    overlap: np.ndarray
    front: tuple | None
    rear: tuple | None
    observed_at: float
    launch_at: float
    valid_until: float
    front_id: str | None
    rear_id: str | None

    @property
    def width(self):
        return self.upper - self.lower


def adverse_path(car, times, front):
    if car is None:
        return None
    if car.source == "boundary":
        return predict_vehicle(car, times)
    a = min(-1.3, car.a) if front else max(1.7, car.a)
    span = np.minimum(times, 1.8)
    if a < 0:
        span = np.minimum(span, car.v / -a)
    else:
        span = np.minimum(span, max(0., 31.0 - car.v) / a)
    speed = np.maximum(0., car.v + a * span)
    return car.s + car.v * span + 0.5 * a * span**2 + speed * (times - span), speed


def advance(car, launch):
    if car is None or launch == 0:
        return car
    s, v = predict_vehicle(car, np.array([launch]))
    a = float(np.clip(car.a, -3, 0.5)) if launch < 1 and v[0] > 0 else 0.0
    return replace(car, s=float(s[0]), v=float(v[0]), a=a)


def position_bounds(road, speed, overlap, on_ramp, front, rear):
    """Accept broadcastable speed and path arrays on the same sample grid."""
    tail = np.where(on_ramp, road.ramp_end - LENGTH / 2, np.inf)
    front_limit, lower = np.full_like(speed, np.inf), np.full_like(speed, -np.inf)
    reaction, brake = road.reaction_time, 2 * road.brake
    if front is not None:
        s, v = front
        limit = s - LENGTH - 2 - reaction * speed - np.maximum(0, (speed**2 - v**2) / brake)
        front_limit = np.where(overlap, limit, np.inf)
    if rear is not None:
        s, v = rear
        limit = s + LENGTH + 2 + reaction * v + np.maximum(0, (v**2 - speed**2) / brake)
        lower = np.where(overlap, limit, -np.inf)
    return lower, np.minimum(tail, front_limit), front_limit, tail


def shift_corridor(view, plan, pair, dt, control, elapsed=0., *,
                   forecast_launch=0., front_path=None, rear_path=None):
    duration = plan.info.lateral_duration
    horizon = max(1, round((duration + control - elapsed) / control)) * control
    times = time_axis(control, horizon)
    phase = elapsed + times
    target_times = plan.shift_step * control + phase
    graph_times = time_axis(dt, len(plan.s) * dt)
    speed = np.interp(target_times, graph_times, plan.v)
    position = np.interp(target_times, graph_times, plan.s)
    position += np.maximum(0., target_times - graph_times[-1]) * speed
    overlap = (np.abs(lane_position(phase, duration)) <= WIDTH) & (phase <= duration + control + 1e-8)
    front_car, rear_car = advance(pair.front, forecast_launch), advance(pair.rear, forecast_launch)
    stride = round(control / dt)
    front = (tuple(x[stride - 1::stride] for x in front_path) if front_path is not None else
             predict_vehicle(front_car, times) if front_car else None)
    rear = (tuple(x[stride - 1::stride] for x in rear_path) if rear_path is not None else
            predict_vehicle(rear_car, times) if rear_car else None)
    lower, upper, front_upper, road_upper = position_bounds(view.road, speed, overlap,
                            phase <= duration + 1e-8, front, rear)
    return Corridor(times, position, speed, lower, upper, front_upper, road_upper, overlap, front, rear,
                    view.tick * dt, view.tick * dt + forecast_launch - elapsed,
                    plan.info.expires_at, *pair.key)


def adverse_corridor(view, plan, pair, dt, control, elapsed=0., forecast_launch=0.):
    duration = plan.info.lateral_duration
    horizon = max(1, round((duration + control - elapsed) / control)) * control
    times = time_axis(dt, horizon)
    front = adverse_path(advance(pair.front, forecast_launch), times, True)
    rear = adverse_path(advance(pair.rear, forecast_launch), times, False)
    band = shift_corridor(view, plan, pair, dt, control, elapsed, forecast_launch=forecast_launch,
                          front_path=front, rear_path=rear)
    return band, front, rear
