#!/usr/bin/env python3
"""Scan the Pi I2C bus, then every TCA9548A mux channel (spec 4.9).

    swarm-run i2c_scan.py                 # bus + channels 0-7
    swarm-run i2c_scan.py --channels 0-5  # only the six ToF channels

Expected on a drone: 0x70 (mux) on the bare bus, and 0x29 (VL53L5CX) behind every channel that has a sensor.
All mux channels are switched off before the bare-bus scan (a leftover channel would show its devices there) and
again when the scan ends.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import config, devices, i2c  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--bus", type=int, default=int(config.get("I2C_BUS", str(i2c.DEFAULT_BUS))), help="I2C bus number (default 1)")
    p.add_argument("--mux", type=lambda s: int(s, 0), default=i2c.DEFAULT_MUX_ADDR, help="TCA9548A address (default 0x70)")
    p.add_argument("--channels", default="0-7", help="mux channels to scan, e.g. 0-5 or 0,2 (default 0-7)")
    p.add_argument("--no-mux", action="store_true", help="scan only the bare bus")
    return p.parse_args(argv)


def fmt(addrs: list[int]) -> str:
    return " ".join(f"0x{a:02x}" for a in addrs) if addrs else "-"


def mux_off(bus, mux_addr: int) -> bool:
    """Disable all mux channels; False when no mux answers at `mux_addr`."""
    try:
        i2c.disable_all(bus, mux_addr)
    except OSError:
        return False
    return True


def run_scan(bus, args: argparse.Namespace) -> int:
    mux_present = mux_off(bus, args.mux)  # start from a clean bus: no channel may leak into the root scan
    try:
        found = i2c.scan(bus)
        print(f"/dev/i2c-{args.bus} (no channel selected): {fmt(found)}")
        for addr in found:
            print(f"    0x{addr:02x}  {i2c.label(addr)}")
        if args.no_mux:
            return 0
        if not mux_present or args.mux not in found:
            print(f"WARN: mux 0x{args.mux:02x} not found - cannot scan channels", file=sys.stderr)
            return 1

        total = 0
        for channel in i2c.parse_channels(args.channels):
            i2c.select_channel(bus, args.mux, channel)
            behind = i2c.scan(bus, skip=[args.mux])
            total += len(behind)
            print(f"mux 0x{args.mux:02x} channel {channel}: {fmt(behind)}")
            for addr in behind:
                print(f"    0x{addr:02x}  {i2c.label(addr)}")
        print(f"{total} device(s) behind the mux; all channels switched off")
        return 0
    finally:
        if mux_present:
            mux_off(bus, args.mux)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    device = f"/dev/i2c-{args.bus}"
    devices.require_free(device)

    from smbus2 import SMBus

    try:
        bus = SMBus(args.bus)
    except OSError as exc:
        print(f"ERROR: cannot open {device}: {exc} (is I2C enabled and is the user in the i2c group?)", file=sys.stderr)
        return 1

    with bus:
        return run_scan(bus, args)


if __name__ == "__main__":
    raise SystemExit(main())
