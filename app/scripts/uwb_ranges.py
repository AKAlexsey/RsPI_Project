#!/usr/bin/env python3
"""Print the UWB state and the live ranges to the other drones, through swarm.api (read-only, no lease, no command).

    swarm-run uwb_ranges.py                 # 5 s of output, one block per second, then exit
    swarm-run uwb_ranges.py --seconds 20    # longer
    swarm-run uwb_ranges.py --once          # one block as soon as the first values are there
    swarm-run uwb_ranges.py --json --seconds 3   # one JSON object (what `make verify` reads): waits up to 3 s for a fresh range

A block shows the UWB state of this drone's ESP32 (`drone.esp32.uwb`) and one line per peer (`drone.esp32.ranges`): the distance
in metres, the quality 0..100, the age and whether the range is stale. **Ranges are information only: they never move the drone.**

With firmware or hardware that has no UWB (no "uwb" capability, or the module is absent) it prints "UWB: not available" and
exits 0: that is a normal state, not an error.
Exit codes: 0 done, 2 no esp32.* value at all (is swarm-comm running?).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm.api import Drone  # noqa: E402

EXIT_OK = 0
EXIT_NO_DATA = 2
CLIENT = "uwb_ranges"
UNAVAILABLE = "UWB: not available"


def has_esp32(drone: Drone) -> bool:
    return any(drone.value(t) is not None for t in ("esp32.service", "esp32.link", "esp32.status"))


def available(drone: Drone) -> bool:
    """The firmware reports the "uwb" capability and a module state other than absent."""
    link, uwb = drone.esp32.link, drone.esp32.uwb
    return bool(link and "uwb" in link.caps and uwb is not None and uwb.state != "absent")


def render(drone: Drone) -> str:
    if not available(drone):
        link, uwb = drone.esp32.link, drone.esp32.uwb
        why = "no esp32.link yet" if link is None else ("no \"uwb\" capability" if "uwb" not in link.caps else f"module state {uwb.state if uwb else 'unknown'}")
        return f"{UNAVAILABLE} ({why})"
    uwb = drone.esp32.uwb
    lines = [f"UWB: state={uwb.state} dev_id={uwb.dev_id} participants={uwb.participants} ok={uwb.ok} fail={uwb.fail} outlier={uwb.outlier} sched_age_ms={uwb.sched_age_ms}"]
    ranges = drone.esp32.ranges
    if not ranges:
        lines.append("  no ranges (no UWB peer in range, or none ranged yet)")
    for peer, entry in sorted(ranges.items()):
        lines.append(f"  {peer:<10} {entry.distance_m:7.3f} m  quality {entry.quality:3d}  age {entry.age_ms:6.0f} ms  {'STALE' if entry.stale else 'ok'}")
    return "\n".join(lines)


def summary(drone: Drone) -> dict:
    """The machine-readable state (`--json`): never raises, whatever the firmware has."""
    link, uwb = drone.esp32.link, drone.esp32.uwb
    return {
        "available": available(drone), "caps_uwb": bool(link and "uwb" in link.caps), "state": uwb.state if uwb else None,
        "participants": uwb.participants if uwb else None,
        "ranges": [  # without a working module there are no ranges worth reporting
            {"peer": peer, "distance_m": r.distance_m, "quality": r.quality, "age_ms": round(r.age_ms), "stale": r.stale}
            for peer, r in sorted(drone.esp32.ranges.items())
            if available(drone)
        ],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--seconds", type=float, default=5.0, help="how long to print (default 5)")
    p.add_argument("--interval", type=float, default=1.0, help="seconds between blocks (default 1)")
    p.add_argument("--wait-s", type=float, default=6.0, help="how long to wait for esp32.link and esp32.status (default 6; the status comes every 5 s)")
    p.add_argument("--json", action="store_true", help="print one JSON object after waiting up to --seconds for a fresh range, then exit")
    p.add_argument("--once", action="store_true", help="print one block and exit")
    ns = p.parse_args(argv)
    if ns.interval <= 0 or ns.seconds < 0:
        p.error("--interval must be > 0 and --seconds >= 0")
    return ns


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    try:
        with Drone(client=CLIENT) as drone:
            deadline = time.monotonic() + ns.wait_s
            while not (has_esp32(drone) and drone.esp32.link and drone.esp32.status) and time.monotonic() < deadline:
                time.sleep(0.05)
            if not has_esp32(drone):
                print("no esp32.* value: is swarm-comm running? (systemctl status swarm-comm)")
                return EXIT_NO_DATA
            if ns.json:
                end = time.monotonic() + ns.seconds
                while available(drone) and not any(not r.stale for r in drone.esp32.ranges.values()) and time.monotonic() < end:
                    time.sleep(0.05)
                print(json.dumps(summary(drone)))
                return EXIT_OK
            if not available(drone):
                print(render(drone))  # "UWB: not available (...)": old firmware or no module, a normal state
                return EXIT_OK
            end = time.monotonic() + (0.0 if ns.once else ns.seconds)
            while True:
                print(f"--- {time.strftime('%H:%M:%S')} ---\n{render(drone)}", flush=True)
                left = end - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(ns.interval, left))
    except KeyboardInterrupt:
        pass
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
