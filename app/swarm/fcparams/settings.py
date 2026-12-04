"""fc-params settings: CLI flag > process environment > /etc/swarm/fc_params.env > /etc/swarm/drone.env > built-in default.

/etc/swarm/fc_params.env is written by the `fc_params` role, FC_SYSID comes from drone.env (written by `common`). Both are
optional, so the tool also runs on a laptop with only flags.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from swarm import config

DEFAULT_ENV_FILE = "/etc/swarm/fc_params.env"
DEFAULT_REBOOT_PATTERNS = (
    "SERIAL*_PROTOCOL", "SERIAL*_BAUD", "FLOW_TYPE", "RNGFND*_TYPE", "PRX*_TYPE", "GRIP_ENABLE", "EK3_SRC*", "MAV_SYSID",
    "SYSID_THISMAV",
)
MAVLINK_SYSID_MIN, MAVLINK_SYSID_MAX = 1, 254  # 0 is broadcast, 255 is reserved for ground stations


class SettingsError(ValueError):
    """An invalid value from a flag or an env file (exit 2)."""


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    sysid: int
    connect_timeout: float
    heartbeat_max_age: float
    dump_timeout: float
    idle_timeout: float
    read_timeout: float
    retries: int
    backup_dir: str
    backup_keep: int
    reboot_patterns: tuple[str, ...]
    wanted: str
    json: bool


# flag attribute, environment variable, built-in default (its type converts the text)
FIELDS: tuple[tuple[str, str, Any], ...] = (
    ("host", "FC_PARAMS_HOST", "127.0.0.1"),
    ("port", "FC_PARAMS_PORT", 14554),
    ("sysid", "FC_SYSID", 1),
    ("connect_timeout", "FC_PARAMS_CONNECT_TIMEOUT", 5.0),
    ("heartbeat_max_age", "FC_PARAMS_HEARTBEAT_MAX_AGE", 3.0),
    ("dump_timeout", "FC_PARAMS_DUMP_TIMEOUT", 90.0),
    ("idle_timeout", "FC_PARAMS_IDLE_TIMEOUT", 2.0),
    ("read_timeout", "FC_PARAMS_READ_TIMEOUT", 1.0),
    ("retries", "FC_PARAMS_RETRIES", 5),
    ("backup_dir", "FC_PARAMS_BACKUP_DIR", "/var/lib/swarm/fc-params/backups"),
    ("backup_keep", "FC_PARAMS_BACKUP_KEEP", 20),
    ("wanted", "FC_PARAMS_WANTED", ""),
)
REBOOT_PATTERNS_ENV = "FC_PARAMS_REBOOT_PATTERNS"  # comma separated fnmatch patterns


def resolve(flags: Mapping[str, Any], environ: Mapping[str, str] | None = None) -> Settings:
    """`flags` holds only the options the user actually gave (None / missing = not given)."""
    environ = os.environ if environ is None else environ
    drone_env = config.parse_env_file(environ.get("SWARM_ENV_FILE", config.DEFAULT_ENV_FILE))
    tool_env = config.parse_env_file(environ.get("FC_PARAMS_ENV_FILE", DEFAULT_ENV_FILE))

    values: dict[str, Any] = {}
    for attr, name, default in FIELDS:
        raw: Any = flags.get(attr)
        if raw is None:
            raw = environ.get(name) or tool_env.get(name) or drone_env.get(name) or default
        try:
            values[attr] = type(default)(raw)
        except (TypeError, ValueError):
            raise SettingsError(f"{name}: {raw!r} is not a valid {type(default).__name__}") from None

    patterns = flags.get("reboot_pattern")
    if not patterns:
        text = environ.get(REBOOT_PATTERNS_ENV) or tool_env.get(REBOOT_PATTERNS_ENV)
        patterns = [p.strip() for p in text.split(",") if p.strip()] if text else list(DEFAULT_REBOOT_PATTERNS)

    if not MAVLINK_SYSID_MIN <= values["sysid"] <= MAVLINK_SYSID_MAX:
        raise SettingsError(f"sysid {values['sysid']}: expected {MAVLINK_SYSID_MIN}..{MAVLINK_SYSID_MAX}")
    if not 1 <= values["port"] <= 65535:
        raise SettingsError(f"port {values['port']}: expected 1..65535")
    for attr in ("connect_timeout", "heartbeat_max_age", "dump_timeout", "idle_timeout", "read_timeout"):
        if values[attr] <= 0:
            raise SettingsError(f"{attr} must be > 0")
    if values["retries"] < 1:
        raise SettingsError("retries must be >= 1")
    if values["backup_keep"] < 1:
        raise SettingsError("backup_keep must be >= 1")
    return Settings(reboot_patterns=tuple(patterns), json=bool(flags.get("json")), **values)
