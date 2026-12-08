"""esp32ctl: reset / release / info / ping / set-id / mac / flash / bootloader for the ESP32 on the Pi (spec 4.8.1, N12).

    python -m swarm.esp32.cli [--port P] [--no-gpio] [--json] <command> ...      (laptop: PYTHONPATH=app)
    esp32ctl <command> ...                                                     (on the drone: wrapper from the esp32 role)

Exit codes: 0 ok, 1 device/system error (also: interrupted by a signal), 2 usage error or not implemented, 3 refused
(the port is owned by another process, e.g. swarm-comm: run `swarm-stop`). Messages and progress go to stderr; the result
goes to stdout, as one JSON document with --json.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import signal
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from swarm import devices
from swarm.esp32 import gpio, link, ota, protocol, rom, services, settings
from swarm.esp32.protocol import Timeouts
from swarm.esp32.settings import Settings

EXIT_OK, EXIT_DEVICE, EXIT_USAGE, EXIT_REFUSED = 0, 1, 2, devices.EXIT_DEVICE_BUSY
TIMEOUTS = Timeouts()  # tests replace this with shortened values
DEVICE_KEYS = ("id", "mac", "fw", "sha256", "partition", "ota_pending", "proto", "uptime_ms", "reset")
SHA256_PATTERN = re.compile(r"[0-9a-fA-F]{64}")


class CliError(Exception):
    code = EXIT_DEVICE

    def __init__(self, message: str, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.extra = extra or {}


class UsageError(CliError):
    code = EXIT_USAGE


class Refused(CliError):
    code = EXIT_REFUSED


class Interrupted(BaseException):
    """SIGINT/SIGTERM/SIGHUP: unwinds through the same try/finally blocks as an exception (BaseException so no `except Exception` eats it)."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum
        self.after_ota_end = False  # set by `flash` when ota_end was (about to be) sent


@dataclass
class Report:
    result: dict[str, Any]
    lines: list[str] = field(default_factory=list)
    code: int = EXIT_OK


def _write(text: str, stream: Any) -> None:
    """print() that never raises: after SIGHUP the terminal is gone (EIO/EPIPE) and the cleanup must still run."""
    try:
        print(text, file=stream, flush=True)
    except (OSError, ValueError):
        pass


def log(message: str) -> None:
    _write(message, sys.stderr)


# ---- seams for the tests --------------------------------------------------------------------------------------

def open_serial(port: str, baud: int) -> Any:
    return link.open_port(port, baud)


def make_systemctl() -> services.Systemctl:
    return services.Systemctl()


# ---- helpers --------------------------------------------------------------------------------------------------

def device_fields(event: dict[str, Any]) -> dict[str, Any]:
    return {key: event[key] for key in DEVICE_KEYS if key in event}


def _require_free(port: str) -> None:
    """devices.require_free, but as an exception so that `finally` blocks and --json see it."""
    captured = io.StringIO()
    try:
        with contextlib.redirect_stderr(captured):
            devices.require_free(port)
    except SystemExit:
        message = captured.getvalue().strip().removeprefix("ERROR: ")
        raise Refused(message or f"{port} is in use by another process") from None


@contextlib.contextmanager
def connect(st: Settings) -> Iterator[link.Link]:
    """The UART, after the ownership check; the baud is back at normal and the port closed on the way out."""
    _require_free(st.port)
    lk = link.Link(open_serial(st.port, st.baud), st.baud)
    try:
        yield lk
    finally:
        lk.close()


def _need_gpio(st: Settings, command: str) -> None:
    if not st.use_gpio:
        raise UsageError(f"{command} drives the reset line (GPIO) and cannot run with --no-gpio; "
                         "on a laptop reset the board with its EN button or re-plug the USB cable")


def _need_bootloader(st: Settings, command: str) -> None:
    if st.method != "bootloader":
        raise UsageError(f"{command}: only for esp32_flash_method=bootloader (needs GPIO{st.boot_line} -> IO0, DevKitC boards)")


def _gpio_reset(st: Settings) -> None:
    try:
        gpio.reset(st.gpio_chip, st.en_line, boot_line=st.boot_line if st.method == "bootloader" else None)
    except gpio.GpioError as exc:
        raise CliError(str(exc)) from None


def _device_lines(fields: dict[str, Any]) -> list[str]:
    return [f"{key + ':':<14}{fields[key]}" for key in DEVICE_KEYS if key in fields]


# ---- commands -------------------------------------------------------------------------------------------------

def cmd_reset(ns: argparse.Namespace, st: Settings, t: Timeouts) -> Report:
    _need_gpio(st, "reset")
    if not ns.wait_hello:
        _gpio_reset(st)
        return Report({"result": "ok"}, ["EN pulsed low 100 ms; line released"])
    with connect(st) as lk:
        lk.drain()  # the port is open before the pulse so the hello cannot be missed
        _gpio_reset(st)
        hello = lk.wait(lambda e: e.get("evt") == "hello", t.hello_after_reset_s)
    if hello is None:
        raise CliError(f"no hello within {t.hello_after_reset_s:g} s after the reset")
    fields = device_fields(hello)
    return Report({"result": "ok", **fields}, ["hello received:", *_device_lines(fields)])


def cmd_release(_ns: argparse.Namespace, st: Settings, _t: Timeouts) -> Report:
    _need_gpio(st, "release")
    lines = [st.en_line] + ([st.boot_line] if st.method == "bootloader" else [])
    try:
        gpio.release(st.gpio_chip, lines)
    except gpio.GpioError as exc:
        raise CliError(str(exc)) from None
    return Report({"result": "ok", "lines": lines}, [f"GPIO lines {lines} released (inputs, no bias)"])


def cmd_info(_ns: argparse.Namespace, st: Settings, t: Timeouts) -> Report:
    with connect(st) as lk:
        event = _silent_is_error(lambda: lk.info(t), st)
    fields = device_fields(event)
    return Report({"result": "ok", **fields}, _device_lines(fields))


def cmd_ping(_ns: argparse.Namespace, st: Settings, t: Timeouts) -> Report:
    with connect(st) as lk:
        event, rtt = _silent_is_error(lambda: lk.ping(t), st)
    rtt_ms = round(rtt * 1000, 1)
    return Report({"result": "ok", "uptime_ms": event.get("uptime_ms"), "rtt_ms": rtt_ms},
                  [f"pong uptime_ms={event.get('uptime_ms')} rtt={rtt_ms} ms"])


def cmd_set_id(ns: argparse.Namespace, st: Settings, t: Timeouts) -> Report:
    if not protocol.valid_id(ns.id):
        raise UsageError(f"invalid id {ns.id!r}: expected {protocol.ID_PATTERN.pattern} (upper case letters, digits, underscore, 1-16 chars)")
    if not ns.stop_services:
        with connect(st) as lk:
            _silent_is_error(lambda: lk.set_id(ns.id, t), st)
        return Report({"result": "ok", "id": ns.id}, [f"id set to {ns.id}"])
    # track E: N12 - opt-in for the role: stop the services that own the UART, store the id, verify it with `info`, restart them
    plan = services.Plan()
    with stopped_services(st, plan):
        with connect(st) as lk:
            _silent_is_error(lambda: lk.set_id(ns.id, t), st)
            stored = device_fields(_silent_is_error(lambda: lk.info(t), st)).get("id")
        if stored != ns.id:
            raise CliError(f"set-id {ns.id} was not stored: info says {stored!r}")
    return _finish(Report({"result": "ok", "id": ns.id}, [f"id set to {ns.id}"]), plan)


def cmd_mac(_ns: argparse.Namespace, st: Settings, t: Timeouts) -> Report:
    if st.method == "bootloader":
        return _mac_via_rom(st)
    with connect(st) as lk:
        event = _silent_is_error(lambda: lk.info(t), st)
    mac = event.get("mac")
    if not isinstance(mac, str) or not protocol.MAC_PATTERN.fullmatch(mac):
        raise CliError(f"info reply has no valid mac: {mac!r}")
    return Report({"result": "ok", "mac": mac}, [mac])


# ---- bootloader method (N12): IO0 + EN from GPIO, esptool against the ROM --------------------------------------

def _rom_step(st: Settings, command: list[str], timeout: float, what: str, baud: int = rom.ROM_BAUD) -> rom.Result:
    """One esptool command with the ROM bootloader entered for it: IO0 low, EN pulse, IO0 held until esptool exits, both released."""
    try:
        with gpio.bootloader(st.gpio_chip, st.en_line, st.boot_line):
            return rom.run(rom.argv(st.port, baud, *command), timeout, what)
    except gpio.GpioError as exc:
        raise CliError(str(exc)) from None
    except rom.RomError as exc:
        raise CliError(str(exc), {"reason": "rom"}) from None


def _rom_probe(st: Settings) -> str:
    """`esptool chip-id` proves the ROM is listening. No answer (IO0 not wired, wrong port, no power) is a clear error, not a hang."""
    try:
        return _rom_step(st, ["chip-id"], rom.PROBE_TIMEOUT_S, "esptool chip-id").stdout
    except CliError as exc:
        raise CliError(f"no ROM response on {st.port}: {exc} (is GPIO{st.boot_line} wired to IO0 through 1 kOhm, GPIO{st.en_line} to EN, "
                       "TX/RX crossed, the ESP32 powered?)", {"reason": "no_rom_response"}) from None


def _in_rom_hint(st: Settings) -> str:
    return f"the ESP32 is left in the ROM bootloader (GPIO{st.boot_line} and GPIO{st.en_line} are released); `esp32ctl reset` starts the application"


@contextlib.contextmanager
def stopped_services(st: Settings, plan: services.Plan) -> Iterator[None]:
    """Stop the services that own the UART; start them again in a `finally`, even on failure or a signal (same rule as uart_ota)."""
    systemctl = make_systemctl()
    try:
        try:
            try:
                services.stop_running(systemctl, services.using(services.load(st.services_file)), plan, log)
            except services.ServicesError as exc:
                raise CliError(str(exc)) from None
            yield
        finally:
            with ignoring_signals():
                if plan.stopped:
                    services.restart_stopped(systemctl, plan, log)
    except CliError as exc:
        if plan.restart_failed:
            exc.extra["services_restart_failed"] = plan.restart_failed
        raise


def _finish(report: Report, plan: services.Plan) -> Report:
    if plan.stopped:
        report.result["services_stopped"] = plan.stopped
    if plan.restart_failed:
        report.result["services_restart_failed"] = plan.restart_failed
        report.result["error"] = "could not restart: " + ", ".join(plan.restart_failed)
        report.code = EXIT_DEVICE
    return report


def _mac_via_rom(st: Settings) -> Report:
    _need_gpio(st, "mac")
    plan = services.Plan()
    with stopped_services(st, plan):
        _require_free(st.port)
        output = _rom_step(st, ["read-mac"], rom.PROBE_TIMEOUT_S, "esptool read-mac").stdout
        _gpio_reset(st)  # IO0 released, EN pulse: the application runs again
    mac = rom.parse_mac(output)
    if mac is None:
        raise CliError("esptool read-mac printed no MAC")
    return _finish(Report({"result": "ok", "mac": mac}, [mac]), plan)


def cmd_bootloader(_ns: argparse.Namespace, st: Settings, _t: Timeouts) -> Report:
    _need_bootloader(st, "bootloader")
    _need_gpio(st, "bootloader")
    _require_free(st.port)  # the services are not stopped here: run swarm-stop first; the ESP32 is left in the ROM
    _rom_probe(st)
    return Report({"result": "ok", "mode": "rom_bootloader"}, ["ROM bootloader answered esptool chip-id", _in_rom_hint(st)])


def _rom_write(st: Settings, path: Path, size: int) -> int:
    """write-flash at the flash baud; one retry at 115200 (a fresh bootloader entry) when that fails. Returns the baud that worked."""
    bauds = [st.flash_baud] + ([rom.ROM_BAUD] if st.flash_baud != rom.ROM_BAUD else [])
    for index, baud in enumerate(bauds):
        try:
            _rom_step(st, ["write-flash", "0x0", str(path)], rom.write_timeout(size), "esptool write-flash", baud)
            return baud
        except CliError as exc:
            if index + 1 == len(bauds):
                raise CliError(f"{exc} ({_in_rom_hint(st)})", exc.extra) from None
            log(f"write-flash at {baud} baud failed ({exc}); retrying once at {bauds[index + 1]} baud")
    raise AssertionError("unreachable")


def _start_application(st: Settings, t: Timeouts, set_id: str | None) -> dict[str, Any]:
    """Release IO0, EN pulse, wait for `hello`, read `info`; with `set_id`, store it when the device has a different one."""
    with link.Link(open_serial(st.port, st.baud), st.baud) as lk:
        lk.drain()  # the port is open before the pulse so the hello cannot be missed
        _gpio_reset(st)
        if lk.wait(lambda e: e.get("evt") == "hello", t.hello_after_reset_s) is None:
            raise CliError(f"flashed, but no hello within {t.hello_after_reset_s:g} s after the reset: the application does not start")
        event = _silent_is_error(lambda: lk.info(t), st)
        if not event.get("fw"):
            raise CliError(f"flashed, but info has no fw: {event!r}")
        fields = device_fields(event)
        if set_id is not None and fields.get("id") != set_id:
            log(f"the ESP32 id is {fields.get('id')!r}, setting {set_id}")
            _silent_is_error(lambda: lk.set_id(set_id, t), st)
            fields = device_fields(_silent_is_error(lambda: lk.info(t), st))
            if fields.get("id") != set_id:
                raise CliError(f"set-id {set_id} was not stored: info says {fields.get('id')!r}")
            fields["id_set"] = True
    return fields


def _flash_via_rom(ns: argparse.Namespace, st: Settings, t: Timeouts, path: Path, image: bytes) -> Report:
    _need_gpio(st, "flash")
    if ns.set_id is not None and not protocol.valid_id(ns.set_id):
        raise UsageError(f"invalid --set-id {ns.set_id!r}: expected {protocol.ID_PATTERN.pattern}")
    plan = services.Plan()
    with stopped_services(st, plan):
        _require_free(st.port)
        started = time.monotonic()
        _rom_probe(st)
        if ns.erase:
            log("erasing the whole flash (NVS and the drone id go with it)")
            _rom_step(st, ["erase-flash"], rom.ERASE_TIMEOUT_S, "esptool erase-flash")
        baud = _rom_write(st, path, len(image))
        seconds = time.monotonic() - started
        fields = _start_application(st, t, ns.set_id)
    result = {"result": "flashed", **fields, "method": "bootloader", "erased": bool(ns.erase), "bytes": len(image),
              "baud": baud, "seconds": round(seconds, 2), "sha256_file": hashlib.sha256(image).hexdigest(), "warnings": []}
    lines = [f"flashed {len(image)} bytes through the ROM bootloader at {baud} baud (erased={bool(ns.erase)})", *_device_lines(fields)]
    return _finish(Report(result, lines), plan)


def cmd_flash(ns: argparse.Namespace, st: Settings, t: Timeouts) -> Report:
    path = Path(ns.bin)
    try:
        image = path.read_bytes()
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc}") from None
    if not image:
        raise UsageError(f"{path} is empty")
    if st.method == "bootloader":
        return _flash_via_rom(ns, st, t, path, image)
    if ns.erase or ns.set_id is not None:
        raise UsageError("--erase and --set-id are only for esp32_flash_method=bootloader")
    sha = hashlib.sha256(image).hexdigest()
    announce = None
    if ns.sha256 is not None:  # before anything touches the port or the services
        if not SHA256_PATTERN.fullmatch(ns.sha256):
            raise UsageError(f"invalid --sha256 {ns.sha256!r}: expected 64 hexadecimal characters (e.g. one line of sha256sum)")
        announce = ns.sha256.lower()

    plan = services.Plan()
    warnings: list[str] = []
    systemctl = make_systemctl()
    report: Report | None = None
    end_sent: list[bool] = []
    try:
        try:
            if st.use_gpio:  # --no-gpio (laptop) also means: no services of ours to stop
                try:
                    candidates = services.using(services.load(st.services_file))
                    services.stop_running(systemctl, candidates, plan, log)
                except services.ServicesError as exc:
                    raise CliError(str(exc)) from None
            _require_free(st.port)
            with link.Link(open_serial(st.port, st.baud), st.baud) as lk:
                report = _flash_on_link(lk, image, sha, ns, st, t, on_end_sent=lambda: end_sent.append(True),
                                        announce=announce, warnings=warnings)
        except Interrupted as exc:
            exc.after_ota_end = bool(end_sent)
            raise
        finally:
            with ignoring_signals():  # first statement: a signal now must not leave the services stopped
                if plan.stopped:
                    services.restart_stopped(systemctl, plan, log)
    except CliError as exc:
        if warnings:
            exc.extra["warnings"] = warnings
        if plan.restart_failed:
            exc.extra["services_restart_failed"] = plan.restart_failed
        raise
    assert report is not None
    if plan.stopped:
        report.result["services_stopped"] = plan.stopped
    if plan.restart_failed:
        report.result["services_restart_failed"] = plan.restart_failed
        report.result["error"] = "could not restart: " + ", ".join(plan.restart_failed)
        report.code = EXIT_DEVICE
    return report


def _flash_on_link(lk: link.Link, image: bytes, sha: str, ns: argparse.Namespace, st: Settings, t: Timeouts,
                   on_end_sent: Callable[[], None] | None = None, announce: str | None = None,
                   warnings: list[str] | None = None) -> Report:
    """`sha` is the hash of the file (skip / confirm / pending decisions); `announce` (--sha256) is what ota_begin announces."""
    warnings = warnings if warnings is not None else []
    # Always read `info` first, --force or not: its retries ride out the boot that opening the port may have caused (a USB
    # board resets on open; the Pi may meet an ESP32 that is mid-boot). A lone ota_begin sent too early is simply lost.
    try:
        current: dict[str, Any] | None = lk.info(t)
    except link.LinkError as exc:
        log(f"could not read info first ({exc}); trying the update anyway")
        current = None

    if current is not None:
        if current.get("ota_pending"):
            # The device refuses ota_begin while an image is pending, so the pending state has to be settled first.
            if current.get("sha256") != sha:
                raise CliError(
                    f"the running image (sha256 {current.get('sha256') or 'unknown'}) is unconfirmed (ota_pending) and is not "
                    "the file given: it rolls back to the previous firmware within 30 s of its boot, and the ESP32 refuses an "
                    "update until then; retry after the rollback or after `esp32ctl reset`")
            if ns.no_confirm and ns.force:
                raise CliError("this image is running unconfirmed (ota_pending) and the ESP32 refuses an update until it is "
                               "confirmed: --force needs the confirmation, --no-confirm forbids it")
            report = _pending_image(lk, current, ns, t)
            if report.result["result"] != "confirmed" or not ns.force:
                return report
            log("--force: transferring the image again")
        elif not ns.force and current.get("sha256") == sha:
            fields = device_fields(current)
            log("this image is already running; nothing to do (use --force to flash it anyway)")
            return Report({"result": "skipped", **fields}, ["already running", *_device_lines(fields)])

    def recover() -> None:
        if st.use_gpio:
            log("resetting the ESP32 through EN")
            _gpio_reset(st)
        else:
            log("no GPIO (--no-gpio): reset the board by hand")

    if announce is not None and announce != sha:
        warnings.append(f"the file's sha256 is {sha}, not the expected {announce}: the file does not match the expected hash "
                        "and the ESP32 will reject it (ota_error sha256); sending it anyway")
        log(f"WARNING: {warnings[-1]}")

    options = ota.OtaOptions(baud=st.ota_baud, chunk=st.chunk, base_baud=st.baud, confirm=not ns.no_confirm)
    try:
        outcome = ota.flash(lk, image, options, t, progress=_progress(), log=log, recover=recover,
                            on_end_sent=on_end_sent, announce_sha256=announce)
    except ota.OtaError as exc:
        if exc.reason == "sha256":
            raise CliError("the ESP32 rejected the image: ota_error sha256 (the data it received does not match the announced "
                           "hash); the old firmware keeps running", {"reason": "sha256"}) from None
        raise CliError(str(exc), {"reason": exc.reason} if exc.reason else None) from None
    fields = device_fields(outcome.hello)
    if outcome.confirmed:
        fields["ota_pending"] = False
    result = {"result": "flashed", **fields, "confirmed": outcome.confirmed, "bytes": outcome.size,
              "seconds": round(outcome.seconds, 2), "bytes_per_s": round(outcome.bytes_per_s), "baud": outcome.baud,
              "chunk": outcome.chunk, "frames": outcome.frames, "resends": outcome.resends, "warnings": [*warnings, *outcome.warnings]}
    lines = [f"flashed {outcome.size} bytes in {outcome.seconds:.2f} s ({outcome.bytes_per_s / 1000:.1f} kB/s, "
             f"{outcome.resends} resend(s), confirmed={outcome.confirmed})", *_device_lines(fields)]
    return Report(result, lines)


def _pending_image(lk: link.Link, current: dict[str, Any], ns: argparse.Namespace, t: Timeouts) -> Report:
    """The image on the file is running but not confirmed (a flash cut before ota_confirm, or --no-confirm).

    It would roll back 30 s after boot, so it is not "installed": confirm it (no transfer needed). With --no-confirm
    leave it alone and say so.
    """
    fields = device_fields(current)
    if ns.no_confirm:
        warning = "this image is running but unconfirmed (ota_pending): the ESP32 rolls back to the previous firmware within 30 s of boot"
        log(f"{warning}; --no-confirm: not confirming it")
        return Report({"result": "skipped", **fields, "warnings": [warning]}, ["running, but unconfirmed", warning, *_device_lines(fields)])
    log("this image is already running but unconfirmed (ota_pending); confirming it, no transfer needed")
    try:
        ota.confirm(lk, t)
    except ota.OtaError as exc:
        raise CliError(str(exc)) from None
    log("image confirmed")
    fields["ota_pending"] = False
    return Report({"result": "confirmed", **fields, "confirmed": True, "warnings": []}, ["confirmed (it was running unconfirmed)", *_device_lines(fields)])


def _progress() -> ota.Progress:
    state = {"next": 10}

    def show(sent: int, total: int, rate: float) -> None:
        percent = sent * 100 // total
        if percent >= state["next"] or sent == total:
            state["next"] = (percent // 10 + 1) * 10
            log(f"  {percent:3d}%  {sent}/{total} bytes  {rate / 1000:.1f} kB/s")

    return show


def _silent_is_error(call: Any, st: Settings) -> Any:
    try:
        return call()
    except link.DeviceSilent as exc:
        raise CliError(f"{exc}: nothing answered on {st.port} @ {st.baud} baud (power, wiring, baud, firmware?)") from None
    except link.LinkError as exc:
        raise CliError(str(exc)) from None


# ---- argument parsing and main --------------------------------------------------------------------------------

def _common() -> argparse.ArgumentParser:
    """Options accepted before and after the command; SUPPRESS keeps an unset option out of the namespace."""
    p = argparse.ArgumentParser(add_help=False)
    g = p.add_argument_group("options (also settable in drone.env / esp32.env; flag > environment > env files > default)")
    s = argparse.SUPPRESS
    g.add_argument("--port", default=s, help="UART device (ESP32_PORT, default /dev/serial0)")
    g.add_argument("--baud", type=int, default=s, help="normal baud (ESP32_BAUD, default 115200)")
    g.add_argument("--method", default=s, choices=settings.METHODS, help="flash method (ESP32_FLASH_METHOD, default uart_ota)")
    g.add_argument("--ota-baud", type=int, default=s, help="transfer baud (ESP32_OTA_BAUD, default 460800)")
    g.add_argument("--flash-baud", type=int, default=s, help="esptool baud, bootloader method (ESP32_FLASH_BAUD, default 460800)")
    g.add_argument("--chunk", type=int, default=s, help="bytes per OTA frame (ESP32_OTA_CHUNK, default 1024)")
    g.add_argument("--gpio-chip", default=s, help="libgpiod chip (ESP32_GPIO_CHIP, default gpiochip0)")
    g.add_argument("--en-line", type=int, default=s, help="GPIO line wired to EN (ESP32_EN_GPIO, default 23)")
    g.add_argument("--boot-line", type=int, default=s, help="GPIO line wired to IO0, bootloader method only (ESP32_BOOT_GPIO, default 24)")
    g.add_argument("--services-file", default=s, help="services.yaml (ESP32_SERVICES_FILE, default /etc/swarm/services.yaml)")
    g.add_argument("--no-gpio", action="store_true", default=s, help="laptop over USB: no GPIO, no services step")
    g.add_argument("--json", action="store_true", default=s, help="print the result as one JSON document on stdout")
    return p


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    parser = argparse.ArgumentParser(prog="esp32ctl", description=__doc__.split("\n\n")[0], epilog=__doc__.split("\n\n", 1)[1],
                                     parents=[common], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_text, description=help_text, parents=[common])

    reset = add("reset", "pulse EN low for 100 ms, then release it (GPIO)")
    reset.add_argument("--wait-hello", action="store_true", help="listen on the port and print the hello after the reset")
    add("release", "set the GPIO lines to input / high-Z (the resting state)")
    add("info", "print id, mac, fw version, running sha256 (needs running firmware)")
    add("ping", "ping the firmware")
    set_id = add("set-id", "store the drone id in the ESP32 (NVS)")
    set_id.add_argument("id", help="^[A-Z0-9_]{1,16}$, e.g. DRONE_1")
    set_id.add_argument("--stop-services", action="store_true",
                        help="stop the services that own the UART first, verify the id with info, restart them (what the esp32 role uses)")
    add("mac", "print the ESP32 MAC (from info)")
    flash = add("flash", "update the firmware: UART OTA (uart_ota, app image) or esptool through the ROM bootloader (bootloader, merged image at 0x0)")
    flash.add_argument("bin", help="app image (firmware.bin)")
    flash.add_argument("--force", action="store_true", help="transfer the image even if it is already running (info is still read first)")
    flash.add_argument("--sha256", metavar="HEX", help="64 hex chars: announce this hash in ota_begin instead of the file's; the ESP32 "
                       "rejects an image that does not match it (e.g. the line from SHA256SUMS; M4 corrupted-image test)")
    flash.add_argument("--no-confirm", action="store_true", help="do not confirm the new image: the ESP32 rolls back after 30 s (test)")
    flash.add_argument("--erase", action="store_true", help="bootloader method: erase-flash first (blank or bricked board; NVS and the id are lost)")
    flash.add_argument("--set-id", metavar="ID", help="bootloader method: after the flash, store this drone id in the ESP32 when it differs")
    add("bootloader", "enter the ROM bootloader and prove it answers (esptool chip-id); bootloader method only")
    return parser


COMMANDS = {
    "reset": cmd_reset, "release": cmd_release, "info": cmd_info, "ping": cmd_ping, "set-id": cmd_set_id,
    "mac": cmd_mac, "flash": cmd_flash, "bootloader": cmd_bootloader,
}
SIGNALS = tuple(s for s in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)) if s is not None)


@contextlib.contextmanager
def signal_guard() -> Iterator[None]:
    """SIGINT/SIGTERM/SIGHUP (dropped SSH session) raise Interrupted, so the cleanup in `finally` blocks runs.

    After the first signal further ones are ignored: the cleanup (restart services, release GPIO, baud) must finish.
    """
    previous: dict[int, Any] = {}

    def handler(signum: int, _frame: Any) -> None:
        for sig in SIGNALS:
            signal.signal(sig, signal.SIG_IGN)
        raise Interrupted(signum)

    try:
        for sig in SIGNALS:
            previous[sig] = signal.signal(sig, handler)
    except ValueError:  # not the main thread: no handlers, default behaviour
        previous.clear()
    try:
        yield
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)


@contextlib.contextmanager
def ignoring_signals() -> Iterator[None]:
    """SIGINT/SIGTERM/SIGHUP are ignored inside the block, the previous handlers come back afterwards.

    For the restart of the stopped services: it must run to the end even when the first signal arrives only now (a signal
    that came earlier already left the guard's handler at SIG_IGN). Children (systemctl) inherit SIG_IGN, so Ctrl-C does
    not kill them either.
    """
    previous: dict[int, Any] = {}
    try:
        for sig in SIGNALS:
            previous[sig] = signal.signal(sig, signal.SIG_IGN)
    except ValueError:  # not the main thread: nothing to ignore
        pass
    try:
        yield
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)


def _emit(report: Report, json_mode: bool) -> int:
    if json_mode:
        _write(json.dumps(report.result), sys.stdout)
    else:
        for line in report.lines:
            _write(line, sys.stdout)
        if report.result.get("error"):
            log(f"ERROR: {report.result['error']}")
    return report.code


def _fail(message: str, code: int, json_mode: bool, extra: dict[str, Any] | None = None) -> int:
    if json_mode:
        doc = {"result": "error" if code != EXIT_REFUSED else "refused", "error": message, "exit_code": code, **(extra or {})}
        _write(json.dumps(doc), sys.stdout)
    log(f"ERROR: {message}")
    return code


def main(argv: list[str] | None = None) -> int:
    namespace = build_parser().parse_args(argv)  # argparse exits 2 on a usage error
    flags = vars(namespace)
    json_mode = bool(flags.get("json"))
    try:
        st = settings.resolve(flags)
        with signal_guard():
            report = COMMANDS[namespace.command](namespace, st, TIMEOUTS)
    except Interrupted as exc:
        message = f"interrupted by {signal.Signals(exc.signum).name}"
        if exc.after_ota_end:
            message += (" after ota_end was sent: the ESP32 may be running the new image unconfirmed and rolls back to the "
                        "previous firmware within 30 s of boot")
        return _fail(message, EXIT_DEVICE, json_mode)
    except settings.SettingsError as exc:
        return _fail(str(exc), EXIT_USAGE, json_mode)
    except CliError as exc:
        return _fail(str(exc), exc.code, json_mode, exc.extra)
    except link.LinkError as exc:
        return _fail(str(exc), EXIT_DEVICE, json_mode)
    except OSError as exc:  # pyserial's SerialException is an OSError: the adapter was unplugged mid-transfer
        return _fail(f"I/O error: {exc}", EXIT_DEVICE, json_mode)
    return _emit(report, json_mode)


if __name__ == "__main__":
    raise SystemExit(main())
