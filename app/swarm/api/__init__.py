"""swarm.api: how a program talks to its own drone (contract docs/contracts/swarm_bus.md §10).

    from swarm.api import Drone, NotGuided, LeaseHeld, CommandTimeout

    with Drone(client="my_program") as drone:
        drone.wait_ready(["fc.status", "tof.obstacles"], timeout_s=5)
        print(drone.fc.status.mode, drone.tof.obstacles.sectors[0].min_m)
        with drone.fc.control() as ctl:
            ctl.set_velocity(forward=0.2, right=0, up=0)

Namespaces: `drone.fc` (`swarm.api.fc`), `drone.tof` (`swarm.api.tof`), `drone.esp32` (`swarm.api.esp32`).
Typed values and the staleness table: `swarm.api.types`. Thread model and start-up: `swarm.api.core`.
**No hardware access:** this package uses only `swarm.bus` and `swarm.tof.geometry` (a test checks that importing it loads
no serial, i2c, MAVLink, ToF-driver or gpiod module).

Errors are the typed `swarm.bus` exceptions, re-exported here by name (one per contract §6 error code, plus `CommandTimeout`).
"""

from swarm.api.core import Drone
from swarm.api.esp32 import Esp32Namespace
from swarm.api.fc import Applied, Control, FcNamespace
from swarm.api.tof import TofNamespace
from swarm.api.types import ParseError, Value
from swarm.bus import (
    BadArg,
    BadRequest,
    CommandError,
    CommandTimeout,
    DeviceUnavailable,
    FcUnavailable,
    Internal,
    LeaseHeld,
    LeaseRequired,
    NotAllowed,
    NotArmed,
    NotGuided,
    Rejected,
    UnknownCmd,
)

__all__ = [
    "Applied", "BadArg", "BadRequest", "CommandError", "CommandTimeout", "Control", "DeviceUnavailable", "Drone", "Esp32Namespace",
    "FcNamespace",
    "FcUnavailable", "Internal", "LeaseHeld", "LeaseRequired", "NotAllowed", "NotArmed", "NotGuided", "ParseError", "Rejected",
    "TofNamespace", "UnknownCmd", "Value",
]  # fmt: skip
