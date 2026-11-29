"""swarm.fc - Flight controller client (MAVLink via mavlink-router UDP).

Stub for iteration 1: logs a heartbeat. Run with `python -m swarm.fc`.
"""

from __future__ import annotations

from swarm.runtime import run_stub

NAME = "fc"


def main() -> int:
    return run_stub(NAME)


if __name__ == "__main__":
    raise SystemExit(main())
