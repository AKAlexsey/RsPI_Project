"""MAVLink connection helpers for the FC scripts (the FC is reached through mavlink-router UDP endpoints, spec 4.6).

mavlink-router exposes a UDP *server* endpoint per client port on 127.0.0.1; a client must send a packet first so
the router learns where to answer. `udpout` does that (pymavlink sends from an ephemeral port), and the helper
below also emits a GCS heartbeat once per second while waiting, which both registers the client and keeps the
link alive. `udpin` is for a router configured with a client endpoint that pushes to us.
"""

from __future__ import annotations

import os
import time
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 14553  # 'tools' endpoint for ad-hoc scripts (spec 3.3)
MAV_MODE_FLAG_SAFETY_ARMED = 128
SOURCE_SYSTEM = 255
SOURCE_COMPONENT = 190  # MAV_COMP_ID_MISSIONPLANNER-ish ground tool; not the 191 used by onboard computers


def connection_string(mode: str, host: str, port: int) -> str:
    if mode not in ("udpin", "udpout"):
        raise ValueError(f"mode must be udpin or udpout, got {mode!r}")
    return f"{mode}:{host}:{port}"


def connect(mode: str = "udpout", host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Any:
    os.environ.setdefault("MAVLINK20", "1")  # MAVLink2, must be set before pymavlink is imported
    from pymavlink import mavutil

    return mavutil.mavlink_connection(
        connection_string(mode, host, port), source_system=SOURCE_SYSTEM, source_component=SOURCE_COMPONENT
    )


def send_gcs_heartbeat(conn: Any) -> None:
    from pymavlink import mavutil

    conn.mav.heartbeat_send(
        mavutil.mavlink.MAV_TYPE_GCS, mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, mavutil.mavlink.MAV_STATE_ACTIVE
    )


def wait_heartbeat(conn: Any, timeout_s: float) -> Any | None:
    """First HEARTBEAT from an autopilot (not from another GCS / router) within `timeout_s`, else None."""
    from pymavlink import mavutil

    deadline = time.monotonic() + timeout_s
    next_beat = 0.0
    while time.monotonic() < deadline:
        if time.monotonic() >= next_beat:
            send_gcs_heartbeat(conn)
            next_beat = time.monotonic() + 1.0
        msg = conn.recv_match(type="HEARTBEAT", blocking=True, timeout=0.5)
        if msg is not None and msg.type != mavutil.mavlink.MAV_TYPE_GCS and msg.autopilot != mavutil.mavlink.MAV_AUTOPILOT_INVALID:
            return msg
    return None


def describe_heartbeat(msg: Any) -> str:
    armed = bool(msg.base_mode & MAV_MODE_FLAG_SAFETY_ARMED)
    return (
        f"sysid={msg.get_srcSystem()} compid={msg.get_srcComponent()} type={msg.type} autopilot={msg.autopilot} "
        f"base_mode={msg.base_mode} custom_mode={msg.custom_mode} system_status={msg.system_status} "
        f"mavlink={msg.mavlink_version} {'ARMED' if armed else 'disarmed'}"
    )
