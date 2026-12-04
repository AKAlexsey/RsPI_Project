#!/usr/bin/env python3
"""Wait for a flight-controller HEARTBEAT through mavlink-router's UDP endpoint (spec 4.6 / 4.9).

    swarm-run fc_heartbeat.py                       # udpout:127.0.0.1:14553, the 'tools' endpoint
    swarm-run fc_heartbeat.py --mode udpin --port 14553

Default mode is udpout (mavlink-router has a UDP server endpoint on 127.0.0.1; this script sends an onboard-computer
heartbeat (sysid FC_SYSID, component 193, spec 1.3.9) once per second, which registers it with the router). Exit 0 on the first autopilot HEARTBEAT, 1 on timeout
(no FC plugged in, mavlink-router not running, or wrong port). Needs no serial device, so it can run next to the services.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import mavlink_link  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--mode", choices=("udpout", "udpin"), default="udpout", help="pymavlink UDP mode (default udpout)")
    p.add_argument("--host", default=mavlink_link.DEFAULT_HOST)
    p.add_argument("--port", type=int, default=mavlink_link.DEFAULT_PORT, help="UDP port (default 14553, the 'tools' endpoint)")
    p.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for the heartbeat (default 10)")
    p.add_argument("--count", type=int, default=1, help="heartbeats to print before exiting (default 1)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    target = mavlink_link.connection_string(args.mode, args.host, args.port)
    print(f"connecting {target}, waiting up to {args.timeout:.0f} s for HEARTBEAT ...")
    conn = mavlink_link.connect(args.mode, args.host, args.port, component=mavlink_link.COMPONENT_TOOLS)
    try:
        for i in range(1, args.count + 1):
            msg = mavlink_link.wait_heartbeat(conn, args.timeout)
            if msg is None:
                print(f"FAIL: no HEARTBEAT on {target} within {args.timeout:.0f} s. Is the FC plugged in (/dev/fc) and "
                      "mavlink-router running with this endpoint?", file=sys.stderr)
                return 1
            print(f"HEARTBEAT {i}/{args.count}: {mavlink_link.describe_heartbeat(msg)}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
