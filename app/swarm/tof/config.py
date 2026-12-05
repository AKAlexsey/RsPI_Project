"""Loader and validator of /etc/swarm/tof.yaml, the runtime configuration of swarm-tof (task plan N4 §2).

Pure Python (PyYAML only): no hardware, no zmq. The Ansible role `tof` renders the file from the inventory
(`tof_sensors`, `tof_defaults`, ...) and validates it with this module before installing it:

    python -m swarm.tof.config [--file F] [--quiet]     # exit 0 valid, 1 invalid (problems on stderr)

Rules: every key is checked and an unknown key is an error (a typo must not be ignored); all problems are reported at
once. Per sensor the file holds the merged effective values: name, channel, enabled, pos_m, yaw_deg, pitch_deg,
roll_deg (the pose, contract §5.1), res, hz, fov_deg, max_range_m, min_range_m. Nothing here is specific to a channel.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CONFIG_VERSION = 1
DEFAULT_PATH = "/etc/swarm/tof.yaml"
MAX_RES4_HZ = 60  # VL53L5CX driver limits: 1..60 Hz at 4x4, 1..15 Hz at 8x8
MAX_RES8_HZ = 15
MUX_CHANNELS = 8

TOP_KEYS = (
    "version", "i2c_bus", "mux_addr", "obstacle_band_m", "obstacles_hz", "retry_s", "init_timeout_s", "init_attempts",
    "max_i2c_errors", "sensors",
)  # fmt: skip
SENSOR_KEYS = (
    "name", "channel", "enabled", "pos_m", "yaw_deg", "pitch_deg", "roll_deg", "res", "hz", "fov_deg", "max_range_m",
    "min_range_m",
)  # fmt: skip


class ConfigError(Exception):
    """The config is unusable. `problems` lists every finding (one line each)."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class SensorConfig:
    index: int  # position in the configured list, disabled entries included (contract §5.1: indices never shift)
    name: str
    channel: int
    enabled: bool
    pos_m: tuple[float, float, float]  # [forward, right, up] from the reference point
    yaw_deg: float
    pitch_deg: float
    roll_deg: float
    res: int  # zones per side: 4 or 8
    hz: int
    fov_deg: tuple[float, float]  # [horizontal, vertical]
    max_range_m: float
    min_range_m: float


@dataclass(frozen=True)
class TofConfig:
    i2c_bus: int
    mux_addr: int
    obstacle_band_m: float
    obstacles_hz: float
    retry_s: float
    init_timeout_s: float
    init_attempts: int
    max_i2c_errors: int
    sensors: tuple[SensorConfig, ...]

    @property
    def enabled_sensors(self) -> tuple[SensorConfig, ...]:
        return tuple(s for s in self.sensors if s.enabled)


# ---------------------------------------------------------------------------------------------------- validation


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class _Checker:
    """Collects problems while the values are converted; `where` names the entry for the message."""

    def __init__(self) -> None:
        self.problems: list[str] = []

    def bad(self, where: str, key: str, why: str) -> None:
        self.problems.append(f"{where}: {key}: {why}")

    def number(self, data: dict, where: str, key: str, *, low: float | None = None, high: float | None = None,
               low_open: bool = False) -> float | None:  # fmt: skip
        value = data.get(key)
        if not _is_number(value) or not math.isfinite(value):
            self.bad(where, key, f"must be a finite number, got {value!r}")
            return None
        if low is not None and (value <= low if low_open else value < low):
            self.bad(where, key, f"must be {'>' if low_open else '>='} {low:g}, got {value!r}")
            return None
        if high is not None and value > high:
            self.bad(where, key, f"must be <= {high:g}, got {value!r}")
            return None
        return float(value)

    def integer(self, data: dict, where: str, key: str, *, low: int, high: int) -> int | None:
        value = data.get(key)
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, int) or isinstance(value, bool):
            self.bad(where, key, f"must be an integer, got {value!r}")
            return None
        if not low <= value <= high:
            self.bad(where, key, f"must be {low}..{high}, got {value!r}")
            return None
        return value

    def vector(self, data: dict, where: str, key: str, size: int, *, low: float | None = None, high: float | None = None,
               low_open: bool = False) -> tuple[float, ...] | None:  # fmt: skip
        value = data.get(key)
        if not isinstance(value, (list, tuple)) or len(value) != size:
            self.bad(where, key, f"must be a list of {size} numbers, got {value!r}")
            return None
        out = []
        for item in value:
            if not _is_number(item) or not math.isfinite(item):
                self.bad(where, key, f"must hold finite numbers only, got {item!r}")
                return None
            if low is not None and (item <= low if low_open else item < low) or high is not None and item > high:
                self.bad(where, key, f"values must be within {low if low is not None else '-inf'}..{high if high is not None else 'inf'}, got {item!r}")
                return None
            out.append(float(item))
        return tuple(out)

    def keys(self, data: dict, where: str, allowed: tuple[str, ...]) -> None:
        for key in data:
            if key not in allowed:
                self.problems.append(f"{where}: unknown key {key!r} (allowed: {', '.join(allowed)})")
        for key in allowed:
            if key not in data:
                self.problems.append(f"{where}: missing key {key!r}")


def _parse_mux_addr(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return None
    return None


def _sensor(check: _Checker, index: int, raw: Any) -> SensorConfig | None:
    where = f"sensors[{index}]"
    if not isinstance(raw, dict):
        check.problems.append(f"{where}: must be a mapping, got {type(raw).__name__}")
        return None
    name = raw.get("name")
    if isinstance(name, str) and name:
        where = f"sensors[{index}] ({name})"
    before = len(check.problems)
    check.keys(raw, where, SENSOR_KEYS)
    if len(check.problems) > before:
        return None  # missing/unknown keys: the value checks would only repeat the same finding

    if not isinstance(name, str) or not name.strip() or len(name) > 32:
        check.bad(where, "name", f"must be a non-empty string of at most 32 characters, got {name!r}")
    channel = check.integer(raw, where, "channel", low=0, high=MUX_CHANNELS - 1)
    enabled = raw["enabled"]
    if not isinstance(enabled, bool):
        check.bad(where, "enabled", f"must be true or false, got {enabled!r}")
    pos = check.vector(raw, where, "pos_m", 3)
    yaw = check.number(raw, where, "yaw_deg", low=-180, high=180)
    pitch = check.number(raw, where, "pitch_deg", low=-90, high=90)
    roll = check.number(raw, where, "roll_deg")
    res = check.integer(raw, where, "res", low=4, high=8)
    if res is not None and res not in (4, 8):
        check.bad(where, "res", f"must be 4 or 8, got {res!r}")
        res = None
    hz = None
    if res is not None:
        hz = check.integer(raw, where, "hz", low=1, high=MAX_RES4_HZ if res == 4 else MAX_RES8_HZ)
    else:
        check.integer(raw, where, "hz", low=1, high=MAX_RES4_HZ)
    fov = check.vector(raw, where, "fov_deg", 2, low=0, high=180, low_open=True)
    max_range = check.number(raw, where, "max_range_m", low=0, low_open=True)
    min_range = check.number(raw, where, "min_range_m", low=0)
    if max_range is not None and min_range is not None and min_range >= max_range:
        check.bad(where, "min_range_m", f"must be below max_range_m ({max_range:g}), got {min_range:g}")
    if len(check.problems) > before:
        return None
    return SensorConfig(
        index=index, name=name, channel=channel, enabled=enabled, pos_m=pos, yaw_deg=yaw, pitch_deg=pitch,  # type: ignore[arg-type]
        roll_deg=roll, res=res, hz=hz, fov_deg=fov, max_range_m=max_range, min_range_m=min_range,  # type: ignore[arg-type]
    )  # fmt: skip


def validate(data: Any) -> TofConfig:
    """Turn the parsed YAML into a `TofConfig`, or raise `ConfigError` listing every problem."""
    check = _Checker()
    if not isinstance(data, dict):
        raise ConfigError([f"top level must be a mapping, got {type(data).__name__}"])
    check.keys(data, "config", TOP_KEYS)
    if data.get("version") != CONFIG_VERSION or isinstance(data.get("version"), bool):
        check.bad("config", "version", f"must be {CONFIG_VERSION}, got {data.get('version')!r}")

    bus = check.integer(data, "config", "i2c_bus", low=0, high=255) if "i2c_bus" in data else None
    mux = _parse_mux_addr(data.get("mux_addr")) if "mux_addr" in data else None
    if "mux_addr" in data and (mux is None or not 0x08 <= mux <= 0x77):
        check.bad("config", "mux_addr", f"must be an I2C address 0x08..0x77 (int or '0x70'), got {data.get('mux_addr')!r}")
    band = check.number(data, "config", "obstacle_band_m", low=0, low_open=True) if "obstacle_band_m" in data else None
    obs_hz = check.number(data, "config", "obstacles_hz", low=0, high=60, low_open=True) if "obstacles_hz" in data else None
    retry = check.number(data, "config", "retry_s", low=0, low_open=True) if "retry_s" in data else None
    init_timeout = check.number(data, "config", "init_timeout_s", low=0, low_open=True) if "init_timeout_s" in data else None
    attempts = check.integer(data, "config", "init_attempts", low=1, high=5) if "init_attempts" in data else None
    max_err = check.integer(data, "config", "max_i2c_errors", low=1, high=1000) if "max_i2c_errors" in data else None

    sensors: list[SensorConfig] = []
    raw_sensors = data.get("sensors")
    if "sensors" in data and not isinstance(raw_sensors, list):
        check.bad("config", "sensors", f"must be a list, got {type(raw_sensors).__name__}")
    elif isinstance(raw_sensors, list):
        for index, raw in enumerate(raw_sensors):
            sensor = _sensor(check, index, raw)
            if sensor is not None:
                sensors.append(sensor)
        seen_channels: dict[int, str] = {}
        seen_names: dict[str, int] = {}
        for sensor in sensors:
            if sensor.channel in seen_channels:
                check.problems.append(f"sensors[{sensor.index}] ({sensor.name}): channel {sensor.channel} is already used by {seen_channels[sensor.channel]}")
            seen_channels.setdefault(sensor.channel, sensor.name)
            if sensor.name in seen_names:
                check.problems.append(f"sensors[{sensor.index}]: name {sensor.name!r} is already used by sensors[{seen_names[sensor.name]}]")
            seen_names.setdefault(sensor.name, sensor.index)
    if check.problems:
        raise ConfigError(check.problems)
    return TofConfig(
        i2c_bus=bus, mux_addr=mux, obstacle_band_m=band, obstacles_hz=obs_hz, retry_s=retry,  # type: ignore[arg-type]
        init_timeout_s=init_timeout, init_attempts=attempts, max_i2c_errors=max_err, sensors=tuple(sensors),  # type: ignore[arg-type]
    )  # fmt: skip


def parse(text: str) -> TofConfig:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError([f"not valid YAML: {str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__}"]) from None
    return validate(data)


def load(path: str | os.PathLike[str]) -> TofConfig:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError([f"{path} does not exist (run `make setup` / the tof role)"]) from None
    except OSError as exc:
        raise ConfigError([f"cannot read {path}: {exc}"]) from None
    return parse(text)


def default_path() -> str:
    return os.environ.get("TOF_CONFIG", DEFAULT_PATH)


# ---------------------------------------------------------------------------------------------------- CLI


def describe(config: TofConfig) -> str:
    lines = [
        f"i2c bus {config.i2c_bus}, mux 0x{config.mux_addr:02x}, obstacles {config.obstacles_hz:g} Hz, band +-{config.obstacle_band_m:g} m, "
        f"retry {config.retry_s:g} s, init timeout {config.init_timeout_s:g} s x{config.init_attempts}, max I2C errors {config.max_i2c_errors}",
        f"{len(config.sensors)} sensors, {len(config.enabled_sensors)} enabled",
        f"{'#':>2} {'name':<10} {'ch':>2} {'on':<3} {'pos_m [fwd, right, up]':<26} {'yaw':>6} {'pitch':>6} {'roll':>6} {'res':>3} {'hz':>3} "
        f"{'fov':<11} {'range m':<11}",
    ]
    for s in config.sensors:
        pos = "[" + ", ".join(f"{v:g}" for v in s.pos_m) + "]"
        fov = f"{s.fov_deg[0]:g}x{s.fov_deg[1]:g}"
        rng = f"{s.min_range_m:g}..{s.max_range_m:g}"
        lines.append(
            f"{s.index:>2} {s.name:<10} {s.channel:>2} {'yes' if s.enabled else 'NO':<3} {pos:<26} {s.yaw_deg:>6g} {s.pitch_deg:>6g} "
            f"{s.roll_deg:>6g} {s.res:>3} {s.hz:>3} {fov:<11} {rng:<11}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate the swarm-tof configuration and print the effective values.")
    p.add_argument("--file", "-f", default=None, help=f"config file (default: $TOF_CONFIG or {DEFAULT_PATH})")
    p.add_argument("--quiet", "-q", action="store_true", help="print nothing when valid (for the Ansible validate step)")
    args = p.parse_args(argv)
    path = args.file or default_path()
    try:
        config = load(path)
    except ConfigError as exc:
        print(f"INVALID {path}:", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    if not args.quiet:
        print(f"valid: {path}")
        print(describe(config))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
