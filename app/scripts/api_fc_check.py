#!/usr/bin/env python3
"""Read example for `drone.fc` (swarm.api): print the flight mode, armed, guided and the yaw, each with its age.

    swarm-run api_fc_check.py

The smallest program that uses `Drone()`: it waits up to --wait-s for the first values, prints one line and exits.
Read-only: no command is sent and no lease is taken, so it is safe while swarm-fc runs (and while the FC is armed).
Exit codes: 0 status and attitude were seen, 2 not (is swarm-fc running and the FC connected?).
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm.api import Drone  # noqa: E402

EXIT_OK = 0
EXIT_NO_DATA = 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--wait-s", type=float, default=3.0, help="how long to wait for the first values (default 3)")
    ns = p.parse_args(argv)
    with Drone(client="api_fc_check") as drone:
        deadline = time.monotonic() + ns.wait_s
        while (drone.fc.status is None or drone.fc.attitude is None) and time.monotonic() < deadline:
            time.sleep(0.05)
        status, attitude = drone.fc.status, drone.fc.attitude
        if status is None or attitude is None:
            print("no fc.status / fc.attitude: is swarm-fc running and the FC connected? (systemctl status swarm-fc)")
            return EXIT_NO_DATA
        print(
            f"mode={status.mode} armed={status.armed} guided={status.guided} connected={status.connected} "
            f"yaw={attitude.yaw:.1f} deg | status age_s={status.age_s:.2f} stale={status.stale} "
            f"| attitude age_s={attitude.age_s:.2f} stale={attitude.stale}"
        )
        if drone.fc.events:
            last = drone.fc.events[-1]
            print(f"last event: [{last.severity}] {last.text}{' [snapshot]' if last.from_snapshot else ''} (age_s={last.age_s:.1f})")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
