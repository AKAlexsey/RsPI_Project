"""Safety clamps and argument checks of the movement commands (contract §4.2, safety rule 2). Pure functions: no I/O, no clock.

`set_velocity` / `set_altitude` arguments are checked here (`BadArg` names the argument) and cut to the limits. A clamp is not an
error: the functions return `(applied, clamped)` and the command reply says `"clamped": clamped`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from swarm.bus import BadArg


@dataclass(frozen=True)
class Limits:
    max_speed_mps: float
    max_climb_mps: float
    max_alt_m: float
    max_yaw_rate_dps: float

    @classmethod
    def from_settings(cls, st: Any) -> Limits:
        """From `swarm.fc.settings.Settings` (anything with the four `max_*` attributes)."""
        return cls(st.max_speed_mps, st.max_climb_mps, st.max_alt_m, st.max_yaw_rate_dps)


def number(args: Mapping[str, Any], name: str, default: float | None = None) -> float:
    """A finite number (int or float, not a bool, not a string). Missing -> `default`, or `BadArg` when there is none."""
    if name not in args or args[name] is None:
        if default is None:
            raise BadArg(msg=f"{name} is required")
        return default
    value = args[name]
    try:
        result = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else math.nan
    except OverflowError:                                # an int too big for a float
        result = math.nan
    if not math.isfinite(result):
        raise BadArg(msg=f"{name} must be a finite number")
    return result


def velocity(args: Mapping[str, Any], limits: Limits, alt_m: float | None) -> tuple[dict[str, float], bool]:
    """`set_velocity`: validated and clamped (body frame, forward/right/up in m/s, yaw_rate in deg/s).

    `alt_m` is the valid altitude estimate or None. With no estimate, or at/above `max_alt_m`, a positive `up` becomes 0.
    """
    forward, right, up = number(args, "forward"), number(args, "right"), number(args, "up")
    yaw_rate = number(args, "yaw_rate", 0.0)
    clamped = False

    speed = math.hypot(forward, right)
    if speed > limits.max_speed_mps:                     # scale, so the direction is kept
        scale = limits.max_speed_mps / speed
        forward, right, clamped = forward * scale, right * scale, True
    if abs(up) > limits.max_climb_mps:
        up, clamped = math.copysign(limits.max_climb_mps, up), True
    if abs(yaw_rate) > limits.max_yaw_rate_dps:
        yaw_rate, clamped = math.copysign(limits.max_yaw_rate_dps, yaw_rate), True
    if up > 0 and (alt_m is None or not math.isfinite(alt_m) or alt_m >= limits.max_alt_m):
        up, clamped = 0.0, True
    return {"forward": forward, "right": right, "up": up, "yaw_rate": yaw_rate}, clamped


def altitude(args: Mapping[str, Any], limits: Limits) -> tuple[dict[str, float], bool]:
    """`set_altitude`: `alt_m` >= 0 (cut to `max_alt_m`), `climb_mps` > 0 (default and cut: `max_climb_mps`)."""
    alt_m = number(args, "alt_m")
    if alt_m < 0:
        raise BadArg(msg="alt_m must be >= 0")
    climb = number(args, "climb_mps", limits.max_climb_mps)
    if climb <= 0:
        raise BadArg(msg="climb_mps must be > 0")
    clamped = False
    if alt_m > limits.max_alt_m:
        alt_m, clamped = limits.max_alt_m, True
    if climb > limits.max_climb_mps:
        climb, clamped = limits.max_climb_mps, True
    return {"alt_m": alt_m, "climb_mps": climb}, clamped
