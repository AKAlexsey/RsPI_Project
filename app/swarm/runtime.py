"""Shared skeleton of the service modules (comm, tof, fc, logic).

Stage-1 stubs: each module logs one heartbeat line every HEARTBEAT_INTERVAL_S (low rate on purpose, journald volume
matters on the Zero 2W). When /run/swarm is writable the stub also takes part in the bus (contract
docs/contracts/swarm_bus.md): it publishes `<name>.service` (the common health topic, §7) at 1 Hz and answers the common
commands (`ping`, `version`, `snapshot`, §6) on `<name>.cmd.sock`, all in one loop and one thread.
"""

from __future__ import annotations

import logging
import signal
import threading
import time

from swarm import bus, config

HEARTBEAT_INTERVAL_S = 10.0  # the log line
SERVICE_INTERVAL_S = 1.0  # `<name>.service` on the bus (contract §7)
POLL_MS = 100  # command channel poll: also the stop latency of the loop
STUB_VERSION = "stub"


def setup_logging(name: str) -> logging.Logger:
    # journald adds the timestamp; keep the line short.
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    return logging.getLogger(name)


def service_payload(uptime_s: float, seq: int, state: str = "ok", detail: str = "stub") -> dict:
    """The `<ns>.service` payload (contract §7)."""
    return {"v": bus.CONTRACT_VERSION, "ts_ms": bus.now_ms(), "state": state, "detail": detail, "uptime_s": round(uptime_s, 1), "seq": seq}


def run_stub(
    name: str,
    interval_s: float = HEARTBEAT_INTERVAL_S,
    *,
    stop: threading.Event | None = None,
    service_interval_s: float = SERVICE_INTERVAL_S,
    poll_ms: int = POLL_MS,
) -> int:
    """Run the stub module `name` until SIGTERM/SIGINT (or until `stop` is set, which is how the tests end it)."""
    log = setup_logging(f"swarm.{name}")
    if stop is None:
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())

    drone_id = config.get("DRONE_ID", "unknown")
    publisher = None
    server = None
    try:
        publisher = bus.Publisher(name)
    except Exception as exc:  # no /run/swarm (manual run) or no permission: the heartbeat log is enough
        log.info("bus %s not available (%s); logging only", name, exc)
    if publisher is not None:
        try:
            server = bus.CommandServer(name, {}, service=name, version=STUB_VERSION, snapshot=publisher.snapshot, log=log)
        except Exception as exc:
            log.info("command channel %s not available (%s); publishing only", name, exc)

    log.info("started (stub) drone=%s interval=%ss", drone_id, interval_s)
    started = time.monotonic()
    next_log = started
    next_service = started
    count = 0
    seq = 0
    while not stop.is_set():
        now = time.monotonic()
        if now >= next_log:
            count += 1
            log.info("heartbeat #%d drone=%s uptime=%ds", count, drone_id, int(now - started))
            next_log = now + interval_s
        if now >= next_service:
            if publisher is not None:
                seq += 1
                publisher.publish(f"{name}.service", service_payload(now - started, seq))
            next_service = now + service_interval_s
        wait_ms = max(0, min(poll_ms, int((min(next_log, next_service) - time.monotonic()) * 1000)))
        if server is not None:
            server.poll(wait_ms)
        else:
            stop.wait(wait_ms / 1000)

    log.info("stopping")
    if server is not None:
        server.close()
    if publisher is not None:
        publisher.close()
    return 0
