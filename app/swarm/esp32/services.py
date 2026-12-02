"""Stop and restart the swarm services that own the ESP32 UART around a flash (spec 4.8.1, 7).

`services.yaml` (rendered by the `services` role): `services: [{name, devices: [..], enabled: bool}]`.
Every service whose `devices` contains `esp32_uart` is a candidate, whether or not it is `enabled`: what counts is
whether it is running right now. A missing file means there is nothing to stop.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ESP32_DEVICE = "esp32_uart"
# `activating` covers a crash-looping unit between restarts: it will grab the port again.
RUNNING_STATES = frozenset({"active", "activating", "reloading"})
STOP_TIMEOUT_S = 120.0
START_TIMEOUT_S = 60.0


class ServicesError(Exception):
    pass


@dataclass(frozen=True)
class Service:
    name: str
    devices: tuple[str, ...] = ()
    enabled: bool = True


def load(path: str | os.PathLike[str]) -> list[Service]:
    """The services in `path`; a missing file is an empty list, an unreadable or malformed one is an error."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ServicesError(f"cannot read {path}: {exc}") from exc
    import yaml

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ServicesError(f"{path} is not valid YAML: {exc}") from exc
    if data is None:
        return []
    items = data.get("services") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ServicesError(f"{path}: expected a top-level `services:` list")
    result = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            raise ServicesError(f"{path}: every service needs a name, got {item!r}")
        devices = item.get("devices") or []
        if not isinstance(devices, list):
            raise ServicesError(f"{path}: {item['name']}: `devices` must be a list")
        result.append(Service(name=item["name"], devices=tuple(str(d) for d in devices), enabled=bool(item.get("enabled", True))))
    return result


def using(services: list[Service], device: str = ESP32_DEVICE) -> list[Service]:
    return [s for s in services if device in s.devices]


Runner = Callable[..., Any]


class Systemctl:
    """`systemctl` calls; start/stop go through plain `sudo` when not root (as swarm-stop does).

    Plain, not `sudo -n`: the sudo user normally has a password, so an interactive `esp32ctl flash` may prompt for it on
    the terminal (the prompt goes to /dev/tty, not through the captured pipes). The call timeout still applies.
    """

    def __init__(self, run: Runner = subprocess.run, euid: int | None = None) -> None:
        self._run = run
        self._euid = os.geteuid() if euid is None else euid

    def state(self, unit: str) -> str:
        """`systemctl is-active` output; a unit that is not installed reports `inactive`/`unknown`, i.e. not running."""
        try:
            proc = self._run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        return (proc.stdout or "").strip() or "unknown"

    def is_running(self, unit: str) -> bool:
        return self.state(unit) in RUNNING_STATES

    def _privileged(self, verb: str, unit: str, timeout: float) -> None:
        argv = ["systemctl", verb, unit]
        if self._euid != 0:
            argv = ["sudo", *argv]
        try:
            proc = self._run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ServicesError(f"{' '.join(argv)}: {exc}") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise ServicesError(f"{' '.join(argv)} failed (rc {proc.returncode}){': ' + detail if detail else ''}")

    def stop(self, unit: str) -> None:
        self._privileged("stop", unit, STOP_TIMEOUT_S)

    def start(self, unit: str) -> None:
        self._privileged("start", unit, START_TIMEOUT_S)


@dataclass
class Plan:
    """What `stop_running` did, for the restart and the report."""

    stopped: list[str] = field(default_factory=list)  # a service is listed BEFORE its stop is attempted
    restart_failed: dict[str, str] = field(default_factory=dict)


def stop_running(systemctl: Systemctl, candidates: list[Service], plan: Plan, log: Callable[[str], None]) -> None:
    """Stop the candidates that are running. Fills `plan.stopped` as it goes so a failure part-way is still undone."""
    for service in candidates:
        if not systemctl.is_running(service.name):
            continue
        log(f"stopping {service.name} (owns {ESP32_DEVICE})")
        plan.stopped.append(service.name)
        systemctl.stop(service.name)


def restart_stopped(systemctl: Systemctl, plan: Plan, log: Callable[[str], None]) -> None:
    """Start every service in `plan.stopped` again. A failure is recorded, never raised, and does not skip the rest."""
    for name in plan.stopped:
        log(f"starting {name}")
        try:
            systemctl.start(name)
        except ServicesError as exc:
            plan.restart_failed[name] = str(exc)
            log(f"ERROR: could not start {name}: {exc}")
