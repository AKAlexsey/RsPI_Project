"""Pure geometry of the ToF sensors: zone directions, 3D points in the body frame, sectors (contract §5.1).

No hardware, no zmq, no numpy: `swarm.tof.service` and the API library (`swarm.api`, N8) share this module, so a
program turns a `tof.frame` into body-frame points the same way the service builds `tof.obstacles`.

Frames and angles (contract §3, §5.1)
    Body frame: x = forward, y = right, z = up (metres). `pos_m` is the sensor position in this frame.
    yaw 0 = forward, positive clockwise seen from above (towards the right); pitch positive = up (+90 = up, -90 = down);
    roll = rotation about the sensor's own axis, positive = clockwise seen from behind the sensor (like an aircraft
    rolling right: the top of the grid moves towards the sensor's right).
    The sensor frame is built as yaw, then pitch, then roll. `roll_deg: 0` is the grid as defined below.

The grid (VL53L7CX per the user, 60x60 degree FOV, driven through vl53l5cx_ctypes; a property of the part, not of a channel)
    The driver delivers `res * res` zones row-major. ZONE_COLUMNS_MIRRORED / ZONE_ROWS_FLIPPED say how the raw buffer
    maps to the scene as seen looking along the sensor axis (scene column 0 = the sensor's LEFT, scene row 0 = the TOP).
    UNVERIFIED assumption: the legacy bring-up test (test_scripts/test_tof_4x4.py) flips the buffer left-right to get the
    scene (np.fliplr), N4 keeps that, but it has NOT been confirmed on the real sensors. It is to be calibrated with the
    hand test (tools/tof_watch.py --grid) once the sensors are mounted (N4 plan section 0: the test is deferred).
    See ZONE_ORDER_NOTE.
    Zone centres are equally spaced in the image plane, i.e. in tangent space: tan(az) is linear in the column.

Distance meaning (the single place that handles it): DISTANCE_IS_RADIAL, see DISTANCE_NOTE. UNVERIFIED assumption
(perpendicular), to be calibrated with the flat-wall test once the sensors are mounted (deferred, N4 plan section 0).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from swarm import tofstatus

Vec = tuple[float, float, float]

# ---- the ST grid convention (see the module docstring) ----
# UNVERIFIED assumptions: the zone order comes from the legacy test_tof_4x4.py fliplr, not from a hand test on the real
# sensors; calibrate with tools/tof_watch.py --grid once the sensors are mounted (deferred, N4 plan section 0).
ZONE_COLUMNS_MIRRORED = True  # raw column 0 is the scene's right-most column
ZONE_ROWS_FLIPPED = False  # raw row 0 is the scene's top row
ZONE_ORDER_NOTE = (
    "raw index = row * res + col as the driver delivers it; scene col = res-1-col (mirrored), scene row = row. "
    "Source: legacy test_tof_4x4.py (np.fliplr). UNVERIFIED on the real sensors: the hand test is deferred until they are mounted."
)

# ---- distance meaning (UNVERIFIED assumption: perpendicular; to be calibrated with the flat-wall test once the sensors
# are mounted, deferred, N4 plan section 0) ----
DISTANCE_IS_RADIAL = False
DISTANCE_NOTE = (
    "UNVERIFIED assumption, perpendicular: the value is the distance along the sensor axis, so a flat wall facing the sensor reads the same in all "
    "zones. Point = pos + d * (axis + tan(az) * right + tan(el) * up)."
)

HORIZONTAL_MAX_PITCH_DEG = 45.0  # |pitch| <= this: a horizontal sensor (produces sectors); above it: up/down (contract §5.1)


def _unit(v: Vec) -> Vec:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / n, v[1] / n, v[2] / n)


def sensor_axes(yaw_deg: float, pitch_deg: float, roll_deg: float) -> tuple[Vec, Vec, Vec]:
    """Unit vectors (axis, right, up) of the sensor in the body frame; `right`/`up` are the grid directions."""
    y, p, r = math.radians(yaw_deg), math.radians(pitch_deg), math.radians(roll_deg)
    axis = (math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), math.sin(p))
    right0 = (-math.sin(y), math.cos(y), 0.0)
    up0 = (-math.sin(p) * math.cos(y), -math.sin(p) * math.sin(y), math.cos(p))
    cr, sr = math.cos(r), math.sin(r)
    up = tuple(cr * u + sr * h for u, h in zip(up0, right0))
    right = tuple(cr * h - sr * u for u, h in zip(up0, right0))
    return axis, right, up  # type: ignore[return-value]


def scene_row_col(index: int, res: int) -> tuple[int, int]:
    """(row, col) of raw zone `index` in the scene grid (row 0 = top, col 0 = the sensor's left)."""
    row, col = divmod(index, res)
    if ZONE_ROWS_FLIPPED:
        row = res - 1 - row
    if ZONE_COLUMNS_MIRRORED:
        col = res - 1 - col
    return row, col


def is_horizontal(pitch_deg: float) -> bool:
    return abs(pitch_deg) <= HORIZONTAL_MAX_PITCH_DEG


def vertical_kind(pitch_deg: float) -> str | None:
    """'up' / 'down' for a sensor that looks mostly up / down (|pitch| > 45), else None."""
    if pitch_deg > HORIZONTAL_MAX_PITCH_DEG:
        return "up"
    if pitch_deg < -HORIZONTAL_MAX_PITCH_DEG:
        return "down"
    return None


def horizontal_width_deg(roll_deg: float, fov_deg: Sequence[float]) -> float:
    """Horizontal extent of a horizontal sensor's field of view: the vertical FOV when the sensor is rolled past 45 deg."""
    return float(fov_deg[0] if abs(math.cos(math.radians(roll_deg))) >= abs(math.sin(math.radians(roll_deg))) else fov_deg[1])


def valid_zone(status: int, distance_mm: int, min_range_m: float, max_range_m: float) -> bool:
    """A zone counts when ST status is 5 (valid) or 6 / 9 (valid, lower confidence) and the distance is within the
    sensor's range limits (a reading below `min_range_m` is not usable: it is below the part's specification)."""
    return tofstatus.is_usable(status) and min_range_m <= distance_mm / 1000.0 <= max_range_m


class ZoneModel:
    """The geometry of one sensor: the body-frame direction of every raw zone index, computed once."""

    def __init__(self, pos_m: Sequence[float], yaw_deg: float, pitch_deg: float, roll_deg: float, res: int, fov_deg: Sequence[float]) -> None:
        self.pos_m: Vec = (float(pos_m[0]), float(pos_m[1]), float(pos_m[2]))
        self.res = int(res)
        axis, right, up = sensor_axes(yaw_deg, pitch_deg, roll_deg)
        half_h = math.tan(math.radians(fov_deg[0]) / 2.0)
        half_v = math.tan(math.radians(fov_deg[1]) / 2.0)
        scales: list[Vec] = []
        for index in range(self.res * self.res):
            row, col = scene_row_col(index, self.res)
            t_az = ((col + 0.5) / self.res - 0.5) * 2.0 * half_h  # + = to the sensor's right
            t_el = (0.5 - (row + 0.5) / self.res) * 2.0 * half_v  # + = up
            vec = (axis[0] + t_az * right[0] + t_el * up[0], axis[1] + t_az * right[1] + t_el * up[1], axis[2] + t_az * right[2] + t_el * up[2])
            scales.append(_unit(vec) if DISTANCE_IS_RADIAL else vec)
        self.scales: tuple[Vec, ...] = tuple(scales)  # displacement from the sensor per metre of measured distance

    def point(self, index: int, distance_m: float) -> Vec:
        """Body-frame position of raw zone `index` for a measured distance."""
        s = self.scales[index]
        return (self.pos_m[0] + distance_m * s[0], self.pos_m[1] + distance_m * s[1], self.pos_m[2] + distance_m * s[2])

    def points(self, distance_mm: Sequence[int], status: Sequence[int], min_range_m: float, max_range_m: float) -> list[Vec]:
        """Body-frame points of the valid zones of one frame."""
        out = []
        for index in range(min(len(distance_mm), len(status), len(self.scales))):
            if valid_zone(status[index], distance_mm[index], min_range_m, max_range_m):
                out.append(self.point(index, distance_mm[index] / 1000.0))
        return out


@lru_cache(maxsize=64)
def model_for(pos_m: tuple[float, ...], yaw_deg: float, pitch_deg: float, roll_deg: float, res: int, fov_deg: tuple[float, ...]) -> ZoneModel:
    return ZoneModel(pos_m, yaw_deg, pitch_deg, roll_deg, res, fov_deg)


def frame_points(frame: dict[str, Any], default_min_range_m: float = 0.0) -> list[Vec]:
    """Body-frame points of the valid zones of a `tof.frame` payload (needs its §5.1 fields `pose`, `fov_deg`, `max_range_m`).

    Uses the frame's own `min_range_m` when present. The API uses this; the service builds the same points from its config.
    """
    pose = frame["pose"]
    model = model_for(
        tuple(float(v) for v in pose["pos_m"]), float(pose["yaw_deg"]), float(pose["pitch_deg"]), float(pose["roll_deg"]),
        int(frame["res"]), tuple(float(v) for v in frame["fov_deg"]),
    )  # fmt: skip
    return model.points(frame["distance_mm"], frame["status"], float(frame.get("min_range_m", default_min_range_m)), float(frame["max_range_m"]))


def horizontal_distance(point: Vec) -> float:
    return math.hypot(point[0], point[1])


def sector_min_m(points: Sequence[Vec], band_m: float) -> float | None:
    """Smallest horizontal distance (from the reference point) of the points whose height is within +-band_m, or None."""
    best = None
    for p in points:
        if abs(p[2]) <= band_m:
            d = horizontal_distance(p)
            if best is None or d < best:
                best = d
    return best


def vertical_min_m(points: Sequence[Vec], kind: str) -> float | None:
    """Nearest valid distance above ('up': smallest height > 0) or below ('down': smallest depth > 0) the reference point."""
    best = None
    for p in points:
        d = p[2] if kind == "up" else -p[2]
        if d > 0 and (best is None or d < best):
            best = d
    return best
