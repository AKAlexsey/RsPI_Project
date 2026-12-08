"""swarm-control pilot|follower|status (D5; the pattern of `wifi-guard`).

    swarm-control pilot|follower   write the mode file (re-runs itself with sudo when not root), then wait for swarm-fc to report it
    swarm-control status [--json]  the file, fc.status.control_mode, the unit state and the lease holder (no sudo)

The mode is only reported (contract v1): this tool never sends a lease or a movement command, only the bus `snapshot`. swarm-fc
re-reads the file by itself, so nothing is restarted. Exit codes: 0 ok, 1 an error (or a usage error), 2 the file was written but
swarm-fc did not confirm it in time.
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
from typing import Any, NoReturn

from swarm import bus
from swarm.fc import control_mode
from swarm.fc.settings import CONTROL_MODES, DEFAULT_CONTROL_MODE_FILE

EXIT_OK, EXIT_FAIL, EXIT_UNCONFIRMED = 0, 1, 2
WRAPPER_ENV = "SWARM_CONTROL_WRAPPER"          # exported by /usr/local/bin/swarm-control: the path to run again under sudo
MODE_FILE_ENV = "FC_CONTROL_MODE_FILE"
UNIT_ENV = "SWARM_CONTROL_UNIT"
CONFIRM_ENV = "SWARM_CONTROL_CONFIRM_S"
NAMESPACE = "fc"
CLIENT = "swarm-control"
DEFAULT_UNIT = "swarm-fc.service"
DEFAULT_CONFIRM_S = 3.0
STATUS_TIMEOUT_S = 1.0
POLL_S = 0.25


class CliError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:      # exit 2 is kept for "written but not confirmed"
        self.print_usage(sys.stderr)
        print(f"swarm-control: {message}", file=sys.stderr)
        raise SystemExit(EXIT_FAIL)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="swarm-control", description="Switch or inspect the control mode of this drone.")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for mode in CONTROL_MODES:
        sub.add_parser(mode, help=f"set the control mode to {mode}")
    status = sub.add_parser("status", help="show the control mode")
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


def unit_state(unit: str, run: Callable[..., Any]) -> str:
    try:
        result = run(["systemctl", "is-active", unit], capture_output=True, text=True, check=False)
    except OSError:
        return "unknown"
    return (result.stdout or "").strip() or "unknown"


def read_status(client_factory: Callable[..., Any], timeout_s: float) -> dict[str, Any] | None:
    """`fc.status` from the bus `snapshot` (the only command this tool sends), or None when swarm-fc does not answer or has none."""
    try:
        with client_factory(NAMESPACE, CLIENT, timeout_s=timeout_s) as client:
            topics = client.call("snapshot", {}, timeout_s=timeout_s).get("topics", {})
    except (bus.CommandError, OSError, RuntimeError):
        return None
    status = topics.get("fc.status") if isinstance(topics, dict) else None
    return status if isinstance(status, dict) else None


def confirm(mode: str, confirm_s: float, client_factory: Callable[..., Any], clock: Callable[[], float],
            sleep: Callable[[float], None]) -> bool:
    deadline = clock() + confirm_s
    while True:
        remaining = deadline - clock()
        status = read_status(client_factory, max(0.1, min(STATUS_TIMEOUT_S, remaining)))
        if status is not None and status.get("control_mode") == mode:
            return True
        if clock() + POLL_S >= deadline:
            return False
        sleep(POLL_S)


def apply_mode(mode: str, path: str, unit: str, confirm_s: float, run: Callable[..., Any], client_factory: Callable[..., Any],
             clock: Callable[[], float], sleep: Callable[[float], None], out: Callable[[str], None]) -> int:
    current, problem = control_mode.read_mode(path)
    if problem is None and current == mode:
        out(f"swarm-control: already {mode}")
    else:
        write_mode_file(path, mode)
    state = unit_state(unit, run)
    if state != "active":
        out(f"swarm-control: mode {mode} written to {path}; {unit} is {state}, so it applies when swarm-fc starts")
        return EXIT_OK
    if confirm(mode, confirm_s, client_factory, clock, sleep):
        out(f"swarm-control: mode {mode} (fc.status.control_mode confirms it)")
        return EXIT_OK
    out(f"swarm-control: mode {mode} written to {path}, but fc.status did not show it within {confirm_s:g} s "
        f"(swarm-fc not answering or not reading the file); check: journalctl -u {unit}")
    return EXIT_UNCONFIRMED


def collect_status(path: str, unit: str, run: Callable[..., Any], client_factory: Callable[..., Any]) -> dict[str, Any]:
    file_mode, problem = control_mode.read_mode(path)
    status = read_status(client_factory, STATUS_TIMEOUT_S)
    lease = status.get("lease") if status else None
    return {
        "file": path,
        "file_mode": None if problem else file_mode,
        "file_problem": problem,
        "answering": status is not None,
        "control_mode": status.get("control_mode") if status else None,
        "service": unit_state(unit, run),
        "lease": lease if isinstance(lease, dict) else None,
    }


def format_status(info: dict[str, Any]) -> list[str]:
    file_text = info["file_mode"] or f"invalid ({info['file_problem']}); swarm-fc uses pilot"
    reported = info["control_mode"] if info["answering"] else "swarm-fc not answering"
    lease = info["lease"]
    lease_text = "none" if lease is None else f"{lease.get('client')} (expires in {lease.get('expires_in_s')} s)"
    lines = [f"mode file:   {file_text}", f"fc.status:   {reported}", f"service:     {info['service']}", f"lease:       {lease_text}"]
    if info["answering"] and info["file_mode"] and info["control_mode"] != info["file_mode"]:
        lines.append("note:        swarm-fc has not picked up the file yet (it checks once per second)")
    return lines


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None, euid: int | None = None,
         execvp: Callable[[str, list[str]], Any] = os.execvp, run: Callable[..., Any] = subprocess.run,
         client_factory: Callable[..., Any] = bus.CommandClient, clock: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep, out: Callable[[str], None] = print) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    args = build_parser().parse_args(argv)
    euid = os.geteuid() if euid is None else euid
    path = environ.get(MODE_FILE_ENV) or DEFAULT_CONTROL_MODE_FILE
    unit = environ.get(UNIT_ENV) or DEFAULT_UNIT
    try:
        if args.command in CONTROL_MODES:
            if euid != 0:
                command = sudo_argv(argv, environ)
                try:
                    execvp(command[0], command)
                except OSError as exc:
                    raise CliError(f"cannot run sudo: {exc}") from exc
                return EXIT_OK  # only reached when execvp is mocked
            try:
                confirm_s = float(environ.get(CONFIRM_ENV) or DEFAULT_CONFIRM_S)
            except ValueError:
                raise CliError(f"{CONFIRM_ENV} is not a number") from None
            return apply_mode(args.command, path, unit, confirm_s, run, client_factory, clock, sleep, out)
        info = collect_status(path, unit, run, client_factory)
        out(json.dumps(info, sort_keys=True) if args.json else "\n".join(format_status(info)))
    except (CliError, OSError) as exc:
        print(f"swarm-control: {exc}", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
