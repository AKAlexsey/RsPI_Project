"""The one place that opens the MAVLink connection; the tests replace `open_link` with a fake FC.

Written against swarm.mavlink_link of task B4 (spec 1.3.9): `connect(mode, host, port, component=...)`, `COMPONENT_PARAMS` (194),
`send_heartbeat` (onboard computer, vehicle sysid) and `is_autopilot_heartbeat`. The import is lazy: pymavlink is only needed
(and only on the drone) when a command really talks to the FC.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from swarm.fcparams.settings import Settings


@dataclass
class Link:
    conn: Any                                          # a pymavlink connection (or the test fake)
    send_heartbeat: Callable[[], None]                 # registers this client at the router and keeps the link alive
    is_autopilot_heartbeat: Callable[[Any], bool]      # a real autopilot, not a GCS and not an onboard computer

    def close(self) -> None:
        close = getattr(self.conn, "close", None)
        if close is not None:
            close()


def open_link(st: Settings) -> Link:
    from swarm import mavlink_link

    conn = mavlink_link.connect("udpout", st.host, st.port, component=mavlink_link.COMPONENT_PARAMS, source_system=st.sysid)
    return Link(conn, lambda: mavlink_link.send_heartbeat(conn), mavlink_link.is_autopilot_heartbeat)
