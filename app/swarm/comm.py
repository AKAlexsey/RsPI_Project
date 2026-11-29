"""swarm.comm - ESP32 mesh gateway client (owns the ESP32 UART).

Stub for iteration 1: logs a heartbeat. Run with `python -m swarm.comm`.
"""

from __future__ import annotations

from swarm.runtime import run_stub

NAME = "comm"


def main() -> int:
    return run_stub(NAME)


if __name__ == "__main__":
    raise SystemExit(main())
