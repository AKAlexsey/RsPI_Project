"""Shared skeleton of the service modules (comm, tof, fc, logic).

Iteration 1 ships stubs: each module logs one heartbeat line every HEARTBEAT_INTERVAL_S (low rate on purpose,
journald volume matters on the Zero 2W) and, when /run/swarm is writable, publishes the same heartbeat on its
own bus so the PUB/SUB path can be exercised under supervision (M6).
"""

from __future__ import annotations

import logging
import signal
import threading
import time

from swarm import bus, config

HEARTBEAT_INTERVAL_S = 10.0


def setup_logging(name: str) -> logging.Logger:
    # journald adds the timestamp; keep the line short.
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    return logging.getLogger(name)


def run_stub(name: str, interval_s: float = HEARTBEAT_INTERVAL_S) -> int:
    """Run the heartbeat loop of the stub module `name` until SIGTERM/SIGINT."""
    log = setup_logging(f"swarm.{name}")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    drone_id = config.get("DRONE_ID", "unknown")
    publisher = None
    try:
        publisher = bus.Publisher(name)
    except Exception as exc:  # no /run/swarm (manual run) or no permission: the heartbeat log is enough
        log.info("bus %s not available (%s); logging only", name, exc)

    log.info("started (stub) drone=%s interval=%ss", drone_id, interval_s)
    started = time.monotonic()
    count = 0
    while not stop.is_set():
        count += 1
        uptime = int(time.monotonic() - started)
        log.info("heartbeat #%d drone=%s uptime=%ds", count, drone_id, uptime)
        if publisher is not None:
            publisher.publish(f"{name}.heartbeat", {"drone_id": drone_id, "seq": count, "uptime_s": uptime})
        stop.wait(interval_s)

    log.info("stopping")
    if publisher is not None:
        publisher.close()
    return 0
