"""Autopilot heartbeats from mavlink-router's `guard` endpoint (UDP 127.0.0.1:14552).

The router's UDP endpoint is a server: the client must send first, so the source sends a GCS heartbeat every second
(`swarm.mavlink_link.send_gcs_heartbeat`) which also keeps the link registered after a router restart. A missing router or
FC is normal: every error here closes the connection and retries later; nothing raises out of `poll()` / `beat()`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from swarm import mavlink_link

MAV_TYPE_GCS = 6  # mavutil.mavlink.MAV_TYPE_GCS
MAV_AUTOPILOT_INVALID = 8  # mavutil.mavlink.MAV_AUTOPILOT_INVALID
MAX_MESSAGES_PER_POLL = 500  # bound one drain; the router forwards the whole FC stream to this endpoint


def is_autopilot_heartbeat(msg: Any) -> bool:
    """A real autopilot, not another GCS and not a component without an autopilot (spec 8.3 / mavlink_link.wait_heartbeat)."""
    return msg.type != MAV_TYPE_GCS and msg.autopilot != MAV_AUTOPILOT_INVALID


def is_armed(msg: Any) -> bool:
    return bool(msg.base_mode & mavlink_link.MAV_MODE_FLAG_SAFETY_ARMED)


class MavlinkSource:
    def __init__(self, host: str, port: int, connect: Callable[[], Any] | None = None,
                 send_heartbeat: Callable[[Any], None] = mavlink_link.send_gcs_heartbeat) -> None:
        self._connect = connect or (lambda: mavlink_link.connect("udpout", host, port))
        self._send_heartbeat = send_heartbeat
        self._conn: Any = None
        self.last_error = ""

    def _ensure(self) -> Any:
        if self._conn is None:
            self._conn = self._connect()
        return self._conn

    def _fail(self, exc: Exception) -> None:
        self.last_error = f"{type(exc).__name__}: {exc}"
        self.close()

    def beat(self) -> None:
        """Send the GCS heartbeat (registers this client with the router)."""
        try:
            self._send_heartbeat(self._ensure())
        except Exception as exc:  # noqa: BLE001 - never crash on a missing router
            self._fail(exc)

    def poll(self) -> bool | None:
        """Armed flag of the newest autopilot heartbeat since the last call, or None if there was none."""
        armed: bool | None = None
        try:
            conn = self._ensure()
            for _ in range(MAX_MESSAGES_PER_POLL):
                msg = conn.recv_match(type="HEARTBEAT", blocking=False)
                if msg is None:
                    break
                if is_autopilot_heartbeat(msg):
                    armed = is_armed(msg)
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)
        return armed

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001, S110
                pass
