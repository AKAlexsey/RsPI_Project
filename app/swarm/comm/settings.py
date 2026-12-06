"""swarm-comm settings: process environment > /etc/swarm/esp32.env > /etc/swarm/drone.env > built-in default.

The systemd unit loads drone.env and esp32.env (rendered by the `esp32` role), so the environment normally has everything; a
hand-started service falls back to parsing the files. The mesh knobs are the fields of UART `mesh_config` (docs/contracts/
esp32_uart_protocol.md §8.1); the built-in defaults are the firmware's own.

A value that cannot be parsed is a `SettingsError` (the service then reports `error` and keeps answering commands). A mesh knob
that is out of range, or a `peer_timeout_ms` below 2 x `announce_ms`, is only a *problem*: swarm-comm still runs, but it does
not send `mesh_config` (the firmware keeps its defaults) and reports `degraded`.
"""

from __future__ import annotations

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
class CommSettings:
    port: str = DEFAULT_PORT
    baud: int = protocol.BAUD_NORMAL
    drone_id: str | None = None  # DRONE_ID from drone.env; None = unknown, so the id of the ESP32 is not checked
    mesh: MeshConfig = MeshConfig()
    problems: tuple[str, ...] = ()  # non-fatal: reported in `esp32.service` detail

    @property
    def send_mesh_config(self) -> bool:
        return not self.mesh.problems()


def _int(name: str, raw: str) -> int:
    try:
        return int(str(raw).strip(), 10)
    except ValueError:
        raise SettingsError(f"{name}: {raw!r} is not an integer") from None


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

    baud_raw = get("ESP32_BAUD")
    baud = protocol.BAUD_NORMAL if baud_raw is None else _int("ESP32_BAUD", baud_raw)
    if baud <= 0:
        raise SettingsError(f"ESP32_BAUD: {baud} must be positive")
    drone_id = get("DRONE_ID")
    problems = [f"mesh settings: {p}" for p in mesh.problems()]
    if drone_id is not None and not protocol.valid_id(drone_id):
        problems.append(f"DRONE_ID {drone_id!r} is not a valid id ({protocol.ID_PATTERN.pattern})")
    return CommSettings(port=get("ESP32_PORT") or DEFAULT_PORT, baud=baud, drone_id=drone_id, mesh=mesh, problems=tuple(problems))
