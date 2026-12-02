#!/usr/bin/env python3
"""Live distance grid of every VL53L5CX behind the TCA9548A mux, in a browser (bench diagnostic, not a service).

    swarm-run tof_web.py                         # channels 0-5, 4x4 @ 15 Hz, http://<host>.local:8080
    swarm-run tof_web.py --channels 0-2 --res 8  # three sensors, 8x8 (the bus may not sustain 15 Hz: see --freq)

Endpoints: `/` the page (inline HTML/JS/CSS, works offline), `/api/frames` one JSON snapshot of all channels,
`/events` Server-Sent Events with the same snapshot (at most ~15 per second). No authentication: LAN bench use only.

Threads: every vl53l5cx_ctypes call (init, data_ready, get_data, stop_ranging) and every mux write runs in the MAIN
thread - the ctypes driver declares no restype, so in any other thread malloc'ed pointers get truncated and the process
segfaults on aarch64. The HTTP server runs in daemon threads that only read the latest frames from a FrameStore
(lock + condition); they never touch I2C.

Init and the watchdog (per channel): each sensor gets its own CountingBus guard around the raw SMBus and is initialised
one after the other through tof_read.init_with_watchdog. A channel without a device at 0x29 is `absent`; a failed or
aborted init (init timeout, repeated I2C errors) is `init_failed` and the tool carries on with the other channels. The
watchdog thread only records the reason and aborts the guard, which turns all transfers into no-ops so the C driver
unwinds. A driver that is truly stuck inside C cannot be recovered in-process: if init_sensor has still not returned
INIT_ABORT_GRACE_S seconds after the abort, tof_read.hard_abort switches the mux off and ends the process (exit 3).
Measured on drone1: once the guard is aborted in the middle of the firmware upload the driver does NOT unwind (it polls
status registers that now read zeros; still running after 7 minutes, also with its sleeps removed), so a watchdog abort
of a running init always ends in that exit 3. Only failures that raise quickly (sensor not alive, init error) are
reported per channel as `init_failed` while the tool carries on.

Runtime: a frame is dropped when the guard counted a failed transfer during data_ready()/get_data() (the driver swallows
errors and would return a corrupt frame). When the guard trips (too many consecutive errors) the channel stops being
polled and is reported `stale` with the reason. The HTTP port is bound before the sensors are initialised (a busy port
fails fast with exit 2) but connections are only served once init is finished.

Exit codes: 0 stopped by Ctrl-C/SIGTERM/SIGHUP, 1 no sensor could be started, 2 bad arguments or port in use, 3 the
I2C bus is owned by another process (or the init watchdog gave up).
"""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))
sys.path.insert(0, str(_HERE))

from swarm import config, devices, i2c, tofstatus  # noqa: E402
import tof_read  # noqa: E402  (shared init code: CountingBus, init_with_watchdog, hard_abort, frame_arrays)

SENSOR_ADDR = tof_read.SENSOR_ADDR
DEFAULT_CHANNELS = "0-5"
DEFAULT_FREQ_HZ = 15
FREQ_LIMITS_HZ = {4: (1, 60), 8: (1, 15)}  # ST UM2884: 4x4 up to 60 Hz, 8x8 up to 15 Hz
DEFAULT_PORT = 8080

STALE_AFTER_S = 1.0  # no frame for this long -> state "stale" (raised to 3 frame periods below 3 Hz)
FPS_WINDOW_S = 2.0
SSE_MAX_HZ = 15
SSE_REFRESH_S = 1.0  # resend at least this often so frame ages keep moving when no frame arrives
INIT_ABORT_GRACE_S = 10.0
SUMMARY_INTERVAL_S = 10.0
POLL_SLEEP_S = 0.002
MUX_ERROR_LIMIT = 50  # consecutive failed mux channel selects before a channel is given up
EXIT_PORT_ERROR = 2


# --------------------------------------------------------------------------------------------------------------
# arguments


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--channels", default=DEFAULT_CHANNELS, help=f"mux channels to show, e.g. 0-2 or 0,3 (default {DEFAULT_CHANNELS})")
    p.add_argument("--res", dest="resolution", type=int, choices=(4, 8), default=4, help="zones per side (default 4 = 4x4)")
    p.add_argument("--freq", type=int, default=None,
                   help=f"ranging frequency in Hz (default {DEFAULT_FREQ_HZ}; 4x4: 1-60, 8x8: 1-15)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"HTTP port (default {DEFAULT_PORT})")
    p.add_argument("--bind", default="0.0.0.0", help="HTTP bind address (default 0.0.0.0 = all interfaces)")
    p.add_argument("--bus", type=int, default=int(config.get("I2C_BUS", str(i2c.DEFAULT_BUS))))
    p.add_argument("--mux", type=lambda s: int(s, 0), default=i2c.DEFAULT_MUX_ADDR, help="TCA9548A address (default 0x70)")
    p.add_argument("--raw", action="store_true", help="do not mirror the grid to scene orientation")
    p.add_argument("--init-timeout", type=float, default=tof_read.DEFAULT_INIT_TIMEOUT,
                   help=f"give up on one sensor after this many seconds of init (default {tof_read.DEFAULT_INIT_TIMEOUT:g})")
    p.add_argument("--max-i2c-errors", type=int, default=tof_read.DEFAULT_MAX_I2C_ERRORS,
                   help=f"give up on a sensor after this many consecutive I2C errors (default {tof_read.DEFAULT_MAX_I2C_ERRORS})")
    p.set_defaults(skip_init=False)  # tof_read.init_with_watchdog reads args.skip_init
    args = p.parse_args(argv)

    try:
        args.channel_list = list(dict.fromkeys(i2c.parse_channels(args.channels)))
    except ValueError as exc:
        p.error(f"invalid --channels {args.channels!r}: {exc}")
    if args.freq is None:
        args.freq = DEFAULT_FREQ_HZ
    low, high = FREQ_LIMITS_HZ[args.resolution]
    if not low <= args.freq <= high:
        p.error(f"--freq must be {low}..{high} Hz at {args.resolution}x{args.resolution}, got {args.freq}")
    if not 0 <= args.port <= 65535:
        p.error(f"--port must be 0..65535, got {args.port}")
    if args.init_timeout <= 0:
        p.error("--init-timeout must be > 0")
    if args.max_i2c_errors < 1:
        p.error("--max-i2c-errors must be >= 1")
    return args


# --------------------------------------------------------------------------------------------------------------
# shared frame store (written by the main thread, read by the HTTP threads)


class FrameStore:
    """Latest frame and health of every channel. Frames are stored as plain immutable lists; every change bumps
    `version` and wakes the SSE handlers. `snapshot()` derives state, fps and ages at the moment it is called."""

    def __init__(self, channels: list[int], res: int, freq: int) -> None:
        self.res = res
        self._stale_after = max(STALE_AFTER_S, 3.0 / freq)
        self._cond = threading.Condition()
        self._version = 0
        self._chan = {
            ch: {
                "base": "init_failed", "error": "not initialised", "started": None, "dist": None, "status": None,
                "temp": None, "errors": 0, "frames": 0, "last_frame": None, "first_frame": None,
                "times": collections.deque(),
            }
            for ch in channels
        }

    @property
    def version(self) -> int:
        with self._cond:
            return self._version

    def _touch(self) -> None:  # lock held
        self._version += 1
        self._cond.notify_all()

    def set_state(self, ch: int, base: str, error: str | None = None, errors: int | None = None, now: float | None = None) -> None:
        """base: ok (started, frames will follow) | absent | init_failed | dead (polling stopped, shown as stale)."""
        with self._cond:
            c = self._chan[ch]
            c["base"], c["error"] = base, error
            if base == "ok":
                c["started"] = time.monotonic() if now is None else now
            if errors is not None:
                c["errors"] = errors
            self._touch()

    def set_errors(self, ch: int, errors: int) -> None:
        with self._cond:
            if self._chan[ch]["errors"] != errors:
                self._chan[ch]["errors"] = errors
                self._touch()

    def publish_frame(self, ch: int, dist: list, status: list, temp: int | None, errors: int, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._cond:
            c = self._chan[ch]
            c["dist"], c["status"], c["temp"], c["errors"] = dist, status, temp, errors
            c["frames"] += 1
            c["last_frame"] = now
            if c["first_frame"] is None:
                c["first_frame"] = now
            times = c["times"]
            times.append(now)
            while times and times[0] < now - FPS_WINDOW_S:
                times.popleft()
            self._touch()

    def wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def wait_for_change(self, seen: int, timeout: float, stop: threading.Event) -> None:
        """Block until the version differs from `seen`, `stop` is set or `timeout` seconds passed."""
        with self._cond:
            self._cond.wait_for(lambda: self._version != seen or stop.is_set(), timeout)

    def _render(self, ch: int, c: dict, now: float) -> dict:
        state, error = c["base"], c["error"]
        age = None if c["last_frame"] is None else round(max(now - c["last_frame"], 0.0) * 1000)
        if state == "ok":
            ref = c["last_frame"] if c["last_frame"] is not None else c["started"]
            if ref is None or now - ref > self._stale_after:
                state = "stale"
                waited = "since start" if c["last_frame"] is None else f"for {now - ref:.1f} s"
                error = error or f"no frame {waited}"
        elif state == "dead":
            state = "stale"
        window = [t for t in c["times"] if t >= now - FPS_WINDOW_S]
        fps = 0.0
        if window and c["first_frame"] is not None:
            fps = round(len(window) / min(FPS_WINDOW_S, max(now - c["first_frame"], 0.5)), 1)
        return {
            "channel": ch, "state": state, "res": self.res, "distance_mm": c["dist"], "status": c["status"],
            "fps": fps, "frame_count": c["frames"], "die_temp_c": c["temp"], "i2c_errors": c["errors"],
            "last_frame_age_ms": age, "error": error,
        }

    def snapshot(self, now: float | None = None) -> tuple[int, list[dict]]:
        """(version, one dict per channel) taken atomically."""
        now = time.monotonic() if now is None else now
        with self._cond:
            return self._version, [self._render(ch, c, now) for ch, c in self._chan.items()]


# --------------------------------------------------------------------------------------------------------------
# HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = "tof_web"

    def log_message(self, format, *args) -> None:  # noqa: A002 - signature of the base class; stay quiet on the console
        pass

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        path = self.path.split("?", 1)[0]
        try:
            if path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif path == "/api/frames":
                _, frames = self.server.store.snapshot()
                self._send(200, "application/json", json.dumps(frames).encode())
            elif path == "/events":
                self._events()
            else:
                self._send(404, "text/plain; charset=utf-8", b"not found\n")
        except (ConnectionError, TimeoutError):
            pass  # the browser closed the tab: nothing to report

    def _events(self) -> None:
        store, stop = self.server.store, self.server.stop_event
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        seen = -1
        last_sent = 0.0
        while not stop.is_set():
            store.wait_for_change(seen, SSE_REFRESH_S, stop)
            if stop.is_set():
                break
            pause = 1.0 / SSE_MAX_HZ - (time.monotonic() - last_sent)
            if pause > 0 and stop.wait(pause):
                break
            seen, frames = store.snapshot()
            self.wfile.write(b"data: " + json.dumps(frames).encode() + b"\n\n")
            self.wfile.flush()
            last_sent = time.monotonic()


class ToFServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], store: FrameStore, stop: threading.Event) -> None:
        self.store = store
        self.stop_event = stop
        super().__init__(address, Handler)

    def handle_error(self, request, client_address) -> None:
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def make_server(bind: str, port: int, store: FrameStore, stop: threading.Event) -> ToFServer:
    """Bind the listening socket now (OSError when the port is taken); serve_forever is started by the caller."""
    return ToFServer((bind, port), store, stop)


# --------------------------------------------------------------------------------------------------------------
# sensors (main thread only)


@dataclass
class ChannelRuntime:
    channel: int
    sensor: object
    guard: tof_read.CountingBus
    extra_errors: int = 0  # driver exceptions and failed mux selects (the guard only sees i2c_rdwr)
    mux_failures: int = 0  # consecutive failed mux selects
    dead: bool = False

    def errors(self) -> int:
        return self.guard.total_errors + self.extra_errors


@dataclass
class InitResult:
    state: str  # ok | absent | init_failed
    error: str | None
    runtime: ChannelRuntime | None
    seconds: float


def _abort_reason(guard: tof_read.CountingBus) -> str:
    """Why a guard is aborted although the watchdog did not report (the guard trips itself in i2c_rdwr, or a signal)."""
    if guard.consecutive_errors >= guard.max_errors:
        return (f"sensor init aborted after {guard.consecutive_errors} consecutive I2C errors ({guard.total_errors} errors in "
                f"{guard.transfers} transfers, last: {guard.last_error}). {tof_read.HINT}")
    return "init interrupted (shutdown requested)"


def init_channel(raw_bus, args: argparse.Namespace, channel: int, grace: float = INIT_ABORT_GRACE_S, on_guard=None) -> InitResult:
    """Probe and start the sensor on one mux channel. Never raises for a bad sensor; may end the process (hard_abort)
    when the C driver does not return `grace` seconds after the watchdog aborted it."""
    started = time.monotonic()

    def result(state: str, error: str | None, runtime: ChannelRuntime | None = None) -> InitResult:
        return InitResult(state, error, runtime, time.monotonic() - started)

    try:
        i2c.select_channel(raw_bus, args.mux, channel)
    except OSError as exc:
        return result("init_failed", f"mux channel select failed: {exc}")
    if not i2c.probe(raw_bus, SENSOR_ADDR):
        return result("absent", f"no device answers at 0x{SENSOR_ADDR:02x}")

    guard = tof_read.CountingBus(raw_bus, args.max_i2c_errors)
    if on_guard:
        on_guard(guard)
    reasons: list[str] = []
    returned = threading.Event()

    def on_abort(message: str) -> None:  # runs in the watchdog thread: record, then supervise the main thread
        reasons.append(message)

        def supervise() -> None:
            if not returned.wait(grace):
                tof_read.hard_abort(raw_bus, args.mux, f"channel {channel}: {message} (driver still stuck after {grace:g} s)")

        threading.Thread(target=supervise, name=f"tof-abort-grace-{channel}", daemon=True).start()

    try:
        sensor = tof_read.init_with_watchdog(raw_bus, args, args.freq, on_abort=on_abort, guard=guard)
    except (RuntimeError, OSError) as exc:
        return result("init_failed", reasons[0] if reasons else (_abort_reason(guard) if guard.aborted.is_set() else str(exc)))
    finally:
        returned.set()
    if guard.aborted.is_set():  # a sensor object can come back from a driver that ran on no-op transfers
        return result("init_failed", reasons[0] if reasons else _abort_reason(guard))
    return result("ok", None, ChannelRuntime(channel, sensor, guard))


def _give_up(store: FrameStore, rt: ChannelRuntime, reason: str) -> None:
    rt.dead = True
    store.set_state(rt.channel, "dead", reason, errors=rt.errors())
    print(f"  ch{rt.channel}: polling stopped: {reason}", file=sys.stderr, flush=True)


def poll_round(raw_bus, args: argparse.Namespace, runtimes: list[ChannelRuntime], store: FrameStore, np, clock=time.monotonic) -> int:
    """One round-robin pass over the live channels; returns how many frames were published."""
    published = 0
    for rt in runtimes:
        if rt.dead:
            continue
        ch = rt.channel
        try:
            i2c.select_channel(raw_bus, args.mux, ch)
        except OSError as exc:
            rt.extra_errors += 1
            rt.mux_failures += 1
            store.set_errors(ch, rt.errors())
            if rt.mux_failures >= MUX_ERROR_LIMIT:
                _give_up(store, rt, f"mux channel select failed {rt.mux_failures} times in a row (last: {exc})")
            else:
                time.sleep(0.02)
            continue
        rt.mux_failures = 0

        before = rt.guard.total_errors
        data = None
        try:
            if rt.sensor.data_ready():
                data = rt.sensor.get_data()
        except (OSError, RuntimeError, ValueError):
            rt.extra_errors += 1
            data = None
        if rt.guard.aborted.is_set():
            g = rt.guard
            _give_up(store, rt, f"I2C guard tripped after {g.consecutive_errors} consecutive errors "
                                f"({g.total_errors} total in {g.transfers} transfers, last: {g.last_error})")
            continue
        if rt.guard.total_errors != before:  # the driver swallowed a failed transfer: the frame cannot be trusted
            store.set_errors(ch, rt.errors())
            continue
        if data is None:
            store.set_errors(ch, rt.errors())
            continue
        dist, status = tof_read.frame_arrays(np, data, args.resolution, args.raw)
        store.publish_frame(ch, dist.tolist(), status.tolist(), int(data.silicon_temp_degc), rt.errors(), clock())
        published += 1
    return published


def stop_sensors(raw_bus, args: argparse.Namespace, runtimes: list[ChannelRuntime]) -> None:
    for rt in runtimes:
        try:
            i2c.select_channel(raw_bus, args.mux, rt.channel)
            rt.sensor.stop_ranging()
        except Exception as exc:  # noqa: BLE001 - keep stopping the others
            print(f"  ch{rt.channel}: cleanup error (may need a bus reset): {exc}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------------------------------------------
# console


def local_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent; this only selects the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return None


def urls(bind: str, port: int) -> list[str]:
    if bind not in ("0.0.0.0", "::", ""):
        return [f"http://{bind}:{port}"]
    out = [f"http://{socket.gethostname()}.local:{port}"]
    ip = local_ip()
    if ip:
        out.append(f"http://{ip}:{port}")
    return out


def format_summary(frames: list[dict]) -> str:
    parts = []
    for f in frames:
        if f["state"] in ("ok", "stale"):
            parts.append(f"ch{f['channel']} {f['state']} {f['fps']:.1f} fps err {f['i2c_errors']}")
        else:
            parts.append(f"ch{f['channel']} {f['state']}")
    return " | ".join(parts)


def log(message: str) -> None:
    print(message, flush=True)


# --------------------------------------------------------------------------------------------------------------
# main


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    devices.require_free(f"/dev/i2c-{args.bus}")

    store = FrameStore(args.channel_list, args.resolution, args.freq)
    stop = threading.Event()
    try:
        server = make_server(args.bind, args.port, store, stop)
    except OSError as exc:
        print(f"ERROR: cannot listen on {args.bind}:{args.port}: {exc}", file=sys.stderr)
        return EXIT_PORT_ERROR
    port = server.server_address[1]

    import numpy as np
    from smbus2 import SMBus

    current: dict[str, tof_read.CountingBus | None] = {"guard": None}

    def on_signal(signum, _frame) -> None:
        # Not KeyboardInterrupt: it would be swallowed inside the ctypes callbacks while a sensor initialises.
        if not stop.is_set():
            print(f"\nsignal {signum}: shutting down", file=sys.stderr, flush=True)
        stop.set()
        guard = current["guard"]
        if guard is not None:
            guard.abort()  # unwinds a running init
        store.wake()

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)

    rows, runtimes = args.resolution, []
    served = False
    try:
        with SMBus(args.bus) as raw_bus:
            try:
                log(f"tof_web: channels {args.channel_list}, {rows}x{rows} @ {args.freq} Hz, mux 0x{args.mux:02x} on /dev/i2c-{args.bus}")
                for url in urls(args.bind, port):
                    log(f"  open {url}")
                for ch in args.channel_list:
                    if stop.is_set():
                        break
                    res = init_channel(raw_bus, args, ch, on_guard=lambda g: current.__setitem__("guard", g))
                    current["guard"] = None
                    if res.runtime is not None:
                        runtimes.append(res.runtime)
                        store.set_state(ch, "ok", errors=res.runtime.errors())
                        log(f"  ch{ch}: ok ({res.seconds:.1f} s, {res.runtime.errors()} I2C errors)")
                    else:
                        store.set_state(ch, res.state, res.error)
                        log(f"  ch{ch}: {res.state} ({res.seconds:.1f} s): {res.error}")
                if stop.is_set():
                    return 0
                if not runtimes:
                    print("ERROR: no sensor could be started", file=sys.stderr)
                    return 1

                threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, name="tof-http", daemon=True).start()
                served = True
                log(f"serving {len(runtimes)} sensor(s); Ctrl-C to stop")
                next_summary = time.monotonic() + SUMMARY_INTERVAL_S
                warned = False
                while not stop.is_set():
                    poll_round(raw_bus, args, runtimes, store, np)
                    now = time.monotonic()
                    if now >= next_summary:
                        next_summary = now + SUMMARY_INTERVAL_S
                        log(format_summary(store.snapshot()[1]))
                    if not warned and all(rt.dead for rt in runtimes):
                        warned = True
                        print("WARNING: every channel stopped; the page shows the reasons (Ctrl-C to exit)", file=sys.stderr, flush=True)
                    stop.wait(POLL_SLEEP_S if not warned else 0.2)
            finally:
                stop.set()
                store.wake()
                stop_sensors(raw_bus, args, runtimes)
                try:
                    i2c.disable_all(raw_bus, args.mux)
                except OSError as exc:
                    print(f"WARN: could not switch the mux off: {exc}", file=sys.stderr, flush=True)
    finally:
        if served:
            server.shutdown()
        server.server_close()
    return 0


# --------------------------------------------------------------------------------------------------------------
# page

_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>VL53L5CX grid viewer</title>
<style>
:root { color-scheme: dark; --bg:#12161c; --card:#1b212a; --fg:#e7eaee; --mut:#8e99a8; --line:#2c3441; }
* { box-sizing: border-box; }
body { margin: 0; padding: 12px 16px 32px; background: var(--bg); color: var(--fg); font: 14px/1.4 system-ui, sans-serif; }
h1 { font-size: 18px; margin: 0 0 8px; }
#banner { background: #b3261e; color: #fff; padding: 8px 12px; border-radius: 6px; margin-bottom: 10px; font-weight: 600; }
#banner[hidden] { display: none; }
.bar { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-bottom: 12px; color: var(--mut); }
.bar input { width: 6em; background: var(--card); color: var(--fg); border: 1px solid var(--line); border-radius: 4px; padding: 3px 6px; }
#scale { width: 160px; height: 12px; border-radius: 3px; border: 1px solid var(--line); }
#cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 320px), 1fr)); gap: 12px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 10px; }
.card.stale .grid { opacity: .45; }
.head { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: baseline; margin-bottom: 6px; }
.head b { font-size: 16px; }
.head span { color: var(--mut); font-variant-numeric: tabular-nums; }
.badge { padding: 1px 8px; border-radius: 10px; font-size: 12px; font-weight: 700; color: #fff !important; text-transform: uppercase; }
.badge.ok { background: #2e7d32; } .badge.stale { background: #b26a00; }
.badge.absent { background: #5b6472; } .badge.init_failed { background: #b3261e; }
.err { color: #ff8a80; font-size: 12px; margin-bottom: 6px; overflow-wrap: anywhere; }
.err[hidden], .grid[hidden], .none[hidden] { display: none; }
.none { color: var(--mut); padding: 24px 0; text-align: center; }
.grid { display: grid; gap: 2px; }
.cell { position: relative; aspect-ratio: 1; display: flex; align-items: center; justify-content: center; border-radius: 3px;
        color: #fff; font-weight: 600; font-variant-numeric: tabular-nums; text-shadow: 0 1px 2px rgba(0,0,0,.6); }
.r4 .cell { font-size: clamp(14px, 4vw, 20px); } .r8 .cell { font-size: clamp(8px, 2.2vw, 12px); }
.cell.lc::after { content: ""; position: absolute; top: 3px; right: 3px; width: 5px; height: 5px; border-radius: 50%; background: #fff; opacity: .85; }
.cell.sus { filter: saturate(.35) brightness(.7);
            background-image: repeating-linear-gradient(45deg, rgba(0,0,0,.55) 0 3px, transparent 3px 7px); }
.cell.sus::after { content: "?"; position: absolute; top: 1px; right: 3px; font-size: 11px; color: #ffe082; }
.cell.nt { background: #3a4049 !important; color: #9aa3ad; text-shadow: none; font-weight: 400; }
.legend { margin-top: 18px; color: var(--mut); }
.legend h2 { font-size: 14px; margin: 0 0 6px; color: var(--fg); }
.legend ul { list-style: none; padding: 0; margin: 0 0 8px; display: grid; gap: 4px; }
.legend li { display: flex; gap: 8px; align-items: center; }
.sw { position: relative; flex: none; width: 22px; height: 16px; border-radius: 3px; background: hsl(120 70% 42%); }
.sw.lc::after { content: ""; position: absolute; top: 2px; right: 2px; width: 4px; height: 4px; border-radius: 50%; background: #fff; }
.sw.sus { filter: saturate(.35) brightness(.7); background-image: repeating-linear-gradient(45deg, rgba(0,0,0,.55) 0 3px, transparent 3px 7px); }
.sw.nt { background: #3a4049; }
</style>
</head>
<body>
<div id="banner" hidden>Disconnected from the drone - reconnecting...</div>
<h1>VL53L5CX grid viewer</h1>
<div class="bar">
  <label>Colour scale 0 &ndash; <input id="maxmm" type="number" min="100" max="10000" step="100" value="2000"> mm</label>
  <span>near</span><div id="scale"></div><span>far</span>
</div>
<div id="cards"></div>
<div class="legend">
  <h2>Status legend</h2>
  <ul>
    <li><span class="sw"></span><span id="lg5"></span></li>
    <li><span class="sw lc"></span><span id="lg69"></span></li>
    <li><span class="sw sus"></span><span id="lg413"></span></li>
    <li><span class="sw nt"></span><span id="lg255"></span></li>
  </ul>
  <div id="lgall"></div>
</div>
<script>
"use strict";
const STATUS_TEXT = __STATUS_TEXT__;
const LEGEND = __LEGEND__;
const $ = (id) => document.getElementById(id);
let maxMm = 2000, last = [], lastMsg = Date.now();
const cards = new Map();

try { const v = parseInt(localStorage.getItem("tofMaxMm"), 10); if (v > 0) maxMm = v; } catch (e) {}
$("maxmm").value = maxMm;
$("maxmm").addEventListener("input", () => {
  const v = parseInt($("maxmm").value, 10);
  if (!(v > 0)) return;
  maxMm = v;
  try { localStorage.setItem("tofMaxMm", String(v)); } catch (e) {}
  render(last);
});
$("scale").style.background = "linear-gradient(90deg, hsl(0 70% 42%), hsl(60 70% 42%), hsl(120 70% 42%), hsl(180 70% 42%), hsl(240 70% 42%))";
$("lg5").textContent = "5: " + STATUS_TEXT[5] + " (normal cell)";
$("lg69").textContent = "6 / 9: " + STATUS_TEXT[6] + "; " + STATUS_TEXT[9] + " (dot in the corner)";
$("lg413").textContent = "4 / 13 (and other codes): " + STATUS_TEXT[4] + "; " + STATUS_TEXT[13] + " (hatched, dim, ?)";
$("lg255").textContent = "255: " + STATUS_TEXT[255] + " (----)";
$("lgall").textContent = LEGEND;

function colorFor(mm) {
  const t = Math.min(Math.max(mm / maxMm, 0), 1);
  return "hsl(" + Math.round(240 * t) + " 70% 42%)";
}

function makeCard(ch) {
  const root = document.createElement("div");
  root.className = "card";
  root.innerHTML = '<div class="head"><b></b><span class="badge"></span><span class="fps"></span>' +
    '<span class="temp"></span><span class="errs"></span><span class="age"></span></div>' +
    '<div class="err" hidden></div><div class="none" hidden></div><div class="grid" hidden></div>';
  const q = (s) => root.querySelector(s);
  const card = { root, name: q("b"), badge: q(".badge"), fps: q(".fps"), temp: q(".temp"), errs: q(".errs"),
                 age: q(".age"), err: q(".err"), none: q(".none"), grid: q(".grid") };
  card.name.textContent = "Channel " + ch;
  cards.set(ch, card);
  const container = $("cards");
  container.appendChild(root);
  return card;
}

function paintCell(cell, mm, st) {
  let cls = "cell";
  if (st === 255) cls += " nt";
  else if (st === 6 || st === 9) cls += " lc";
  else if (st !== 5) cls += " sus";
  cell.className = cls;
  cell.style.backgroundColor = st === 255 ? "" : colorFor(mm);
  cell.textContent = st === 255 ? "----" : String(mm);
  cell.title = "status " + st + ": " + (STATUS_TEXT[st] || "see ST UM2884") + (st === 255 ? "" : " (" + mm + " mm)");
}

function update(s) {
  const card = cards.get(s.channel) || makeCard(s.channel);
  card.root.classList.toggle("stale", s.state === "stale");
  card.badge.textContent = s.state.replace("_", " ");
  card.badge.className = "badge " + s.state;
  card.fps.textContent = s.fps.toFixed(1) + " fps";
  card.temp.textContent = s.die_temp_c === null ? "-- °C" : s.die_temp_c + " °C";
  card.errs.textContent = "err " + s.i2c_errors;
  card.age.textContent = s.last_frame_age_ms === null ? "no frame" : "age " + s.last_frame_age_ms + " ms";
  card.err.textContent = s.error || "";
  card.err.hidden = !s.error;
  const rows = s.distance_mm;
  if (!rows) {
    card.grid.hidden = true;
    card.none.hidden = false;
    card.none.textContent = s.state === "absent" ? "no sensor" : "no data";
    return;
  }
  card.none.hidden = true;
  card.grid.hidden = false;
  const n = s.res * s.res;
  if (card.grid.children.length !== n) {
    card.grid.textContent = "";
    for (let i = 0; i < n; i++) card.grid.appendChild(document.createElement("div"));
    card.grid.style.gridTemplateColumns = "repeat(" + s.res + ", 1fr)";
    card.grid.className = "grid r" + s.res;
  }
  for (let r = 0; r < s.res; r++)
    for (let c = 0; c < s.res; c++)
      paintCell(card.grid.children[r * s.res + c], rows[r][c], s.status[r][c]);
}

function render(list) { last = list; list.forEach(update); }

function connect() {
  const es = new EventSource("/events");
  es.onopen = () => { $("banner").hidden = true; };
  es.onmessage = (ev) => {
    lastMsg = Date.now();
    $("banner").hidden = true;
    render(JSON.parse(ev.data));
  };
  es.onerror = () => { $("banner").hidden = false; };  // EventSource reconnects by itself
}
setInterval(() => { if (Date.now() - lastMsg > 4000) $("banner").hidden = false; }, 1000);
connect();
</script>
</body>
</html>
"""

PAGE = _PAGE.replace("__STATUS_TEXT__", json.dumps({str(k): v for k, v in tofstatus.TEXT.items()})).replace(
    "__LEGEND__", json.dumps(tofstatus.LEGEND)
)


if __name__ == "__main__":
    raise SystemExit(main())
