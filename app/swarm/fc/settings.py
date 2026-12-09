"""swarm-fc settings: process environment > /etc/swarm/fc.env > /etc/swarm/drone.env > the built-in default.

The systemd unit loads `drone.env` and `fc.env` (EnvironmentFile), so the process environment normally has everything. The two
files are read as a fallback for a manual run with the venv Python. `fc.env` is rendered by the `fc_control` role from the
inventory; its defaults are the inventory defaults (`fc_telemetry_rates_hz`, the limits), and a test keeps the
built-in defaults below equal to them.
"""

from __future__ import annotations

import os
import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from swarm import config, mavlink_link

DEFAULT_ENV_FILE = "/etc/swarm/fc.env"
DEFAULT_CONTROL_MODE_FILE = "/etc/swarm/fc_control.mode"   # the control mode itself lives there (D5), not in fc.env
ENV_FILE_VAR = "FC_ENV_FILE"

CONTROL_MODES = ("pilot", "follower")
RATE_MAX_HZ = 50.0

# The topics that have a configurable rate (contract §4.1). `fc.event` is on event and `fc.service` is 1 Hz by contract (§7).
RATE_TOPICS = ("status", "attitude", "local_position", "lidar_altitude", "flow", "battery", "gps")
DEFAULT_RATES_HZ = MappingProxyType({
    "status": 2.0, "attitude": 10.0, "local_position": 10.0, "lidar_altitude": 10.0, "flow": 5.0, "battery": 1.0, "gps": 1.0,
})


def rate_env_name(topic: str) -> str:
    return f"FC_RATE_{topic.upper()}_HZ"


class SettingsError(ValueError):
    """An invalid value in the environment or an env file."""


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    sysid: int
    rates_hz: Mapping[str, float]       # topic -> Hz (0 = the topic is off and its FC stream is not requested)
    ekf_rate_hz: float                  # EKF_STATUS_REPORT, only used for `fc.local_position.valid`
    heartbeat_timeout_s: float          # no autopilot heartbeat for this long -> connected = false
    flow_min_quality: int               # `fc.flow.valid` = quality >= this
    control_mode_file: str              # one line, pilot | follower; re-read while running (swarm.fc.control_mode), reported in fc.status
    max_speed_mps: float
    max_climb_mps: float
    max_alt_m: float
    max_yaw_rate_dps: float
    setpoint_timeout_s: float           # no set_velocity/set_altitude refresh for this long -> hold once, then silence
    setpoint_rate_hz: float             # rate of the SET_POSITION_TARGET_LOCAL_NED stream
    lease_ttl_default_s: float          # lease TTL when `acquire` has no ttl_s
    alt_kp: float                       # gain of the Pi-side altitude controller (1/s)
    gripper_ack_timeout_s: float        # wait for the gripper COMMAND_ACK
    obstacle_rate_hz: float             # track D: N5 - OBSTACLE_DISTANCE send rate (swarm.fc.obstacles)
    obstacle_stale_s: float             # tof.obstacles older than this (since swarm-fc received it) is not sent
    obstacles_enabled: bool             # false: no tof subscriber and never an OBSTACLE_DISTANCE

    def limits(self) -> dict[str, float]:
        """The `limits` object of `fc.status` (contract §4.1)."""
        return {
            "max_speed_mps": self.max_speed_mps,
            "max_climb_mps": self.max_climb_mps,
            "max_alt_m": self.max_alt_m,
            "max_yaw_rate_dps": self.max_yaw_rate_dps,
        }


# attribute, environment variable, built-in default (its type converts the text)
SCALARS: tuple[tuple[str, str, object], ...] = (
    ("host", "FC_UDP_HOST", "127.0.0.1"),
    ("port", "FC_UDP_PORT", 14551),                # the mavlink-router endpoint `swarm`; drone.env has it as FC_UDP_PORT
    ("ekf_rate_hz", "FC_EKF_RATE_HZ", 2.0),
    ("heartbeat_timeout_s", "FC_HEARTBEAT_TIMEOUT_S", 3.0),
    ("flow_min_quality", "FC_FLOW_MIN_QUALITY", 1),
    ("control_mode_file", "FC_CONTROL_MODE_FILE", DEFAULT_CONTROL_MODE_FILE),
    ("max_speed_mps", "FC_MAX_SPEED_MPS", 0.5),
    ("max_climb_mps", "FC_MAX_CLIMB_MPS", 0.3),
    ("max_alt_m", "FC_MAX_ALT_M", 1.5),
    ("max_yaw_rate_dps", "FC_MAX_YAW_RATE_DPS", 45.0),
    ("setpoint_timeout_s", "FC_SETPOINT_TIMEOUT_S", 0.5),
    ("setpoint_rate_hz", "FC_SETPOINT_RATE_HZ", 10.0),
    ("lease_ttl_default_s", "FC_LEASE_TTL_DEFAULT_S", 1.0),
    ("alt_kp", "FC_ALT_KP", 0.8),
    ("gripper_ack_timeout_s", "FC_GRIPPER_ACK_TIMEOUT_S", 2.0),
    ("obstacle_rate_hz", "FC_OBSTACLE_RATE_HZ", 10.0),             # track D: N5
    ("obstacle_stale_s", "FC_OBSTACLE_STALE_S", 0.5),              # the contract's `stale_after` of tof.obstacles
)
OBSTACLES_ENABLED_ENV = "FC_OBSTACLES_ENABLED"      # a bool is not in SCALARS: bool("false") would be True
OBSTACLES_ENABLED_DEFAULT = True
BOOLEANS = {"true": True, "1": True, "yes": True, "on": True, "false": False, "0": False, "no": False, "off": False}

# Checked ranges of the D4 knobs, inclusive: attribute -> (low, high). Same numbers as the asserts of the `fc_control` role.
# `alt_kp` is the exception: it must be > 0 (see `resolve`), the low bound here is only used for the message.
RANGES = MappingProxyType({
    "setpoint_timeout_s": (0.2, 1.0),
    "setpoint_rate_hz": (2.0, 50.0),
    "lease_ttl_default_s": (0.2, 2.0),
    "alt_kp": (0.0, 5.0),
    "gripper_ack_timeout_s": (0.1, 2.0),
    "obstacle_rate_hz": (1.0, 20.0),
    "obstacle_stale_s": (0.1, 2.0),
})


def resolve(environ: Mapping[str, str] | None = None) -> Settings:
    """Settings from `environ` (default: the process environment) and the two env files. Raises SettingsError."""
    environ = os.environ if environ is None else environ
    drone_env = config.parse_env_file(environ.get("SWARM_ENV_FILE", config.DEFAULT_ENV_FILE))
    fc_env = config.parse_env_file(environ.get(ENV_FILE_VAR, DEFAULT_ENV_FILE))

    def lookup(name: str, default: object) -> object:
        for source in (environ, fc_env, drone_env):
            raw = source.get(name)
            if raw is not None and raw.strip() != "":
                return raw.strip()
        return default

    values: dict[str, object] = {}
    for attr, name, default in SCALARS:
        raw = lookup(name, default)
        try:
            values[attr] = type(default)(raw)
        except (TypeError, ValueError):
            raise SettingsError(f"{name}: {raw!r} is not a valid {type(default).__name__}") from None

    raw_enabled = str(lookup(OBSTACLES_ENABLED_ENV, OBSTACLES_ENABLED_DEFAULT)).lower()
    if raw_enabled not in BOOLEANS:
        raise SettingsError(f"{OBSTACLES_ENABLED_ENV}: {raw_enabled!r} is not true or false")
    values["obstacles_enabled"] = BOOLEANS[raw_enabled]

    rates: dict[str, float] = {}
    for topic in RATE_TOPICS:
        name = rate_env_name(topic)
        raw = lookup(name, DEFAULT_RATES_HZ[topic])
        try:
            rates[topic] = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise SettingsError(f"{name}: {raw!r} is not a number") from None
        if not 0 <= rates[topic] <= RATE_MAX_HZ:
            raise SettingsError(f"{name}: {rates[topic]} is outside 0..{RATE_MAX_HZ:g} Hz")
    if rates["status"] <= 0:
        raise SettingsError(f"{rate_env_name('status')} must be > 0 (fc.status is also the periodic state report)")

    try:
        sysid = mavlink_link.vehicle_sysid({mavlink_link.SYSID_ENV: str(lookup(mavlink_link.SYSID_ENV, ""))})
    except ValueError as exc:
        raise SettingsError(str(exc)) from None

    port = int(values["port"])  # type: ignore[call-overload]
    if not 1 <= port <= 65535:
        raise SettingsError(f"FC_UDP_PORT: {port} is outside 1..65535")
    for attr in ("max_speed_mps", "max_climb_mps", "max_alt_m", "max_yaw_rate_dps", "heartbeat_timeout_s"):
        if not math.isfinite(float(values[attr])) or float(values[attr]) <= 0:  # type: ignore[arg-type]
            raise SettingsError(f"{attr} must be > 0")
    for attr, (low, high) in RANGES.items():
        value, name = float(values[attr]), next(n for a, n, _ in SCALARS if a == attr)  # type: ignore[arg-type]
        if not math.isfinite(value) or value > high or (value <= low if attr == "alt_kp" else value < low):
            bound = f"> {low:g}" if attr == "alt_kp" else f">= {low:g}"
            raise SettingsError(f"{name}: {values[attr]!r} must be finite, {bound} and <= {high:g}")
    if not math.isfinite(float(values["ekf_rate_hz"])) or not 0 < float(values["ekf_rate_hz"]) <= RATE_MAX_HZ:  # type: ignore[arg-type]
        raise SettingsError(f"FC_EKF_RATE_HZ must be in (0, {RATE_MAX_HZ:g}]")
    if not 0 <= int(values["flow_min_quality"]) <= 255:  # type: ignore[call-overload]
        raise SettingsError("FC_FLOW_MIN_QUALITY must be in 0..255")

    return Settings(sysid=sysid, rates_hz=MappingProxyType(rates), **values)  # type: ignore[arg-type]
