"""MAVLink connection helpers for the Pi programs (the FC is reached through mavlink-router UDP endpoints, spec 4.6).

mavlink-router exposes a UDP *server* endpoint per client port on 127.0.0.1; a client must send a packet first so
the router learns where to answer. `udpout` does that (pymavlink sends from an ephemeral port), and the helper
below also emits a heartbeat once per second while waiting, which both registers the client and keeps the
link alive. `udpin` is for a router configured with a client endpoint that pushes to us.

Identity (spec 1.3.9): every Pi client is an *onboard computer*, never a ground station. It sends
MAV_TYPE_ONBOARD_CONTROLLER / MAV_AUTOPILOT_INVALID from the vehicle's own sysid (`FC_SYSID`, the FC's SYSID_THISMAV,
default 1) with a component id of its own (191-194). A MAV_TYPE_GCS heartbeat from sysid 255 would satisfy ArduPilot's
GCS failsafe and hide a real ground-station loss, so neither is ever sent.
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 14553  # 'tools' endpoint for ad-hoc scripts (spec 3.3)
MAV_MODE_FLAG_SAFETY_ARMED = 128

# Spec 1.3.9: component ids of the Pi clients, so mavlink-router and the FC can tell them apart.
COMPONENT_SWARM_FC = 191
COMPONENT_WIFI_GUARD = 192
COMPONENT_TOOLS = 193  # fc_heartbeat.py, gripper_test.py, the mavlink_router verify probe
COMPONENT_PARAMS = 194  # reserved for parameter management (iteration 2)
DEFAULT_COMPONENT = COMPONENT_TOOLS

# The values of pymavlink's MAV_TYPE / MAV_AUTOPILOT enums; pymavlink is only imported lazily (it reads MAVLINK20 at import).
MAV_TYPE_GCS = 6
MAV_TYPE_ONBOARD_CONTROLLER = 18
MAV_AUTOPILOT_INVALID = 8

SYSID_ENV = "FC_SYSID"
DEFAULT_SYSID = 1
GCS_SYSID = 255  # reserved for ground stations: never ours


def vehicle_sysid(environ: Mapping[str, str] | None = None) -> int:
    """The vehicle's sysid from `FC_SYSID` (drone.env / the unit's environment), default 1. Raises ValueError if unusable."""
    raw = (os.environ if environ is None else environ).get(SYSID_ENV, "").strip()
    if not raw:
        return DEFAULT_SYSID
    try:
        sysid = int(raw)
    except ValueError:
        raise ValueError(f"{SYSID_ENV}={raw!r} is not an integer") from None
    if not 1 <= sysid < GCS_SYSID:
        raise ValueError(f"{SYSID_ENV}={sysid} is outside 1..254 (0 is broadcast, {GCS_SYSID} is reserved for ground stations)")
    return sysid


def connection_string(mode: str, host: str, port: int) -> str:
    if mode not in ("udpin", "udpout"):
        raise ValueError(f"mode must be udpin or udpout, got {mode!r}")
    return f"{mode}:{host}:{port}"


def connect(mode: str = "udpout", host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
            component: int = DEFAULT_COMPONENT, source_system: int | None = None) -> Any:
    """Connect with an explicit resolved source id, or FC_SYSID for existing callers."""
    os.environ.setdefault("MAVLINK20", "1")  # MAVLink2, must be set before pymavlink is imported
    from pymavlink import mavutil

    sysid = vehicle_sysid() if source_system is None else vehicle_sysid({SYSID_ENV: str(source_system)})
    return mavutil.mavlink_connection(
        connection_string(mode, host, port), source_system=sysid, source_component=component
    )


def send_heartbeat(conn: Any) -> None:
    """The onboard-computer heartbeat (the source ids were set by `connect`)."""
    from pymavlink import mavutil

    conn.mav.heartbeat_send(
        mavutil.mavlink.MAV_TYPE_ONBOARD_CONTROLLER, mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0,
        mavutil.mavlink.MAV_STATE_ACTIVE,
    )


def is_autopilot_heartbeat(msg: Any) -> bool:
    """A real autopilot: not a GCS, not an onboard computer (the router forwards our own and the other Pi clients' beats)."""
    return (
        msg.autopilot != MAV_AUTOPILOT_INVALID
        and msg.type != MAV_TYPE_GCS
        and msg.type != MAV_TYPE_ONBOARD_CONTROLLER
    )


def wait_heartbeat(conn: Any, timeout_s: float) -> Any | None:
    """First HEARTBEAT from an autopilot (not from a GCS or another Pi client) within `timeout_s`, else None."""
    deadline = time.monotonic() + timeout_s
    next_beat = 0.0
    while time.monotonic() < deadline:
        if time.monotonic() >= next_beat:
            send_heartbeat(conn)
            next_beat = time.monotonic() + 1.0
        msg = conn.recv_match(type="HEARTBEAT", blocking=True, timeout=0.5)
        if msg is not None and is_autopilot_heartbeat(msg):
            return msg
    return None


def describe_heartbeat(msg: Any) -> str:
    armed = bool(msg.base_mode & MAV_MODE_FLAG_SAFETY_ARMED)
    return (
        f"sysid={msg.get_srcSystem()} compid={msg.get_srcComponent()} type={msg.type} autopilot={msg.autopilot} "
        f"base_mode={msg.base_mode} custom_mode={msg.custom_mode} system_status={msg.system_status} "
        f"mavlink={msg.mavlink_version} {'ARMED' if armed else 'disarmed'}"
    )
