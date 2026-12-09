"""The one place of swarm-fc that talks MAVLink; the tests replace `open_link` with a fake connection.

Written against swarm.mavlink_link (spec 1.3.9): the onboard-computer identity, component 191 (`COMPONENT_SWARM_FC`), the vehicle's
sysid as the source system, and the helpers `send_heartbeat` / `is_autopilot_heartbeat`. pymavlink is imported lazily: the laptop
venv has none.

**What may leave this process (hard limit):** the onboard-computer HEARTBEAT; COMMAND_LONG with MAV_CMD_SET_MESSAGE_INTERVAL (511),
MAV_CMD_REQUEST_MESSAGE (512) or MAV_CMD_DO_GRIPPER (211, D4); SET_POSITION_TARGET_LOCAL_NED (D4, velocity + yaw rate only); and
OBSTACLE_DISTANCE (D6, sensor data for the FC's proximity driver, not a command). There is deliberately no other send method here: nothing that arms, changes the mode, overrides the RC, writes a parameter, tests a motor
or reboots the FC.

Every send is counted in `Link.counters` (a `collections.Counter` the service owns, so the numbers survive a reconnect).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

from swarm.fc.settings import Settings

AUTOPILOT_COMPONENT = 1                 # MAV_COMP_ID_AUTOPILOT1: the heartbeat and every answer must come from it
MAV_CMD_SET_MESSAGE_INTERVAL = 511
MAV_CMD_REQUEST_MESSAGE = 512
MAV_CMD_DO_GRIPPER = 211
ALLOWED_COMMANDS = frozenset({MAV_CMD_SET_MESSAGE_INTERVAL, MAV_CMD_REQUEST_MESSAGE, MAV_CMD_DO_GRIPPER})
GRIPPER_ACTIONS = {"open": 0.0, "close": 1.0}      # DO_GRIPPER param2: 0 = release, 1 = grab; param1 = gripper instance 1
MAV_FRAME_BODY_OFFSET_NED = 9
MAV_FRAME_BODY_FRD = 12                  # track D: N5 - OBSTACLE_DISTANCE: bin angles are measured from the drone's nose
MAV_DISTANCE_SENSOR_LASER = 0
OBSTACLE_INCREMENT_DEG = 5               # 72 bins of 5 degrees
# SET_POSITION_TARGET_LOCAL_NED type_mask bits (MAVLink POSITION_TARGET_TYPEMASK): 1 X, 2 Y, 4 Z, 8 VX,
# 16 VY, 32 VZ, 64 AX, 128 AY, 256 AZ, 512 FORCE_SET, 1024 YAW, 2048 YAW_RATE. A set bit means "ignore". Ignored here: position
# (1+2+4), acceleration (64+128+256) and yaw (1024) = 0x05C7. Velocity stays used and so does yaw rate.
# ArduCopter-4.7.3 ArduCopter/GCS_MAVLink_Copter.cpp, handle_message_set_position_target_local_ned (998): GUIDED only (1005), frame
# BODY_OFFSET_NED accepted (1010-1013), type_mask groups tested with `&` (1019-1023: ONE ignore bit ignores its whole group), horizontal
# velocity rotated by the heading (1066-1068), `pos_ignore && !vel_ignore` -> set_vel_accel_NED_m with the yaw rate (1097-1098).
SETPOINT_TYPE_MASK = 0x05C7
COUNT_KEYS = ("HEARTBEAT", "COMMAND_LONG/511", "COMMAND_LONG/512", "COMMAND_LONG/211", "SET_POSITION_TARGET_LOCAL_NED",
              "OBSTACLE_DISTANCE")                       # track D: N5
INTERVAL_DISABLE_US = -1                # SET_MESSAGE_INTERVAL: -1 disables the message (never used by swarm-fc)

# The message types the service reads; recv_match drops the rest.
RECV_TYPES = (
    "HEARTBEAT", "ATTITUDE", "LOCAL_POSITION_NED", "SYS_STATUS", "DISTANCE_SENSOR", "OPTICAL_FLOW", "GPS_RAW_INT",
    "EKF_STATUS_REPORT", "STATUSTEXT", "COMMAND_ACK", "AUTOPILOT_VERSION",
)


class Link:
    """A pymavlink connection (or the test fake) with the few things swarm-fc does on it."""

    def __init__(self, conn: Any, sysid: int, *, send_heartbeat: Any, is_autopilot_heartbeat: Any,
                 counters: Counter[str] | None = None) -> None:
        self.conn = conn
        self.counters: Counter[str] = counters if counters is not None else Counter()
        self.sysid = sysid                          # the FC's system id: the target of the two commands below
        self._send_heartbeat = send_heartbeat
        self.is_autopilot_heartbeat = is_autopilot_heartbeat

    def recv(self, timeout_s: float) -> Any | None:
        """The next message of RECV_TYPES, waiting up to `timeout_s` (0 = do not wait), else None."""
        return self.conn.recv_match(type=list(RECV_TYPES), blocking=timeout_s > 0, timeout=timeout_s if timeout_s > 0 else None)

    def send_heartbeat(self) -> None:
        self._send_heartbeat()
        self.counters["HEARTBEAT"] += 1

    def set_message_interval(self, message_id: int, interval_us: int) -> None:
        """Ask the FC to send `message_id` every `interval_us` microseconds (COMMAND_LONG 511)."""
        self._command(MAV_CMD_SET_MESSAGE_INTERVAL, float(message_id), float(interval_us))

    def request_message(self, message_id: int) -> None:
        """Ask the FC to send `message_id` once (COMMAND_LONG 512)."""
        self._command(MAV_CMD_REQUEST_MESSAGE, float(message_id), 0.0)

    def send_gripper(self, action: str) -> None:
        """MAV_CMD_DO_GRIPPER (211) for gripper 1: `open` releases, `close` grabs."""
        if action not in GRIPPER_ACTIONS:
            raise ValueError(f"gripper action {action!r} is not open or close")
        self._command(MAV_CMD_DO_GRIPPER, 1.0, GRIPPER_ACTIONS[action])

    def send_setpoint(self, forward: float, right: float, up: float, yaw_rate_dps: float) -> None:
        """SET_POSITION_TARGET_LOCAL_NED: a body-frame velocity (forward/right/up in m/s) and a yaw rate (deg/s), nothing else."""
        self.conn.mav.set_position_target_local_ned_send(
            0, self.sysid, AUTOPILOT_COMPONENT, MAV_FRAME_BODY_OFFSET_NED, SETPOINT_TYPE_MASK,
            0.0, 0.0, 0.0, float(forward), float(right), -float(up), 0.0, 0.0, 0.0, 0.0, math.radians(yaw_rate_dps))
        self.counters["SET_POSITION_TARGET_LOCAL_NED"] += 1

    def send_obstacle_distance(self, distances: Sequence[int], min_cm: int, max_cm: int, time_usec: int) -> None:
        """OBSTACLE_DISTANCE (N5): 72 bins of 5 degrees, body frame (FRD), bin i at i*5 degrees clockwise from forward. Keywords only: the
        names are pymavlink's (`obstacle_distance_send`), so the order of the generated signature cannot matter."""
        self.conn.mav.obstacle_distance_send(
            time_usec=time_usec, sensor_type=MAV_DISTANCE_SENSOR_LASER, distances=list(distances), increment=OBSTACLE_INCREMENT_DEG,
            min_distance=min_cm, max_distance=max_cm, increment_f=float(OBSTACLE_INCREMENT_DEG), angle_offset=0.0, frame=MAV_FRAME_BODY_FRD)
        self.counters["OBSTACLE_DISTANCE"] += 1

    def _command(self, command: int, param1: float, param2: float) -> None:
        if command not in ALLOWED_COMMANDS:  # a programming error, never reachable from the outside
            raise ValueError(f"command {command} is not allowed in swarm-fc")
        self.conn.mav.command_long_send(self.sysid, AUTOPILOT_COMPONENT, command, 0, param1, param2, 0, 0, 0, 0, 0)
        self.counters[f"COMMAND_LONG/{command}"] += 1

    def close(self) -> None:
        close = getattr(self.conn, "close", None)
        if close is not None:
            close()


def open_link(st: Settings) -> Link:
    from swarm import mavlink_link

    conn = mavlink_link.connect("udpout", st.host, st.port, component=mavlink_link.COMPONENT_SWARM_FC, source_system=st.sysid)
    return Link(conn, st.sysid, send_heartbeat=lambda: mavlink_link.send_heartbeat(conn),
                is_autopilot_heartbeat=mavlink_link.is_autopilot_heartbeat)
