#!/usr/bin/env python3
"""Read VL53L5CX ToF sensors behind the TCA9548A mux (spec 4.9).

    swarm-run tof_read.py --channel 0            # one sensor, 5 frames
    swarm-run tof_read.py --all --frames 3       # channels 0-5

Status codes (ST ULD): 5 = valid; 6/9 = valid with lower confidence; 13 = a target was found but the data is
inconsistent (crosstalk / cover-glass reflection / multipath - treat as suspect); 255 = no target.
Grids are printed as the legacy test_tof_4x4.py did: scene-corrected (--raw keeps the buffer order).
The sensor firmware (84 KB) is uploaded by the C driver on every start; --skip-init reuses a running sensor.
Sensor init runs under a watchdog: the process exits with code 3 (mux switched off) when init does not finish within
--init-timeout seconds or after --max-i2c-errors consecutive I2C errors (the C driver swallows them and would
otherwise spin through the whole firmware upload).
"""

from __future__ import annotations

import argparse
import collections
import os
import pathlib
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import config, devices, i2c, tofstatus  # noqa: E402

SENSOR_ADDR = 0x29
DEFAULT_ALL_CHANNELS = "0-5"
INIT_RETRIES = 3  # the firmware upload occasionally fails with OSError 5 (legacy test_tof_4x4.py)
DEFAULT_INIT_TIMEOUT = 30.0  # seconds; the upload takes ~2 s at 400 kHz, ~5-10 s at 100 kHz
DEFAULT_MAX_I2C_ERRORS = 5  # consecutive failed I2C transfers before init is given up
EXIT_INIT_ABORTED = 3

HINT = (
    "Likely causes: I2C signal integrity (cable length, pull-ups, mux), sensor power, or an I2C clock that is too "
    "high - try a lower i2c_baudrate in the inventory (e.g. 100000) and re-run `make setup`."
)


class CountingBus:
    """Wraps the SMBus handed to the VL53L5CX driver.

    The ctypes callbacks of the driver swallow every exception, so a dead bus makes the C code spin through the whole
    firmware upload. This wrapper counts consecutive failed i2c_rdwr calls (never raising them), and once `max_errors`
    in a row happened (or `abort()` was called) it sets `aborted` and turns further transfers into no-ops.
    """

    def __init__(self, bus, max_errors: int = DEFAULT_MAX_I2C_ERRORS) -> None:
        self._bus = bus
        self.max_errors = max_errors
        self.aborted = threading.Event()
        self.consecutive_errors = 0
        self.total_errors = 0
        self.transfers = 0
        self.last_error: OSError | None = None

    def abort(self) -> None:
        self.aborted.set()

    def i2c_rdwr(self, *msgs) -> None:
        if self.aborted.is_set():
            return
        self.transfers += 1
        try:
            self._bus.i2c_rdwr(*msgs)
        except OSError as exc:
            self.last_error = exc
            self.total_errors += 1
            self.consecutive_errors += 1
            if self.consecutive_errors >= self.max_errors:
                self.aborted.set()
        else:
            self.consecutive_errors = 0

    def __getattr__(self, name):
        return getattr(self._bus, name)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    which = p.add_mutually_exclusive_group()
    which.add_argument("--channel", type=int, help="single mux channel (default 0 when --all is not given)")
    which.add_argument("--all", action="store_true", help=f"all channels of --channels (default {DEFAULT_ALL_CHANNELS})")
    p.add_argument("--channels", default=DEFAULT_ALL_CHANNELS, help="channel list for --all, e.g. 0-5")
    p.add_argument("--frames", type=int, default=5, help="frames to print per sensor (default 5)")
    p.add_argument("--resolution", type=int, choices=(4, 8), default=4, help="zones per side (default 4 = 4x4)")
    p.add_argument("--freq", type=int, default=None, help="ranging frequency in Hz (default 10 for 8x8, 15 for 4x4)")
    p.add_argument("--timeout", type=float, default=5.0, help="seconds to wait per frame (default 5)")
    p.add_argument("--bus", type=int, default=int(config.get("I2C_BUS", str(i2c.DEFAULT_BUS))))
    p.add_argument("--mux", type=lambda s: int(s, 0), default=i2c.DEFAULT_MUX_ADDR, help="TCA9548A address (default 0x70)")
    p.add_argument("--raw", action="store_true", help="do not mirror the grid to scene orientation")
    p.add_argument("--skip-init", action="store_true", help="skip the firmware upload (sensor must still be running)")
    p.add_argument("--init-timeout", type=float, default=DEFAULT_INIT_TIMEOUT,
                   help=f"abort when sensor init takes longer than this many seconds (default {DEFAULT_INIT_TIMEOUT:g})")
    p.add_argument("--max-i2c-errors", type=int, default=DEFAULT_MAX_I2C_ERRORS,
                   help=f"abort init after this many consecutive I2C errors (default {DEFAULT_MAX_I2C_ERRORS})")
    args = p.parse_args(argv)
    if args.channel is None and not args.all:
        args.channel = 0
    return args


def init_sensor(bus, skip_init: bool, resolution: int, freq: int, start_ranging: bool = True):
    """Upload the firmware (unless `skip_init`), set resolution and frequency and, by default, start ranging.
    `start_ranging=False` leaves the sensor configured but idle (tof_web's init child; the parent starts it later)."""
    from vl53l5cx_ctypes import VL53L5CX

    last: Exception | None = None
    for attempt in range(1, INIT_RETRIES + 1):
        try:
            sensor = VL53L5CX(i2c_addr=SENSOR_ADDR, i2c_dev=bus, skip_init=skip_init)
            sensor.set_resolution(resolution * resolution)  # must precede start_ranging()
            sensor.set_ranging_frequency_hz(freq)
            if start_ranging:
                sensor.start_ranging()
            return sensor
        except (OSError, RuntimeError) as exc:
            last = exc
            print(f"  init attempt {attempt}/{INIT_RETRIES} failed: {exc}")
            aborted = getattr(bus, "aborted", None)
            if aborted is not None and aborted.is_set():
                break  # the watchdog gave up: do not spend the remaining retries on a dead bus
            time.sleep(1.0)
    raise RuntimeError(f"sensor init failed after {attempt} attempt{'s' if attempt != 1 else ''}: {last}")


def init_with_watchdog(bus, args: argparse.Namespace, freq: int, on_abort=None, guard: CountingBus | None = None,
                       start_ranging: bool = True):
    """Run init_sensor under a watchdog thread; `on_abort(message)` fires on timeout or repeated I2C errors.

    init_sensor must stay in the main thread: the ctypes driver declares no restype for its C functions, and in any
    other thread malloc hands out 64-bit addresses that get truncated to int (segfault in is_alive). A call stuck in
    the C driver cannot be interrupted, so the default on_abort ends the process with os._exit.
    A caller that keeps using the sensor afterwards (tof_web) passes its own `guard` (a CountingBus around `bus`) so it
    can read the error counters later. `start_ranging=False` is passed on to init_sensor.
    """
    on_abort = on_abort or (lambda message: hard_abort(bus, args.mux, message))
    guard = guard or CountingBus(bus, args.max_i2c_errors)
    stop = threading.Event()

    def watch() -> None:
        deadline = time.monotonic() + args.init_timeout
        while not stop.wait(0.05):
            if guard.consecutive_errors >= guard.max_errors:
                guard.abort()
                on_abort(
                    f"sensor init aborted after {guard.consecutive_errors} consecutive I2C errors "
                    f"({guard.total_errors} errors in {guard.transfers} transfers, last: {guard.last_error}). {HINT}"
                )
                return
            if time.monotonic() >= deadline:
                guard.abort()
                on_abort(f"sensor init did not finish within {args.init_timeout:g} s. {HINT}")
                return

    watchdog = threading.Thread(target=watch, name="tof-init-watchdog", daemon=True)
    watchdog.start()
    try:
        extra = {} if start_ranging else {"start_ranging": False}  # keep the call shape for callers that patch init_sensor
        return init_sensor(guard, args.skip_init, args.resolution, freq, **extra)
    finally:
        stop.set()
        watchdog.join()


def hard_abort(bus, mux_addr: int, message: str) -> None:
    """Report, switch the mux off and end the process (the main thread may be stuck inside the C driver)."""
    print(f"\n  ERROR: {message}", file=sys.stderr, flush=True)
    try:
        i2c.disable_all(bus, mux_addr)
    except OSError as exc:
        print(f"  WARN: could not switch the mux off: {exc}", file=sys.stderr, flush=True)
    sys.stdout.flush()
    os._exit(EXIT_INIT_ABORTED)


def frame_arrays(np, data, res: int, raw: bool):
    """(distance_mm, target_status) of one frame as res x res arrays; mirrored to scene orientation unless `raw`."""
    n = res * res
    dist = np.array(data.distance_mm).flatten()[:n].reshape(res, res)
    status = np.array(data.target_status).flatten()[:n].reshape(res, res)
    if not raw:
        dist, status = np.fliplr(dist), np.fliplr(status)
    return dist, status


def print_frame(np, data, res: int, raw: bool, number: int, total: int) -> collections.Counter:
    dist, status = frame_arrays(np, data, res, raw)
    print(f"  frame {number}/{total}  (distance mm / status; '----' = no target; die temp {int(data.silicon_temp_degc)} C)")
    for r in range(res):
        cells = []
        for c in range(res):
            st = int(status[r, c])
            text = "----" if st == tofstatus.NO_TARGET else str(int(dist[r, c]))
            cells.append(f"{text:>5}/{st:<3}")
        print("   " + " ".join(cells))
    return collections.Counter(int(s) for s in status.flatten())


def read_channel(bus, np, args: argparse.Namespace, channel: int) -> bool:
    print(f"=== mux channel {channel} ===")
    i2c.select_channel(bus, args.mux, channel)
    if not i2c.probe(bus, SENSOR_ADDR):
        print(f"  no device answers at 0x{SENSOR_ADDR:02x} on channel {channel} (sensor missing or not powered)")
        return False
    freq = args.freq or (15 if args.resolution == 4 else 10)
    started = time.monotonic()
    try:
        sensor = init_with_watchdog(bus, args, freq)
    except RuntimeError as exc:
        print(f"  ERROR: {exc}")
        return False
    print(f"  sensor up in {time.monotonic() - started:.1f} s, {args.resolution}x{args.resolution} @ {freq} Hz")

    counts: collections.Counter = collections.Counter()
    got = 0
    try:
        deadline = time.monotonic() + args.timeout
        while got < args.frames and time.monotonic() < deadline:
            if sensor.data_ready():
                got += 1
                counts += print_frame(np, sensor.get_data(), args.resolution, args.raw, got, args.frames)
                deadline = time.monotonic() + args.timeout
            else:
                time.sleep(0.02)
    finally:
        try:
            sensor.stop_ranging()
        except Exception as exc:  # noqa: BLE001 - cleanup must not hide the result
            print(f"  cleanup error (may need a bus reset): {exc}")
    if got < args.frames:
        print(f"  WARN: only {got}/{args.frames} frames arrived within {args.timeout} s")
    total = sum(counts.values()) or 1
    summary = ", ".join(f"{st}: {n} ({100 * n // total}%)" for st, n in sorted(counts.items()))
    print(f"  status counts over {got} frames: {summary or 'none'}")
    for st in sorted(counts):
        print(f"    {st:>3} = {tofstatus.describe(st)}")
    return got > 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        channels = i2c.parse_channels(args.channels) if args.all else [i2c.validate_channel(args.channel)]
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    devices.require_free(f"/dev/i2c-{args.bus}")

    import numpy as np
    from smbus2 import SMBus

    print(tofstatus.LEGEND)
    ok = 0
    with SMBus(args.bus) as bus:
        try:
            for channel in channels:
                ok += read_channel(bus, np, args, channel)
        finally:
            i2c.disable_all(bus, args.mux)
    print(f"{ok}/{len(channels)} channel(s) returned data")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
