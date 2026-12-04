"""wifi-guard off|monitor|enforce|status (spec 8.2).

    wifi-guard off|monitor|enforce   write the mode file and start/stop the service (re-runs itself with sudo when not root)
    wifi-guard status [--json]       mode, service, arm state, heartbeat age, jumper, rfkill, last transition (no sudo)

Exit codes: 0 ok, 1 an action failed, 2 usage error. Messages go to stdout; errors to stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from swarm.wifi_guard import settings as settings_mod
from swarm.wifi_guard.logic import MODES, OFF
from swarm.wifi_guard.rfkill import Rfkill, RfkillError
from swarm.wifi_guard.settings import Settings

EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
WRAPPER_ENV = "WIFI_GUARD_WRAPPER"  # exported by /usr/local/bin/wifi-guard: the path to run again under sudo


class CliError(Exception):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wifi-guard", description="Switch or inspect the Wi-Fi flight guard.")
    sub = parser.add_subparsers(dest="command", required=True)
    for mode, text in (("off", "Wi-Fi never touched; unblock it now and stop the service"),
                       ("monitor", "log what would be blocked, never block"),
                       ("enforce", "block Wi-Fi while armed")):
        sub.add_parser(mode, help=text)
    status = sub.add_parser("status", help="show the guard state")
    status.add_argument("--json", action="store_true", help="print one JSON document")
    return parser


def sudo_argv(argv: Sequence[str], environ: Mapping[str, str]) -> list[str]:
    wrapper = environ.get(WRAPPER_ENV)
    if not wrapper:
        raise CliError("not root and no wrapper path known: run it with sudo")
    return ["sudo", wrapper, *argv]


def write_mode_file(path: str, mode: str) -> None:
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(mode + "\n", encoding="utf-8")
    tmp.chmod(0o644)
    os.replace(tmp, target)


def unit_installed(cfg: Settings, run: Callable[..., Any]) -> bool:
    return run(["systemctl", "cat", cfg.unit], capture_output=True, text=True, check=False).returncode == 0


def systemctl(run: Callable[..., Any], *args: str) -> None:
    result = run(["systemctl", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise CliError(f"systemctl {' '.join(args)} failed: {(result.stderr or result.stdout or '').strip()}")


def set_mode(mode: str, cfg: Settings, run: Callable[..., Any], rfkill: Rfkill, out: Callable[[str], None]) -> None:
    installed = unit_installed(cfg, run)
    if mode != OFF and not installed:
        raise CliError(f"{cfg.unit} is not installed: run make setup (wifi_guard role) first")
    errors: list[str] = []

    def unblock() -> None:
        try:
            rfkill.unblock()
        except RfkillError as exc:
            errors.append(str(exc))

    if mode == OFF:
        unblock()  # first: Wi-Fi must come back at once, whatever happens to the service below
    write_mode_file(cfg.mode_file, mode)
    if mode == OFF:
        if installed:
            try:
                systemctl(run, "disable", "--now", cfg.unit)  # the stop runs ExecStopPost (rfkill unblock wifi)
            except CliError as exc:
                errors.append(str(exc))
        else:
            out(f"note: {cfg.unit} is not installed; only the mode file was written")
        unblock()
        out("wifi-guard: mode off, Wi-Fi unblocked" + ("" if not errors else " (with errors)"))
    else:
        systemctl(run, "enable", cfg.unit)
        systemctl(run, "restart", cfg.unit)  # restart, not start: a running guard reads the mode only at start
        out(f"wifi-guard: mode {mode}, {cfg.unit} restarted (Wi-Fi is unblocked at every start)")
    if errors:
        raise CliError("; ".join(errors))


def read_state(path: str) -> dict[str, Any] | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def service_state(cfg: Settings, run: Callable[..., Any]) -> str:
    try:
        result = run(["systemctl", "is-active", cfg.unit], capture_output=True, text=True, check=False)
    except OSError:
        return "unknown"
    return (result.stdout or "").strip() or "unknown"


def collect_status(cfg: Settings, run: Callable[..., Any], rfkill: Rfkill, now: float) -> dict[str, Any]:
    state = read_state(cfg.state_file)
    age = None
    running = False
    if state is not None:
        updated = state.get("updated")
        age = round(now - updated, 1) if isinstance(updated, (int, float)) else None
        running = age is not None and age <= cfg.state_stale_s
    heartbeat_age = state.get("heartbeat_age_s") if state else None
    if running and isinstance(heartbeat_age, (int, float)) and age is not None:
        heartbeat_age = round(heartbeat_age + age, 1)  # the file was written `age` seconds ago
    return {
        "mode": settings_mod.read_mode(cfg.mode_file),
        "service": service_state(cfg, run),
        "running": running,
        "armed": state.get("armed") if running and state else None,
        "heartbeat_age_s": heartbeat_age if running else None,
        "jumper": state.get("jumper") if running and state else None,
        "wifi_wanted": state.get("wifi_wanted") if running and state else None,
        "last_transition": state.get("last_transition") if running and state else None,
        "state_age_s": age,
        "rfkill": rfkill.state(),
    }


def format_status(info: dict[str, Any]) -> list[str]:
    lines = [f"mode:        {info['mode'] or 'unknown (no valid mode file)'}", f"service:     {info['service']}"]
    if not info["running"]:
        lines.append("guard:       service not running (no fresh state file)")
    else:
        armed, age = info["armed"], info["heartbeat_age_s"]
        if armed is None:
            lines.append("arm state:   no FC heartbeat yet")
        else:
            lines.append(f"arm state:   {'ARMED' if armed else 'disarmed'} (heartbeat {age} s ago)")
        jumper = info["jumper"]
        lines.append("jumper:      " + {"fitted": "fitted (Wi-Fi forced on)", "not_fitted": "not fitted"}.get(jumper, f"{jumper} (treated as fitted)"))
        lines.append(f"wanted:      Wi-Fi {info['wifi_wanted']}")
        last = info["last_transition"]
        if last:
            lines.append(f"last change: Wi-Fi {last['wifi']} at {last['at']} ({last['reason']}{'' if last.get('applied') else ', not applied'})")
        else:
            lines.append("last change: none since start")
    lines.append(f"wifi rfkill: {info['rfkill']}")
    return lines


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None, euid: int | None = None,
         execvp: Callable[[str, list[str]], Any] = os.execvp, run: Callable[..., Any] = subprocess.run,
         now: Callable[[], float] = time.time, out: Callable[[str], None] = print) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    args = build_parser().parse_args(argv)
    euid = os.geteuid() if euid is None else euid
    try:
        cfg = settings_mod.resolve(environ)
        rfkill = Rfkill(cfg.rfkill_binary, cfg.rfkill_type)
        if args.command in MODES:
            if euid != 0:
                command = sudo_argv(argv, environ)
                try:
                    execvp(command[0], command)
                except OSError as exc:
                    raise CliError(f"cannot run sudo: {exc}") from exc
                return EXIT_OK  # only reached when execvp is mocked
            set_mode(args.command, cfg, run, rfkill, out)
        else:
            info = collect_status(cfg, run, rfkill, now())
            out(json.dumps(info, sort_keys=True) if args.json else "\n".join(format_status(info)))
    except (CliError, settings_mod.SettingsError, OSError) as exc:
        print(f"wifi-guard: {exc}", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
