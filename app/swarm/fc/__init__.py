"""swarm.fc - the flight controller service `swarm-fc` (bus namespace `fc`, contract docs/contracts/swarm_bus.md §4).

D3 (N3 part 1): it reads MAVLink from the FC through mavlink-router (UDP 14551) and publishes the `fc.*` telemetry topics,
answers the built-in bus commands and reports its health on `fc.service`. The movement commands and the safety layer come
with D4.

Layout (the same pattern as `swarm.fcparams`):
  settings.py   environment -> `Settings` (fc.env, drone.env)
  link.py       the only module that uses pymavlink (lazy import)
  telemetry.py  pure functions: MAVLink message -> topic payload
  service.py    the main loop

Run with `python -m swarm.fc`. This module stays import-light (no zmq, no pymavlink): `main` imports the service on demand.
"""

from __future__ import annotations

NAME = "fc"


def main() -> int:
    from swarm.fc.service import main as service_main

    return service_main()
