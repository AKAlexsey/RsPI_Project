"""Wi-Fi guard settings: process environment > env file > built-in default.

Under systemd the unit loads /etc/swarm/wifi_guard.env (written by the `wifi_guard` role) into the environment, so the
daemon sees it as environment. The CLI reads the same file itself, so it also works when started by hand.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from swarm import config
from swarm.wifi_guard import logic

DEFAULT_ENV_FILE = "/etc/swarm/wifi_guard.env"


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    mode_file: str
    state_file: str
    unit: str
    mavlink_host: str
    mavlink_port: int
    gpio_chip: str
    jumper_gpio: int
    disarm_delay_s: float
    heartbeat_timeout_s: float
    poll_s: float
    state_stale_s: float
    rfkill_binary: str
    rfkill_type: str

    @property
    def logic_config(self) -> logic.Config:
        return logic.Config(disarm_delay_s=self.disarm_delay_s, heartbeat_timeout_s=self.heartbeat_timeout_s)


# attribute, environment variable, built-in default (its type is the type of the value)
FIELDS: tuple[tuple[str, str, Any], ...] = (
    ("mode_file", "WIFI_GUARD_MODE_FILE", "/etc/swarm/wifi_guard.mode"),
    ("state_file", "WIFI_GUARD_STATE_FILE", "/run/swarm-wifi-guard/state.json"),
    ("unit", "WIFI_GUARD_UNIT", "swarm-wifi-guard.service"),
    ("mavlink_host", "WIFI_GUARD_MAVLINK_HOST", "127.0.0.1"),
    ("mavlink_port", "WIFI_GUARD_MAVLINK_PORT", 14552),
    ("gpio_chip", "WIFI_GUARD_GPIO_CHIP", "gpiochip0"),
    ("jumper_gpio", "WIFI_GUARD_JUMPER_GPIO", 26),
    ("disarm_delay_s", "WIFI_GUARD_DISARM_DELAY_S", 10.0),
    ("heartbeat_timeout_s", "WIFI_GUARD_HEARTBEAT_TIMEOUT_S", 3.0),
    ("poll_s", "WIFI_GUARD_POLL_S", 0.5),
    ("state_stale_s", "WIFI_GUARD_STATE_STALE_S", 10.0),
    ("rfkill_binary", "WIFI_GUARD_RFKILL_BINARY", "/usr/sbin/rfkill"),
    ("rfkill_type", "WIFI_GUARD_RFKILL_TYPE", "wifi"),
)


def resolve(environ: Mapping[str, str] | None = None) -> Settings:
    environ = os.environ if environ is None else environ
    env_file = config.parse_env_file(environ.get("WIFI_GUARD_ENV_FILE", DEFAULT_ENV_FILE))
    values: dict[str, Any] = {}
    for attr, name, default in FIELDS:
        raw = environ.get(name) or env_file.get(name) or default
        try:
            values[attr] = type(default)(raw)
        except (TypeError, ValueError):
            raise SettingsError(f"{name}: {raw!r} is not a valid {type(default).__name__}") from None
    if values["poll_s"] <= 0:
        raise SettingsError("WIFI_GUARD_POLL_S must be > 0")
    for attr, name in (("disarm_delay_s", "WIFI_GUARD_DISARM_DELAY_S"), ("heartbeat_timeout_s", "WIFI_GUARD_HEARTBEAT_TIMEOUT_S")):
        if values[attr] < 0:
            raise SettingsError(f"{name} must be >= 0")
    if not 0 < values["mavlink_port"] < 65536:
        raise SettingsError("WIFI_GUARD_MAVLINK_PORT must be 1..65535")
    if values["jumper_gpio"] < 0:
        raise SettingsError("WIFI_GUARD_JUMPER_GPIO must be >= 0")
    return Settings(**values)


def read_mode(path: str) -> str | None:
    """The mode word in `path`; None if the file is missing or holds anything but off/monitor/enforce."""
    try:
        text = open(path, encoding="utf-8").read().strip()  # noqa: SIM115 - one-shot read
    except OSError:
        return None
    return text if text in logic.MODES else None
