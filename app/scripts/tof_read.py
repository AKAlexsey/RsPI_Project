#!/usr/bin/env python3
"""Read VL53L5CX ToF sensors behind the TCA9548A mux (spec 4.9).

    swarm-run tof_read.py --channel 0            # one sensor, 5 frames
    swarm-run tof_read.py --all --frames 3       # channels 0-5

Status codes (ST ULD): 5 = valid; 6/9 = valid with lower confidence; 13 = a target was found but the data is
inconsistent (crosstalk / cover-glass reflection / multipath - treat as suspect); 255 = no target.
Grids are printed as the legacy test_tof_4x4.py did: scene-corrected (--raw keeps the buffer order).
The sensor firmware (84 KB) is uploaded by the C driver on every start; --skip-init reuses a running sensor.
"""

from __future__ import annotations

import argparse
import collections
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import config, devices, i2c, tofstatus  # noqa: E402

SENSOR_ADDR = 0x29
DEFAULT_ALL_CHANNELS = "0-5"
INIT_RETRIES = 3  # the firmware upload occasionally fails with OSError 5 (legacy test_tof_4x4.py)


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
    args = p.parse_args(argv)
    if args.channel is None and not args.all:
        args.channel = 0
    return args


def init_sensor(bus, skip_init: bool, resolution: int, freq: int):
    from vl53l5cx_ctypes import VL53L5CX

    last: Exception | None = None
    for attempt in range(1, INIT_RETRIES + 1):
        try:
            sensor = VL53L5CX(i2c_addr=SENSOR_ADDR, i2c_dev=bus, skip_init=skip_init)
            sensor.set_resolution(resolution * resolution)  # must precede start_ranging()
            sensor.set_ranging_frequency_hz(freq)
            sensor.start_ranging()
            return sensor
        except (OSError, RuntimeError) as exc:
            last = exc
            print(f"  init attempt {attempt}/{INIT_RETRIES} failed: {exc}")
            time.sleep(1.0)
    raise RuntimeError(f"sensor init failed after {INIT_RETRIES} attempts: {last}")


def print_frame(np, data, res: int, raw: bool, number: int, total: int) -> collections.Counter:
    n = res * res
    dist = np.array(data.distance_mm).flatten()[:n].reshape(res, res)
    status = np.array(data.target_status).flatten()[:n].reshape(res, res)
    if not raw:
        dist, status = np.fliplr(dist), np.fliplr(status)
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
        sensor = init_sensor(bus, args.skip_init, args.resolution, freq)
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
