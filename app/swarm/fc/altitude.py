"""The Pi-side vertical controller of `set_altitude` (D4): a clamped proportional climb rate. Pure function, no I/O."""

from __future__ import annotations


def climb_rate(alt_target_m: float, alt_m: float, kp: float, climb_mps: float) -> float:
    """`up` in m/s (positive = climb): `kp * (alt_target - alt_m)`, cut to +-`climb_mps`. `alt_m` must be a valid estimate."""
    return max(-climb_mps, min(climb_mps, kp * (alt_target_m - alt_m)))
