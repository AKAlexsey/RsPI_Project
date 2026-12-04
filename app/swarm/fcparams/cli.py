"""fc-params: dump / get / set / diff / apply of the ArduPilot parameters through mavlink-router (N2).

    python -m swarm.fcparams [options] <command> ...        (laptop: PYTHONPATH=app)
    fc-params <command> ...                                 (on the drone: wrapper from the fc_params role)

    dump [--out FILE]            every parameter as Mission Planner `NAME,VALUE` text, sorted (stdout without --out)
    get NAME...                  the named values
    set NAME VALUE               one verified write (same path as apply)
    diff [WANTED]                wanted vs FC, writes nothing. WANTED is a JSON object or .param text; `-` reads stdin
    apply [WANTED] [--reboot]    backup -> diff -> write each differing value -> read every one back

Exit codes (--json prints one JSON object on stdout; messages go to stderr):
    0  ok / in sync
    2  error: FC unreachable, timeout, incomplete dump, read-back mismatch, backup failed, bad command line or wanted file
    3  `diff` only: the FC differs from the wanted values
    4  refused: the FC is armed, no fresh heartbeat, a wanted name the FC doesn't have, an invalid value.
       Nothing (more) is written. Also `get` of a name the FC doesn't have.

The tool never arms the FC and never changes its mode. Writes need a fresh autopilot heartbeat with the armed bit clear, checked
again right before every PARAM_SET. `--reboot` (apply only) is the only way to send MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, and only
when a written parameter needs a reboot and the FC is disarmed. dump, get and diff work while the FC is armed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import socket
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swarm.fcparams import backup, engine, link, settings, values
from swarm.fcparams.client import FcClient
from swarm.fcparams.errors import FcError, Refused, ToolError, UsageError
from swarm.fcparams.settings import Settings

EXIT_OK, EXIT_ERROR, EXIT_DIFF, EXIT_REFUSED = 0, 2, 3, 4


@dataclass
class Report:
    result: dict[str, Any]
    lines: list[str] = field(default_factory=list)
    code: int = EXIT_OK


def log(message: str) -> None:
    try:
        print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


# ---- seams for the tests -------------------------------------------------------------------------------------------

def utc_now() -> datetime:
    return datetime.now(UTC)


def hostname() -> str:
    return socket.gethostname()


@contextlib.contextmanager
def session(st: Settings) -> Iterator[FcClient]:
    """The link to the FC with the first heartbeat in; closed on the way out."""
    fc_link = link.open_link(st)
    try:
        client = FcClient(fc_link, st)
        client.connect()
        yield client
    finally:
        fc_link.close()


# ---- helpers -------------------------------------------------------------------------------------------------------

def read_wanted(source: str) -> dict[str, Any]:
    if not source:
        raise UsageError("no WANTED file given (and FC_PARAMS_WANTED is not set)")
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"cannot read the wanted file {source}: {exc}") from None
    return engine.parse_wanted(text)


def _fmt(ptype: int, value: float) -> str:
    return values.format_value(ptype, value)


def _write_text(path: str, text: str) -> None:
    target = Path(path)
    tmp = target.with_name(f".{target.name}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    except OSError as exc:
        raise FcError(f"cannot write {path}: {exc}", reason="write_failed") from None
    finally:
        tmp.unlink(missing_ok=True)


# ---- commands ------------------------------------------------------------------------------------------------------

def cmd_dump(args: argparse.Namespace, st: Settings) -> Report:
    with session(st) as client:
        params = client.dump()
    text = engine.format_dump(params)
    if args.out:
        _write_text(args.out, text)
        return Report({"result": "ok", "count": len(params), "out": args.out}, [f"{len(params)} parameters written to {args.out}"])
    result: dict[str, Any] = {"result": "ok", "count": len(params), "out": None,
                              "params": {name: values.json_value(p.ptype, p.value) for name, p in sorted(params.items())}}
    return Report(result, text.splitlines())


def cmd_get(args: argparse.Namespace, st: Settings) -> Report:
    names = list(dict.fromkeys(args.names))
    try:
        for name in names:
            values.check_name(name)
    except values.InvalidValue as exc:
        raise Refused(str(exc), reason="invalid_value") from None
    with session(st) as client:
        found = {name: client.read_param(name) for name in names}
    known = {name: p for name, p in found.items() if p is not None}
    shown = {name: values.json_value(p.ptype, p.value) for name, p in known.items()}
    unknown = [name for name in names if name not in known]
    if unknown:
        raise Refused(f"the FC has no parameter {', '.join(unknown)}", reason="unknown_parameter", unknown=unknown, params=shown)
    return Report({"result": "ok", "params": shown}, [f"{name},{_fmt(p.ptype, p.value)}" for name, p in known.items()])


def cmd_diff(args: argparse.Namespace, st: Settings) -> Report:
    wanted = read_wanted(args.wanted or st.wanted)
    engine.check_wanted(wanted)
    with session(st) as client:
        entries = engine.plan(wanted, client.dump())
    diffs = engine.differences(entries)
    needs = engine.reboot_required((d.name for d in diffs), st.reboot_patterns)
    result: dict[str, Any] = {
        "result": "diff" if diffs else "ok", "in_sync": not diffs, "checked": len(entries), "count": len(diffs),
        "differences": [d.as_dict() for d in diffs], "reboot_required": needs,
    }
    lines = [f"{d.name}: FC {_fmt(d.ptype, d.fc_value)}, wanted {_fmt(d.ptype, float(d.wanted))}" for d in diffs]
    lines.append(f"{len(diffs)} of {len(entries)} wanted parameters differ" if diffs else f"in sync: {len(entries)} wanted parameters match")
    return Report(result, lines, EXIT_DIFF if diffs else EXIT_OK)


def _apply(wanted: dict[str, Any], st: Settings, reboot: bool) -> Report:
    engine.check_wanted(wanted)
    written: list[dict[str, Any]] = []
    lines: list[str] = []
    try:
        with session(st) as client:
            client.require_writable()  # armed or no fresh heartbeat: refused before anything, not even a backup, is done
            fc = client.dump()
            entries = engine.plan(wanted, fc)
            diffs = engine.differences(entries)
            if not diffs:
                result = {"result": "ok", "changed": False, "checked": len(entries), "written": [], "backup": None,
                          "reboot_required": [], "rebooted": False}
                return Report(result, [f"in sync: {len(entries)} wanted parameters match, nothing written"])

            try:
                saved = backup.write_backup(st.backup_dir, hostname(), engine.format_dump(fc), st.backup_keep, utc_now())
            except OSError as exc:
                raise FcError(f"backup failed, nothing was written: {exc}", reason="backup_failed") from None
            log(f"backup: {saved}")

            for entry in engine.write_order(diffs):
                client.set_param(entry.name, entry.wanted, entry.ptype)
                written.append({"name": entry.name, "from": values.json_value(entry.ptype, entry.fc_value),
                                "to": entry.as_dict()["wanted"], "type": values.type_name(entry.ptype)})
                lines.append(f"wrote {entry.name}: {_fmt(entry.ptype, entry.fc_value)} -> {_fmt(entry.ptype, float(entry.wanted))} (read back ok)")

            needs = engine.reboot_required((w["name"] for w in written), st.reboot_patterns)
            rebooted, ack = False, None
            if needs and reboot:
                ack = client.reboot()
                rebooted = True
            result = {"result": "ok", "changed": True, "checked": len(entries), "written": written, "backup": str(saved),
                      "reboot_required": needs, "rebooted": rebooted, "reboot_ack": ack}
    except ToolError as exc:
        exc.extra.setdefault("written", written)
        raise
    if needs and not rebooted:
        log(f"WARNING: {len(needs)} written parameter(s) need an FC reboot to take effect: {', '.join(needs)}. "
            "Not rebooted (apply --reboot reboots a disarmed FC, propellers off).")
    if rebooted:
        lines.append("reboot sent (MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN)" + ("" if ack is None else " and acknowledged"))
    return Report(result, lines)


def cmd_apply(args: argparse.Namespace, st: Settings) -> Report:
    return _apply(read_wanted(args.wanted or st.wanted), st, bool(args.reboot))


def cmd_set(args: argparse.Namespace, st: Settings) -> Report:
    return _apply({args.name: args.value}, st, False)


COMMANDS: dict[str, Callable[[argparse.Namespace, Settings], Report]] = {
    "dump": cmd_dump, "get": cmd_get, "set": cmd_set, "diff": cmd_diff, "apply": cmd_apply,
}


# ---- command line --------------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    group = common.add_argument_group("connection and settings (flag > environment > /etc/swarm/fc_params.env > drone.env)")
    group.add_argument("--host", default=argparse.SUPPRESS, help="mavlink-router UDP endpoint address (FC_PARAMS_HOST, 127.0.0.1)")
    group.add_argument("--port", type=int, default=argparse.SUPPRESS, help="its UDP port (FC_PARAMS_PORT, 14554 'params')")
    group.add_argument("--sysid", type=int, default=argparse.SUPPRESS, help="the FC's sysid (FC_SYSID from drone.env, default 1)")
    group.add_argument("--connect-timeout", type=float, default=argparse.SUPPRESS, help="seconds to wait for the first heartbeat")
    group.add_argument("--heartbeat-max-age", type=float, default=argparse.SUPPRESS, help="a heartbeat older than this is stale (writes refused)")
    group.add_argument("--dump-timeout", type=float, default=argparse.SUPPRESS, help="seconds for a complete parameter dump")
    group.add_argument("--idle-timeout", type=float, default=argparse.SUPPRESS, help="quiet seconds before the missing indices are requested")
    group.add_argument("--read-timeout", type=float, default=argparse.SUPPRESS, help="seconds to wait for one parameter answer")
    group.add_argument("--retries", type=int, default=argparse.SUPPRESS, help="tries per request")
    group.add_argument("--backup-dir", default=argparse.SUPPRESS, help="where apply/set store the dump taken before a write")
    group.add_argument("--backup-keep", type=int, default=argparse.SUPPRESS, help="newest backups to keep")
    group.add_argument("--reboot-pattern", action="append", default=argparse.SUPPRESS, metavar="GLOB",
                       help="parameters matching this need a reboot (repeatable; replaces FC_PARAMS_REBOOT_PATTERNS)")
    group.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="one JSON object on stdout")

    parser = argparse.ArgumentParser(prog="fc-params", description=__doc__.split("\n\n")[0], parents=[common],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    p = sub.add_parser("dump", parents=[common], help="read every parameter")
    p.add_argument("--out", metavar="FILE", help="write the .param text here instead of stdout")
    p = sub.add_parser("get", parents=[common], help="read the named parameters")
    p.add_argument("names", nargs="+", metavar="NAME")
    p = sub.add_parser("set", parents=[common], help="one verified write")
    p.add_argument("name", metavar="NAME")
    p.add_argument("value", metavar="VALUE")
    p = sub.add_parser("diff", parents=[common], help="compare the wanted values with the FC")
    p.add_argument("wanted", nargs="?", metavar="WANTED")
    p = sub.add_parser("apply", parents=[common], help="backup, write the differing values, read them back")
    p.add_argument("wanted", nargs="?", metavar="WANTED")
    p.add_argument("--reboot", action="store_true", help="reboot the disarmed FC when a written parameter needs it")
    return parser


def _flags(args: argparse.Namespace) -> dict[str, Any]:
    return {key: value for key, value in vars(args).items() if value is not None}


def _emit(report: Report, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report.result, sort_keys=True), flush=True)
    else:
        for line in report.lines:
            print(line, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    command = args.command
    try:
        st = settings.resolve(_flags(args))
        report = COMMANDS[command](args, st)
    except settings.SettingsError as exc:
        report = _failure(UsageError(str(exc)))
    except ToolError as exc:
        report = _failure(exc)
    except values.InvalidValue as exc:
        report = _failure(Refused(str(exc), reason="invalid_value"))
    report.result.setdefault("command", command)
    report.result["exit"] = report.code
    if "error" in report.result:
        log(f"fc-params {command}: {report.result['error']}")
    _emit(report, as_json)
    return report.code


def _failure(exc: ToolError) -> Report:
    result: dict[str, Any] = {"result": "refused" if exc.code == EXIT_REFUSED else "error", "reason": exc.reason, "error": str(exc)}
    result.update(exc.extra)
    return Report(result, [], exc.code)
