"""N5 phase 1: `tof.obstacles` -> the 72 bins of a MAVLink OBSTACLE_DISTANCE (D6). Pure functions and a small feed, no I/O.

ArduPilot (Copter-4.7.3, `AP_Proximity_MAV::handle_obstacle_distance_msg`) reads bin *j* at `j * increment + yaw_correction + angle_offset`
degrees clockwise from forward, ignores bins of 0, 65535 (unknown), below `min_distance` and above `max_distance` (a bin equal to either
limit is kept), and replaces the whole picture with every message. So the conversion sends 72 bins of 5 degrees, bin *i* at i*5 degrees, and
`UNKNOWN` (65535) wherever no valid sensor sector covers the bin (contract `swarm_bus.md` §5: no usable data = unknown, never "clear").

`ObstacleFeed` keeps the newest valid payload and when `swarm-fc` received it (its own monotonic clock); stale or never received means the
service sends nothing, so the FC's proximity driver times out on its own (500 ms) and reports no data.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from swarm import bus

BINS = 72
BIN_DEG = 5
UNKNOWN = 65535                  # uint16 max: "unknown / not used" in OBSTACLE_DISTANCE
MAX_CM = UNKNOWN - 1             # the largest usable max_distance
EPS = 1e-9


class ObstacleError(ValueError):
    """A `tof.obstacles` payload that cannot be used (wrong version, missing field, wrong type, bad range)."""


@dataclass(frozen=True)
class Frame:
    """What one OBSTACLE_DISTANCE carries."""

    distances: tuple[int, ...]
    min_cm: int
    max_cm: int
    time_usec: int


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ObstacleError(f"{what} is not a finite number: {value!r}")
    return float(value)


def _cm(metres: float) -> int:
    return int(metres * 100.0 + 0.5)


def _wrap180(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


def convert(payload: Any) -> Frame:
    """The OBSTACLE_DISTANCE content for one `tof.obstacles` payload. Raises ObstacleError when the payload is malformed."""
    if not isinstance(payload, dict):
        raise ObstacleError("payload is not an object")
    if payload.get("v") != bus.CONTRACT_VERSION:
        raise ObstacleError(f"unsupported contract version {payload.get('v')!r}")
    ts_ms = payload.get("ts_ms")
    if isinstance(ts_ms, bool) or not isinstance(ts_ms, int) or ts_ms < 0:
        raise ObstacleError(f"ts_ms is not a non-negative integer: {ts_ms!r}")
    lo_m, hi_m = _number(payload.get("min_range_m"), "min_range_m"), _number(payload.get("max_range_m"), "max_range_m")
    if lo_m < 0 or lo_m >= hi_m:
        raise ObstacleError(f"min_range_m {lo_m:g} must be >= 0 and below max_range_m {hi_m:g}")
    min_cm, max_cm = _cm(lo_m), _cm(hi_m)
    if max_cm > MAX_CM:
        raise ObstacleError(f"max_range_m {hi_m:g} does not fit in centimetres of a uint16")
    sectors = payload.get("sectors")
    if not isinstance(sectors, list):
        raise ObstacleError("sectors is not a list")

    floor_cm = max(min_cm, 1)          # ArduPilot drops a bin of 0, so "touching" is sent as 1 cm at the least
    distances = [UNKNOWN] * BINS
    for number, sector in enumerate(sectors):
        if not isinstance(sector, dict) or not isinstance(sector.get("valid"), bool):
            raise ObstacleError(f"sector {number} has no boolean valid")
        yaw, width = _number(sector.get("yaw_deg"), f"sector {number} yaw_deg"), _number(sector.get("width_deg"), f"sector {number} width_deg")
        if width <= 0:
            raise ObstacleError(f"sector {number} width_deg must be > 0")
        if not sector["valid"]:
            continue
        nearest = _number(sector.get("min_m"), f"sector {number} min_m")
        if nearest < 0:
            raise ObstacleError(f"sector {number} min_m is negative")
        cm = min(max(_cm(nearest), floor_cm), max_cm)
        for index in range(BINS):
            if abs(_wrap180(index * BIN_DEG - yaw)) <= width / 2.0 + EPS:
                distances[index] = min(distances[index], cm)
    return Frame(tuple(distances), min_cm, max_cm, ts_ms * 1000)


def distances_cm(payload: Any) -> list[int]:
    """The 72 bins (cm, 65535 = unknown) of `payload`. Raises ObstacleError when the payload is malformed."""
    return list(convert(payload).distances)


class ObstacleFeed:
    """The newest valid payload, when it arrived, whether it is still fresh, and the send schedule."""

    def __init__(self, stale_s: float, rate_hz: float, clock: Callable[[], float]) -> None:
        self.stale_s = stale_s
        self.period_s = 1.0 / rate_hz
        self.clock = clock
        self._frame: Frame | None = None
        self._received = -math.inf
        self._next = -math.inf

    def offer(self, payload: Any, now: float | None = None) -> None:
        """Take a payload as the newest one; raises ObstacleError (and keeps the previous one) when it is malformed."""
        self._frame = convert(payload)
        self._received = self.clock() if now is None else now

    def fresh(self, now: float) -> bool:
        return self._frame is not None and now - self._received <= self.stale_s

    @property
    def frame(self) -> Frame | None:
        return self._frame

    def due(self, now: float) -> bool:
        """True once per period (a fixed grid, so the 10 ms loop jitter does not lower the rate); the call that says True arms the next one."""
        if now < self._next - EPS:
            return False
        self._next = self._next + self.period_s if now - self._next < self.period_s else now + self.period_s
        return True

    def next_due(self) -> float:
        return self._next
