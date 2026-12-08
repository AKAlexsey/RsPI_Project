"""esp32ctl settings: CLI flag > process environment > env files > built-in default.

Env files: /etc/swarm/drone.env (ESP32_PORT, written by `common`) and /etc/swarm/esp32.env (everything else, written by
the `esp32` role). Both are optional, so the tool also runs on a laptop with only flags.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from swarm import config
from swarm.esp32 import protocol

DEFAULT_ESP32_ENV_FILE = "/etc/swarm/esp32.env"
METHODS = ("uart_ota", "bootloader")


class SettingsError(ValueError):
    """An invalid value from a flag or an env file (exit 2)."""


@dataclass(frozen=True)
class Settings:
    port: str
    baud: int
    ota_baud: int
    flash_baud: int
    chunk: int
    method: str
    gpio_chip: str
    en_line: int
    boot_line: int
    services_file: str
    use_gpio: bool
    json: bool


# flag attribute, environment variable, built-in default
FIELDS: tuple[tuple[str, str, Any], ...] = (
    ("port", "ESP32_PORT", "/dev/serial0"),
    ("baud", "ESP32_BAUD", protocol.BAUD_NORMAL),
    ("ota_baud", "ESP32_OTA_BAUD", 460800),
    ("flash_baud", "ESP32_FLASH_BAUD", 460800),
    ("chunk", "ESP32_OTA_CHUNK", 1024),
    ("method", "ESP32_FLASH_METHOD", "uart_ota"),
    ("gpio_chip", "ESP32_GPIO_CHIP", "gpiochip0"),
    ("en_line", "ESP32_EN_GPIO", 23),
    ("boot_line", "ESP32_BOOT_GPIO", 24),
    ("services_file", "ESP32_SERVICES_FILE", "/etc/swarm/services.yaml"),
)


def resolve(flags: Mapping[str, Any], environ: Mapping[str, str] | None = None) -> Settings:
    """`flags` holds only the options the user actually gave (None / missing = not given)."""
    environ = os.environ if environ is None else environ
    drone_env = config.parse_env_file(environ.get("SWARM_ENV_FILE", config.DEFAULT_ENV_FILE))
    esp32_env = config.parse_env_file(environ.get("ESP32_ENV_FILE", DEFAULT_ESP32_ENV_FILE))

    values: dict[str, Any] = {}
    for attr, name, default in FIELDS:
        raw: Any = flags.get(attr)
        if raw is None:
            raw = environ.get(name) or esp32_env.get(name) or drone_env.get(name) or default
        try:
            values[attr] = type(default)(raw)
        except (TypeError, ValueError):
            raise SettingsError(f"{name}: {raw!r} is not a valid {type(default).__name__}") from None

    if values["method"] not in METHODS:
        raise SettingsError(f"method {values['method']!r}: expected one of {', '.join(METHODS)}")
    if values["ota_baud"] not in protocol.OTA_BAUDS:
        raise SettingsError(f"OTA baud {values['ota_baud']}: expected one of {', '.join(map(str, protocol.OTA_BAUDS))}")
    if values["flash_baud"] <= 0:
        raise SettingsError("ESP32_FLASH_BAUD must be > 0")
    if not protocol.CHUNK_MIN <= values["chunk"] <= protocol.CHUNK_MAX:
        raise SettingsError(f"chunk {values['chunk']}: expected {protocol.CHUNK_MIN}..{protocol.CHUNK_MAX}")
    for attr in ("en_line", "boot_line"):
        if values[attr] < 0:
            raise SettingsError(f"{attr} must be >= 0")
    return Settings(use_gpio=not flags.get("no_gpio"), json=bool(flags.get("json")), **values)
