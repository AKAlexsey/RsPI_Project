#!/usr/bin/env python3
"""Read example for swarm.api: print every `fc` and `tof` value with its age and staleness.

    swarm-run api_read.py                 # one block (waits up to --wait-s for the first values), then exit
    swarm-run api_read.py --watch         # a block per second until Ctrl-C
    swarm-run api_read.py --watch --seconds 20

This is what a program sees through `swarm.api.Drone`: typed values, `.age_s`, `.stale` (a value is stale when it is older
than 3 x its topic period, at least 1 s; `tof.obstacles` 0.5 s), `None` for a topic that never arrived. It only reads: no
command is sent and no lease is taken, so it is safe while the services run. A service that is down gives `None` (or
`STALE` values after it stopped); starting it again brings the values back without restarting this script.
Exit codes: 0 some value was seen, 2 nothing at all (are swarm-fc / swarm-tof running?).
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import time
from collections.abc import Callable

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm.api import Drone, Value  # noqa: E402

EXIT_OK = 0
EXIT_NO_DATA = 2
CLIENT = "api_read"


def _m(value: float | None) -> str:
    return "--" if value is None else f"{value:.3f}"


def _num(value: float | None, digits: int = 2) -> str:
    return "--" if value is None else f"{value:.{digits}f}"


def _prefix(label: str, value: Value | None) -> str:
    if value is None:
        return f"{label:<18} None (never received)"
    return f"{label:<18} age {value.age_s:6.2f} s  {'STALE' if value.stale else 'ok   '}"


def _status(v) -> str:
    lease = f" lease={v.lease['client']}" if v.lease else ""
    return f"mode={v.mode} armed={v.armed} guided={v.guided} connected={v.connected} control={v.control_mode}{lease}"


def _attitude(v) -> str:
    return f"roll={_num(v.roll)} pitch={_num(v.pitch)} yaw={_num(v.yaw)} deg"


def _position(v) -> str:
    return f"x={_num(v.x)} y={_num(v.y)} z={_num(v.z)} m  alt_m={_num(v.alt_m)} valid={v.valid}"


def _lidar(v) -> str:
    return f"altitude_m={_num(v.altitude_m)} valid={v.valid}"


def _flow(v) -> str:
    return f"quality={v.quality} valid={v.valid}"


def _battery(v) -> str:
    return f"{_num(v.voltage_v)} V  current_a={_num(v.current_a)} remaining_pct={_num(v.remaining_pct, 0)}"


def _gps(v) -> str:
    return f"fix_type={v.fix_type} satellites={v.satellites}"


def _service(v) -> str:
    return f"state={v.state} uptime={v.uptime_s:.0f} s  {v.detail}".rstrip()


SIMPLE: list[tuple[str, str, Callable]] = [
    ("fc.service", "fc.service", _service), ("fc.status", "fc.status", _status), ("fc.attitude", "fc.attitude", _attitude),
    ("fc.position", "fc.local_position", _position), ("fc.lidar_altitude", "fc.lidar_altitude", _lidar), ("fc.flow", "fc.flow", _flow),
    ("fc.battery", "fc.battery", _battery), ("fc.gps", "fc.gps", _gps),
]  # fmt: skip


def render(drone: Drone) -> str:
    """One text block with the current value of every `fc` and `tof` topic (pure reads of `drone`)."""
    lines: list[str] = []
    for label, topic, fmt in SIMPLE:
        value = drone.value(topic)
        lines.append(_prefix(label, value) + (f"  {fmt(value)}" if value is not None else ""))
    events = drone.fc.events
    lines.append(f"{'fc.events':<18} {len(events)} recent" + (f", last: [{events[-1].severity}] {events[-1].text}" if events else ""))
    tof_service = drone.service("tof")
    lines.append(_prefix("tof.service", tof_service) + (f"  {_service(tof_service)}" if tof_service else ""))
    obstacles = drone.tof.obstacles
    lines.append(_prefix("tof.obstacles", obstacles) + (f"  band=+-{_m(obstacles.band_m)} up_min_m={_m(obstacles.up_min_m)} down_min_m={_m(obstacles.down_min_m)}" if obstacles else ""))
    if obstacles:
        for s in obstacles.sectors:
            lines.append(f"  sector yaw {s.yaw_deg:7.1f} width {s.width_deg:5.1f}  min_m {_m(s.min_m)}  {'valid' if s.valid else 'no data'}")
    health = drone.tof.health
    lines.append(_prefix("tof.health", health) + (f"  {len(health.sensors)} sensors" if health else ""))
    if health:
        for h in health.sensors:
            lines.append(f"  sensor {h.sensor} ch{h.channel} {h.name or '':<8} {h.state:<8} {_num(h.rate_hz, 1)} Hz of {_num(h.hz, 0)}")
    points = drone.tof.points
    frames = drone.tof.frames
    lines.append(f"{'tof.frames':<18} {len(frames)} sensors with frames, {len(points)} with fresh body-frame points")
    for sensor, pts in points.items():
        nearest = min(pts, key=lambda p: p[0] ** 2 + p[1] ** 2 + p[2] ** 2) if pts else None
        where = "" if nearest is None else f"  nearest ({nearest[0]:.2f}, {nearest[1]:.2f}, {nearest[2]:.2f}) m"
        lines.append(f"  sensor {sensor}: {len(pts)} valid points{where}")
    return "\n".join(lines)


def has_data(drone: Drone) -> bool:
    return any(drone.value(topic) is not None for _, topic, _ in SIMPLE) or any(drone.value(t) is not None for t in ("tof.obstacles", "tof.health", "tof.service"))


def settled(drone: Drone) -> bool:
    """Some value is there, and (when swarm-tof answered) its first frames too: frames are not in the snapshot."""
    return has_data(drone) and (drone.service("tof") is None or bool(drone.tof.frames))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--watch", action="store_true", help="print a block every --interval seconds (default: one block, then exit)")
    p.add_argument("--seconds", type=float, default=None, help="with --watch: stop after this many seconds (default: until Ctrl-C)")
    p.add_argument("--interval", type=float, default=1.0, help="seconds between blocks with --watch (default 1)")
    p.add_argument("--wait-s", type=float, default=2.0, help="how long to wait for the first value (default 2)")
    ns = p.parse_args(argv)
    if ns.interval <= 0:
        p.error("--interval must be > 0")
    return ns


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    seen = False
    try:
        with Drone(client=CLIENT) as drone:
            deadline = time.monotonic() + ns.wait_s
            while not settled(drone) and time.monotonic() < deadline:
                time.sleep(0.05)
            seen = has_data(drone)
            if not ns.watch:
                print(render(drone) if seen else "no fc.* or tof.* value: are swarm-fc and swarm-tof running? (systemctl status swarm-fc swarm-tof)")
                return EXIT_OK if seen else EXIT_NO_DATA
            end = None if ns.seconds is None else time.monotonic() + ns.seconds
            while end is None or time.monotonic() < end:
                seen = seen or has_data(drone)
                print(f"--- {time.strftime('%H:%M:%S')} ---\n{render(drone)}", flush=True)
                time.sleep(ns.interval)
    except KeyboardInterrupt:
        pass
    return EXIT_OK if seen else EXIT_NO_DATA


if __name__ == "__main__":
    raise SystemExit(main())
