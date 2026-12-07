"""swarm-comm settings: process environment > /etc/swarm/esp32.env > /etc/swarm/drone.env > built-in default.

The systemd unit loads drone.env and esp32.env (rendered by the `esp32` role), so the environment normally has everything; a
hand-started service falls back to parsing the files. The mesh knobs are the fields of UART `mesh_config` (docs/contracts/
esp32_uart_protocol.md §8.1); the built-in defaults are the firmware's own.

A value that cannot be parsed is a `SettingsError` (the service then reports `error` and keeps answering commands). A mesh knob
that is out of range, or a `peer_timeout_ms` below 2 x `announce_ms`, is only a *problem*: swarm-comm still runs, but it does
not send `mesh_config` (the firmware keeps its defaults) and reports `degraded`. The same holds for the UWB knobs
(`ESP32_UWB_*`, docs/contracts/uwb_ranging.md §5, track E: U5), plus `guard_ms` < `slot_ms / 2`; `ESP32_UWB_REQUIRE` is not a
firmware field (see `CommSettings.uwb_require`).
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, fields

from swarm import config
from swarm.esp32 import protocol

DEFAULT_ESP32_ENV_FILE = "/etc/swarm/esp32.env"
DEFAULT_PORT = "/dev/serial0"

# env name, field, accepted range (contract §8.1)
MESH_KNOBS: tuple[tuple[str, str, tuple[int, int]], ...] = (
    ("ESP32_MESH_CHANNEL", "channel", (1, 13)),
    ("ESP32_MESH_TX_POWER_DBM", "tx_power_dbm", (2, 20)),
    ("ESP32_MESH_STATE_HZ", "state_hz", (1, 10)),
    ("ESP32_MESH_STATE_MAX_AGE_MS", "state_max_age_ms", (100, 5000)),
    ("ESP32_MESH_PEER_TIMEOUT_MS", "peer_timeout_ms", (1000, 10000)),
    ("ESP32_MESH_ANNOUNCE_MS", "announce_ms", (200, 5000)),
)

# track E: U5 - env name, field, accepted range (docs/contracts/uwb_ranging.md §5). `channel` is 5 or 9 (checked separately).
UWB_INT_KNOBS: tuple[tuple[str, str, tuple[int, int]], ...] = (
    ("ESP32_UWB_CHANNEL", "channel", (5, 9)),
    ("ESP32_UWB_SLOT_MS", "slot_ms", (5, 50)),
    ("ESP32_UWB_GUARD_MS", "guard_ms", (1, 10)),
    ("ESP32_UWB_SCHED_MS", "sched_ms", (200, 5000)),
    ("ESP32_UWB_REPLY_DELAY_US", "reply_delay_us", (500, 5000)),
    ("ESP32_UWB_ANT_DELAY", "ant_delay", (15000, 17500)),
    ("ESP32_UWB_FILTER_N", "filter_n", (1, 15)),
    ("ESP32_UWB_REPORT_HZ", "report_hz", (1, 5)),
)
UWB_FLOAT_KNOBS: tuple[tuple[str, str, tuple[float, float]], ...] = (
    ("ESP32_UWB_GATE_M", "gate_m", (0.1, 10.0)),
    ("ESP32_UWB_MAX_RANGE_M", "max_range_m", (5.0, 60.0)),
)
UWB_CHANNELS = (5, 9)
UWB_ENABLE_ENV = "ESP32_UWB_ENABLE"
UWB_REQUIRE_ENV = "ESP32_UWB_REQUIRE"
_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


class SettingsError(ValueError):
    """An unparsable value in the environment or an env file."""


@dataclass(frozen=True)
class MeshConfig:
    """The fields of `mesh_config`. The defaults are the firmware defaults (contract §8.1)."""

    channel: int = 1
    tx_power_dbm: int = 8
    state_hz: int = 5
    state_max_age_ms: int = 500
    peer_timeout_ms: int = 3000
    announce_ms: int = 1000

    def as_fields(self) -> dict[str, int]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def problems(self) -> list[str]:
        """Why the firmware would refuse this configuration (empty = fine)."""
        found = []
        for env_name, name, (low, high) in MESH_KNOBS:
            value = getattr(self, name)
            if not low <= value <= high:
                found.append(f"{env_name}={value} is outside {low}..{high}")
        if self.peer_timeout_ms < 2 * self.announce_ms:
            found.append(f"peer_timeout_ms ({self.peer_timeout_ms}) must be at least 2 x announce_ms ({self.announce_ms})")
        return found


@dataclass(frozen=True)
class UwbConfig:
    """The fields of `uwb_config`. The defaults are the contract's own (uwb_ranging.md §5); `ant_delay` is per board (U3)."""

    enable: bool = True
    channel: int = 9
    slot_ms: int = 10
    guard_ms: int = 2
    sched_ms: int = 1000
    reply_delay_us: int = 1500
    ant_delay: int = 16385
    filter_n: int = 5
    gate_m: float = 1.0
    max_range_m: float = 60.0
    report_hz: int = 5

    def as_fields(self) -> dict[str, int | float | bool]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def problems(self) -> list[str]:
        """Why the firmware would refuse this configuration (empty = fine)."""
        found = []
        for env_name, name, (low, high) in (*UWB_INT_KNOBS, *UWB_FLOAT_KNOBS):
            value = getattr(self, name)
            if not low <= value <= high:
                found.append(f"{env_name}={value} is outside {low}..{high}")
        if self.channel not in UWB_CHANNELS:
            found.append(f"ESP32_UWB_CHANNEL={self.channel} must be one of {UWB_CHANNELS}")
        if self.guard_ms >= self.slot_ms / 2:
            found.append(f"guard_ms ({self.guard_ms}) must be below slot_ms / 2 ({self.slot_ms / 2:g})")
        return found


@dataclass(frozen=True)
class CommSettings:
    port: str = DEFAULT_PORT
    baud: int = protocol.BAUD_NORMAL
    drone_id: str | None = None  # DRONE_ID from drone.env; None = unknown, so the id of the ESP32 is not checked
    mesh: MeshConfig = MeshConfig()
    uwb: UwbConfig = UwbConfig()  # track E: U5
    uwb_require: bool = False  # ESP32_UWB_REQUIRE: a missing UWB module makes `esp32.service` degraded
    problems: tuple[str, ...] = ()  # non-fatal: reported in `esp32.service` detail

    @property
    def send_mesh_config(self) -> bool:
        return not self.mesh.problems()

    @property
    def send_uwb_config(self) -> bool:
        return not self.uwb.problems()


def _int(name: str, raw: str) -> int:
    try:
        return int(str(raw).strip(), 10)
    except ValueError:
        raise SettingsError(f"{name}: {raw!r} is not an integer") from None


def _float(name: str, raw: str) -> float:
    try:
        value = float(str(raw).strip())
    except ValueError:
        raise SettingsError(f"{name}: {raw!r} is not a number") from None
    if not math.isfinite(value):
        raise SettingsError(f"{name}: {raw!r} is not a finite number")
    return value


def _bool(name: str, raw: str) -> bool:
    text = str(raw).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise SettingsError(f"{name}: {raw!r} is not a boolean (true/false)")


def load(environ: Mapping[str, str] | None = None) -> CommSettings:
    environ = os.environ if environ is None else environ
    drone_env = config.parse_env_file(environ.get("SWARM_ENV_FILE", config.DEFAULT_ENV_FILE))
    esp32_env = config.parse_env_file(environ.get("ESP32_ENV_FILE", DEFAULT_ESP32_ENV_FILE))

    def get(name: str) -> str | None:
        return environ.get(name) or esp32_env.get(name) or drone_env.get(name) or None

    knobs = {}
    defaults = MeshConfig()
    for env_name, name, _range in MESH_KNOBS:
        raw = get(env_name)
        knobs[name] = getattr(defaults, name) if raw is None else _int(env_name, raw)
    mesh = MeshConfig(**knobs)

    # track E: U5 - the UWB knobs, same rules as the mesh ones
    uwb_defaults = UwbConfig()
    uwb_knobs: dict[str, int | float | bool] = {}
    raw = get(UWB_ENABLE_ENV)
    uwb_knobs["enable"] = uwb_defaults.enable if raw is None else _bool(UWB_ENABLE_ENV, raw)
    for env_name, name, _range in UWB_INT_KNOBS:
        raw = get(env_name)
        uwb_knobs[name] = getattr(uwb_defaults, name) if raw is None else _int(env_name, raw)
    for env_name, name, _range in UWB_FLOAT_KNOBS:
        raw = get(env_name)
        uwb_knobs[name] = getattr(uwb_defaults, name) if raw is None else _float(env_name, raw)
    uwb = UwbConfig(**uwb_knobs)  # type: ignore[arg-type]
    raw = get(UWB_REQUIRE_ENV)
    uwb_require = False if raw is None else _bool(UWB_REQUIRE_ENV, raw)

    baud_raw = get("ESP32_BAUD")
    baud = protocol.BAUD_NORMAL if baud_raw is None else _int("ESP32_BAUD", baud_raw)
    if baud <= 0:
        raise SettingsError(f"ESP32_BAUD: {baud} must be positive")
    drone_id = get("DRONE_ID")
    problems = [f"mesh settings: {p}" for p in mesh.problems()]
    problems += [f"uwb settings: {p}" for p in uwb.problems()]
    if drone_id is not None and not protocol.valid_id(drone_id):
        problems.append(f"DRONE_ID {drone_id!r} is not a valid id ({protocol.ID_PATTERN.pattern})")
    return CommSettings(port=get("ESP32_PORT") or DEFAULT_PORT, baud=baud, drone_id=drone_id, mesh=mesh, uwb=uwb, uwb_require=uwb_require, problems=tuple(problems))
