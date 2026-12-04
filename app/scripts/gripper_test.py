#!/usr/bin/env python3
"""Open/close the MG92B gripper through the flight controller with MAV_CMD_DO_GRIPPER (spec 4.9).

    swarm-run gripper_test.py --yes-props-removed --action cycle

The servo is wired to the FC (SERVO5), not to the Pi. The FC needs the gripper enabled (ArduPilot GRIP_ENABLE=1,
GRIP_TYPE=1 servo, SERVO5_FUNCTION=28); this project does not manage FC parameters in iteration 1.

SAFETY: this commands the flight controller. Run it with the PROPELLERS REMOVED. The script refuses to run
without --yes-props-removed.
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import mavlink_link  # noqa: E402

GRIPPER_RELEASE = 0  # MAV_CMD_DO_GRIPPER param2: GRIPPER_ACTION_RELEASE (open)
GRIPPER_GRAB = 1     # GRIPPER_ACTION_GRAB (close)
WARNING = """\
!!! SAFETY: this sends a command to the flight controller. !!!
!!! Make sure the PROPELLERS ARE REMOVED before continuing. !!!"""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yes-props-removed", action="store_true", help="REQUIRED: confirms the propellers are removed")
    p.add_argument("--action", choices=("open", "close", "cycle"), default="cycle", help="open = release, close = grab, cycle = open, close, open")
    p.add_argument("--instance", type=int, default=1, help="gripper instance (default 1)")
    p.add_argument("--hold", type=float, default=2.0, help="seconds between steps of a cycle (default 2)")
    p.add_argument("--mode", choices=("udpout", "udpin"), default="udpout")
    p.add_argument("--host", default=mavlink_link.DEFAULT_HOST)
    p.add_argument("--port", type=int, default=mavlink_link.DEFAULT_PORT)
    p.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for the heartbeat / ack (default 10)")
    return p.parse_args(argv)


def send_gripper(conn, msg, instance: int, action: int, timeout_s: float) -> int | None:
    """Send MAV_CMD_DO_GRIPPER; return the COMMAND_ACK result (0 = accepted) or None if no ack arrived."""
    from pymavlink import mavutil

    cmd = mavutil.mavlink.MAV_CMD_DO_GRIPPER
    conn.mav.command_long_send(msg.get_srcSystem(), msg.get_srcComponent(), cmd, 0, instance, action, 0, 0, 0, 0, 0)
    ack = conn.recv_match(type="COMMAND_ACK", blocking=True, timeout=timeout_s)
    while ack is not None and ack.command != cmd:
        ack = conn.recv_match(type="COMMAND_ACK", blocking=True, timeout=timeout_s)
    return None if ack is None else ack.result


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    print(WARNING, file=sys.stderr)
    if not args.yes_props_removed:
        print("REFUSING to run: pass --yes-props-removed once the propellers are physically removed.", file=sys.stderr)
        return 2

    steps = {"open": [GRIPPER_RELEASE], "close": [GRIPPER_GRAB], "cycle": [GRIPPER_RELEASE, GRIPPER_GRAB, GRIPPER_RELEASE]}[args.action]
    conn = mavlink_link.connect(args.mode, args.host, args.port, component=mavlink_link.COMPONENT_TOOLS)
    try:
        beat = mavlink_link.wait_heartbeat(conn, args.timeout)
        if beat is None:
            print("FAIL: no flight-controller HEARTBEAT (FC not connected or mavlink-router not running)", file=sys.stderr)
            return 1
        print(f"FC found: {mavlink_link.describe_heartbeat(beat)}")
        for index, action in enumerate(steps):
            name = "GRAB (close)" if action == GRIPPER_GRAB else "RELEASE (open)"
            result = send_gripper(conn, beat, args.instance, action, args.timeout)
            print(f"DO_GRIPPER instance={args.instance} {name}: " + ("no COMMAND_ACK" if result is None else f"ack result={result}"))
            if result not in (None, 0):
                print("FAIL: the FC rejected the command (is GRIP_ENABLE=1 set?)", file=sys.stderr)
                return 1
            if index < len(steps) - 1:
                time.sleep(args.hold)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
