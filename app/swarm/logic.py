"""swarm.logic - Swarm behaviour (consumes the other modules over swarm.bus).

Stub for iteration 1: logs a heartbeat. Run with `python -m swarm.logic`.
"""

from __future__ import annotations

from swarm.runtime import run_stub

NAME = "logic"


def main() -> int:
    return run_stub(NAME)


if __name__ == "__main__":
    raise SystemExit(main())
