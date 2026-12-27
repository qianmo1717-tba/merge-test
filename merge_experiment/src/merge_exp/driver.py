"""Observable vehicle geometry and longitudinal traffic dynamics."""

from dataclasses import dataclass
from math import pi, sin, sqrt

LENGTH = 4.8
WIDTH = 1.8
RAMP_D = -3.5


@dataclass(frozen=True, slots=True)
class Driver:
    desired_speed: float = 27.0
    accel: float = 1.5
    comfort_brake: float = 2.0
    headway: float = 1.3
    standstill: float = 2.0


REFERENCE = Driver()


@dataclass(frozen=True, slots=True)
class Vehicle:
    id: str
    source: str
    s: float
    v: float
    a: float = 0.0
    d: float = 0.0


@dataclass(frozen=True, slots=True)
class Road:
    ramp_start: float = 300.0
    ramp_end: float = 550.0
    section: float = 800.0
    outlet: float = 900.0
    reaction_time: float = 0.8
    brake: float = 4.0


@dataclass(frozen=True, slots=True)
class ObservableState:
    tick: int
    road: Road
    ego: Vehicle
    main: tuple[Vehicle, ...]
    supply: float | None = None
    main_rate_estimate: float = 0.0
    outlet_wait: float = 0.0
    executed_signal: str = ""
    ramp_follower: Vehicle | None = None
    delay_proxy_mode: str = "legacy"
    delay_guard_s: float = 0.0


def clip(value, low, high):
    return min(high, max(low, value))


def idm(speed, ahead_speed=None, gap=None, params=REFERENCE):
    free = (speed / params.desired_speed) ** 4
    if gap is None:
        return params.accel * (1 - free)
    desired = params.standstill + max(
        0, speed * params.headway
        + speed * (speed - ahead_speed) / (2 * sqrt(params.accel * params.comfort_brake)),
    )
    return params.accel * (1 - free - (desired / max(gap, 0.1)) ** 2)


def safety_distance(follower_speed, leader_speed, road):
    return 2 + follower_speed * road.reaction_time + max(
        0, (follower_speed ** 2 - leader_speed ** 2) / (2 * road.brake),
    )


def advance(s, v, a, dt):
    """Integrate constant acceleration and stop at zero velocity."""
    travel_time = min(dt, -v / a) if a < 0 else dt
    return s + v * travel_time + 0.5 * a * travel_time ** 2, max(0, v + a * dt)


def pulse(time, delay=0.0, peak=0.8, duration=1.5):
    phase = (time - delay) / duration
    return peak * sin(pi * phase) ** 2 if 0 < phase < 1 else 0.0
