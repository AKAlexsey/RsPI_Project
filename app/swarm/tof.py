"""swarm.tof - ToF sensor array client (owns the I2C bus).

Stub for iteration 1: logs a heartbeat. Run with `python -m swarm.tof`.
"""

from __future__ import annotations

from swarm.runtime import run_stub

NAME = "tof"


def main() -> int:
    return run_stub(NAME)


if __name__ == "__main__":
    raise SystemExit(main())
