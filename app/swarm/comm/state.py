"""The drone state v1 that swarm-comm broadcasts to the other drones (docs/contracts/swarm_bus.md §8.1). Pure: no I/O.

    {"sv":1,"id":"DRONE_1","fc":true,"armed":false,"mode":"STABILIZE","guided":false,"alt_m":0.52,"bat_pct":77}

Inputs are the latest `fc.status`, `fc.lidar_altitude` and `fc.battery` payloads of this drone, each with the `ts_ms` that
`swarm-fc` stamped on it (monotonic ms, the same clock as `now_ms`). A message older than its staleness limit (contract §2: 3 x
the period, at least 1 s) is not used. Rules:

* `fc` is true only when `fc.status` is fresh and says `connected`. Otherwise (`swarm-fc` down, no heartbeat, stale data) it is
  false and **every other fc field is null**: a peer never sees an old state as current.
* `alt_m` is the downward lidar height, only while `fc.lidar_altitude` is fresh and `valid`, rounded to 0.01 m.
* `bat_pct` is `fc.battery.remaining_pct` while that message is fresh (null when the FC doesn't report it).
* The compact JSON is at most 180 bytes (UART `set_state`). `encode` shortens a state that is too long; it never sends a part.
"""

from __future__ import annotations

import json
import math
from typing import Any

STATE_VERSION = 1
MAX_STATE_BYTES = 180

# Staleness limits in ms (contract §2: 3 x the period, at least 1 s): fc.status 2 Hz, fc.lidar_altitude 10 Hz, fc.battery 1 Hz.
STALE_AFTER_MS = {"fc.status": 1500, "fc.lidar_altitude": 1000, "fc.battery": 3000}
TOPICS = tuple(STALE_AFTER_MS)


def _fresh(payload: Any, topic: str, now_ms: int) -> dict[str, Any] | None:
    """The payload if it is a fresh message of `topic`, else None. A `ts_ms` in the future counts as age 0."""
    if not isinstance(payload, dict):
        return None
    ts = payload.get("ts_ms")
    if isinstance(ts, bool) or not isinstance(ts, int):
        return None
    return payload if max(0, now_ms - ts) <= STALE_AFTER_MS[topic] else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def build(drone_id: str, latest: dict[str, Any], now_ms: int) -> dict[str, Any]:
    """The state v1 of `drone_id`. `latest` maps a topic name to its latest payload (missing = never received)."""
    state: dict[str, Any] = {"sv": STATE_VERSION, "id": drone_id, "fc": False, "armed": None, "mode": None, "guided": None, "alt_m": None, "bat_pct": None}
    status = _fresh(latest.get("fc.status"), "fc.status", now_ms)
    if status is None or status.get("connected") is not True:
        return state
    state["fc"] = True
    armed, guided, mode = status.get("armed"), status.get("guided"), status.get("mode")
    state["armed"] = armed if isinstance(armed, bool) else None
    state["guided"] = guided if isinstance(guided, bool) else None
    state["mode"] = mode if isinstance(mode, str) else None

    lidar = _fresh(latest.get("fc.lidar_altitude"), "fc.lidar_altitude", now_ms)
    if lidar is not None and lidar.get("valid") is True:
        altitude = _number(lidar.get("altitude_m"))
        if altitude is not None:
            state["alt_m"] = round(altitude, 2)

    battery = _fresh(latest.get("fc.battery"), "fc.battery", now_ms)
    if battery is not None:
        pct = _number(battery.get("remaining_pct"))
        if pct is not None:
            state["bat_pct"] = int(round(pct))
    return state


def encoded_size(data: dict[str, Any]) -> int:
    """Bytes of the compact UTF-8 JSON of `data` (the rule of UART §8.1 and of `swarm.api`)."""
    return len(json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8"))


def fit(state: dict[str, Any]) -> dict[str, Any] | None:
    """`state` if it fits 180 bytes; else the state without its free text (`mode` null); else None (send nothing)."""
    if encoded_size(state) <= MAX_STATE_BYTES:
        return state
    shorter = {**state, "mode": None}
    return shorter if encoded_size(shorter) <= MAX_STATE_BYTES else None
