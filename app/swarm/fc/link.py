"""The one place of swarm-fc that talks MAVLink; the tests replace `open_link` with a fake connection.

Written against swarm.mavlink_link (spec 1.3.9): the onboard-computer identity, component 191 (`COMPONENT_SWARM_FC`), the vehicle's
sysid as the source system, and the helpers `send_heartbeat` / `is_autopilot_heartbeat`. pymavlink is imported lazily: the laptop
venv has none.

**What may leave this process (D3, hard limit):** the onboard-computer HEARTBEAT, and COMMAND_LONG with
MAV_CMD_SET_MESSAGE_INTERVAL (511) or MAV_CMD_REQUEST_MESSAGE (512). There is deliberately no other send method here: nothing
that arms, changes the mode, overrides the RC, writes a parameter, tests a motor, reboots the FC or sends a setpoint.
"""

from __future__ import annotations

from typing import Any

from swarm.fc.settings import Settings

AUTOPILOT_COMPONENT = 1                 # MAV_COMP_ID_AUTOPILOT1: the heartbeat and every answer must come from it
MAV_CMD_SET_MESSAGE_INTERVAL = 511
MAV_CMD_REQUEST_MESSAGE = 512
ALLOWED_COMMANDS = frozenset({MAV_CMD_SET_MESSAGE_INTERVAL, MAV_CMD_REQUEST_MESSAGE})
INTERVAL_DISABLE_US = -1                # SET_MESSAGE_INTERVAL: -1 disables the message (never used by swarm-fc)

# The message types the service reads; recv_match drops the rest.
RECV_TYPES = (
    "HEARTBEAT", "ATTITUDE", "LOCAL_POSITION_NED", "SYS_STATUS", "DISTANCE_SENSOR", "OPTICAL_FLOW", "GPS_RAW_INT",
    "EKF_STATUS_REPORT", "STATUSTEXT", "COMMAND_ACK", "AUTOPILOT_VERSION",
)


class Link:
    """A pymavlink connection (or the test fake) with the three things swarm-fc does on it."""

    def __init__(self, conn: Any, sysid: int, *, send_heartbeat: Any, is_autopilot_heartbeat: Any) -> None:
        self.conn = conn
        self.sysid = sysid                          # the FC's system id: the target of the two commands below
        self._send_heartbeat = send_heartbeat
        self.is_autopilot_heartbeat = is_autopilot_heartbeat

    def recv(self, timeout_s: float) -> Any | None:
        """The next message of RECV_TYPES, waiting up to `timeout_s` (0 = do not wait), else None."""
        return self.conn.recv_match(type=list(RECV_TYPES), blocking=timeout_s > 0, timeout=timeout_s if timeout_s > 0 else None)

    def send_heartbeat(self) -> None:
        self._send_heartbeat()

    def set_message_interval(self, message_id: int, interval_us: int) -> None:
        """Ask the FC to send `message_id` every `interval_us` microseconds (COMMAND_LONG 511)."""
        self._command(MAV_CMD_SET_MESSAGE_INTERVAL, float(message_id), float(interval_us))

    def request_message(self, message_id: int) -> None:
        """Ask the FC to send `message_id` once (COMMAND_LONG 512)."""
        self._command(MAV_CMD_REQUEST_MESSAGE, float(message_id), 0.0)

    def _command(self, command: int, param1: float, param2: float) -> None:
        if command not in ALLOWED_COMMANDS:  # a programming error, never reachable from the outside
            raise ValueError(f"command {command} is not allowed in swarm-fc")
        self.conn.mav.command_long_send(self.sysid, AUTOPILOT_COMPONENT, command, 0, param1, param2, 0, 0, 0, 0, 0)

    def close(self) -> None:
        close = getattr(self.conn, "close", None)
        if close is not None:
            close()


def open_link(st: Settings) -> Link:
    from swarm import mavlink_link

    conn = mavlink_link.connect("udpout", st.host, st.port, component=mavlink_link.COMPONENT_SWARM_FC, source_system=st.sysid)
    return Link(conn, st.sysid, send_heartbeat=lambda: mavlink_link.send_heartbeat(conn),
                is_autopilot_heartbeat=mavlink_link.is_autopilot_heartbeat)
