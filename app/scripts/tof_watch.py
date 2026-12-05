#!/usr/bin/env python3
"""Live view of the swarm-tof bus topics, one block per second (for the hand test and bench checks).

    swarm-run tof_watch.py                  # runs until Ctrl-C
    swarm-run tof_watch.py --seconds 10     # 10 blocks, then exit
    swarm-run tof_watch.py --once           # one block (waits up to 3 s for the first topics)

Shows `tof.service` (state, detail), the sectors of the horizontal sensors (`min_m` of `tof.obstacles`), `up_min_m` /
`down_min_m`, and the health of every sensor (state, measured rate, configured resolution and rate). A hand 20-30 cm in
front of a sensor must lower that sensor's `min_m` (or `up_min_m` for the top sensor) and nothing else.
`--grid NAME` also prints that sensor's latest frame as a res x res grid, first as delivered by the driver (row-major,
raw order), then as the code puts it in the scene (`swarm.tof.geometry`: left/right and top/bottom as seen looking along
the sensor axis). Used to check the zone order with a hand: cover the sensor's left half and see which raw columns drop.
Pure bus subscriber: opens no hardware, so it is safe while swarm-tof runs. Run it on the Pi.
Exit codes: 0 ok, 2 no `tof.*` message at all (is swarm-tof running?).
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import time
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import bus, tofstatus  # noqa: E402
from swarm.tof import geometry  # noqa: E402

EXIT_OK = 0
EXIT_NO_DATA = 2
FIRST_DATA_WAIT_S = 3.0


def _fmt_m(value: Any) -> str:
    return "  --  " if value is None else f"{value:6.3f}"


def render(latest: dict[str, Any], now_ms: int | None = None) -> str:
    """One text block from the latest payload of each topic (pure: the tests call it with synthetic payloads)."""
    now_ms = bus.now_ms() if now_ms is None else now_ms
    service = latest.get("tof.service") or {}
    health = latest.get("tof.health") or {}
    obstacles = latest.get("tof.obstacles") or {}
    names = {s.get("sensor"): s.get("name", f"#{s.get('sensor')}") for s in health.get("sensors", [])}

    def age(payload: dict[str, Any]) -> str:
        return f"{(now_ms - payload['ts_ms']) / 1000:.1f}s" if payload and "ts_ms" in payload else "n/a"

    lines = [f"tof.service {service.get('state', '?'):<9} {service.get('detail', '')}  (age {age(service)})"]
    if obstacles:
        lines.append(
            f"obstacles   band +-{obstacles.get('band_m', '?')} m   up_min_m {_fmt_m(obstacles.get('up_min_m')).strip()}   "
            f"down_min_m {_fmt_m(obstacles.get('down_min_m')).strip()}  (age {age(obstacles)})"
        )
        for sector in obstacles.get("sectors", []):
            name = names.get(sector.get("sensor"), f"yaw {sector.get('yaw_deg')}")
            flag = " " if sector.get("valid") else "x"
            lines.append(f"  sector {name:<10} yaw {sector.get('yaw_deg', 0):7.1f}  width {sector.get('width_deg', 0):5.1f}  min_m {_fmt_m(sector.get('min_m'))} {flag}")
    else:
        lines.append("obstacles   (none yet)")
    for s in health.get("sensors", []):
        extra = f"  {s['detail']}" if s.get("detail") else ""
        lines.append(
            f"  sensor {s.get('name', '#' + str(s.get('sensor'))):<10} ch{s.get('channel')}  {s.get('state', '?'):<8} "
            f"{s.get('rate_hz', 0):5.1f} Hz of {s.get('hz', '?')} ({s.get('res', '?')}x{s.get('res', '?')}){extra}"
        )
    if "loop_ms_avg" in health:
        lines.append(f"  loop {health['loop_ms_avg']} ms avg, {health.get('loop_ms_max')} ms max")
    return "\n".join(lines)


def _grid_text(values: list[int], size: int, status: list[int]) -> list[str]:
    lines = []
    for row in range(size):
        cells = []
        for col in range(size):
            i = row * size + col
            mark = " " if tofstatus.is_usable(status[i]) else "x"
            cells.append(f"{values[i]:5d}{mark}")
        lines.append("   " + " ".join(cells))
    return lines


def render_grid(frame: dict[str, Any] | None) -> str:
    """The latest frame of one sensor as two grids (raw buffer order, then the scene as the code maps it); `x` = not a valid zone."""
    if not frame:
        return "grid: no tof.frame of that sensor yet"
    size = int(frame["res"])
    dist, status = frame["distance_mm"], frame["status"]
    scene_dist, scene_status = [0] * (size * size), [0] * (size * size)
    for index in range(size * size):
        row, col = geometry.scene_row_col(index, size)
        scene_dist[row * size + col], scene_status[row * size + col] = dist[index], status[index]
    head = f"grid of {frame.get('name', '#' + str(frame.get('sensor')))} (mm, x = not valid)"
    return "\n".join(
        [head, " raw buffer order (row 0 first, as delivered):", *_grid_text(dist, size, status),
         " scene order (as the code maps it; row 0 = top, col 0 = the sensor's left):", *_grid_text(scene_dist, size, scene_status)]
    )  # fmt: skip


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--seconds", type=float, default=None, help="stop after this many seconds (default: run until Ctrl-C)")
    p.add_argument("--once", action="store_true", help="print one block and exit")
    p.add_argument("--grid", metavar="NAME", default=None, help="also print the latest frame of this sensor (name, as in tof_config) as a grid")
    p.add_argument("--interval", type=float, default=1.0, help="seconds between blocks (default 1)")
    ns = p.parse_args(argv)
    if ns.interval <= 0:
        p.error("--interval must be > 0")
    return ns


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    latest: dict[str, Any] = {}
    frame: dict[str, Any] | None = None
    started = time.monotonic()
    next_print = started + ns.interval
    printed = 0
    try:
        with bus.Subscriber("tof", ["tof."]) as sub:
            while True:
                now = time.monotonic()
                if ns.once and printed == 0 and ("tof.service" in latest and "tof.obstacles" in latest and "tof.health" in latest):
                    next_print = now
                if now >= next_print:
                    if not latest:
                        if now - started >= FIRST_DATA_WAIT_S:
                            print("no tof.* message: is swarm-tof running? (systemctl status swarm-tof)", file=sys.stderr)
                            return EXIT_NO_DATA
                    else:
                        print(f"--- {time.strftime('%H:%M:%S')} ---\n{render(latest)}", flush=True)
                        if ns.grid:
                            print(render_grid(frame), flush=True)
                        printed += 1
                        if ns.once:
                            return EXIT_OK
                    next_print = now + ns.interval
                if ns.seconds is not None and now - started >= ns.seconds:
                    return EXIT_OK
                msg = sub.recv(timeout_ms=100)
                if msg is not None:
                    if msg[0] == "tof.frame":
                        if ns.grid and msg[1].get("name") == ns.grid:
                            frame = msg[1]
                    else:
                        latest[msg[0]] = msg[1]
    except KeyboardInterrupt:
        return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
