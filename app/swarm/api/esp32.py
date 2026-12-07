"""`drone.esp32`: the mesh between drones over the ESP32 (contract §8, §8.1, §10).

Reads (typed values, `None` / `[]` until the first message or while `swarm-comm` is down; no exception)::

    drone.esp32.link        Link | None         connected, proto, fw, id, mac, caps, uptime_s       (stale after 15 s)
    drone.esp32.peers       list[Peer]          id, mac, rssi_dbm, last_seen_s, state, state_v1      (stale after 3 s)
    drone.esp32.peer("DRONE_2")  Peer | None    one peer by id (also one known only from its state)
    drone.esp32.status      Esp32Status | None  the firmware counters                               (stale after 15 s)
    drone.esp32.ranges      dict[str, Range]    UWB distance to each peer (see below)
    drone.esp32.uwb         UwbStatus | None    the UWB module's state; None without a module or on old firmware

Every peer carries `state_v1`: the latest **drone state v1** of that drone (contract §8.1: `armed`, `mode`, `guided`, `alt_m`,
`bat_pct` ..., each can be None) merged in from `esp32.peer_state`. That state is **stale after 1 s** (5 periods at 5 Hz);
check `peer.state_v1.stale` before you rely on it.

Messages (callbacks run on the subscriber thread: keep them short; an exception in one is logged, never stops the thread)::

    drone.esp32.on_message(cb)      cb(Message)    a message from another drone (`esp32.rx`)
    drone.esp32.on_peer_state(cb)   cb(PeerState)  another drone's state v1 (`esp32.peer_state`)
    drone.esp32.on_range(cb)        cb(Range)      once per entry of every `esp32.ranges` message (a raising cb is contained)

    seq = drone.esp32.send("DRONE_2", {"hello": 1})   # "*" = everybody; returns the seq once the message is queued
    drone.esp32.broadcast({"hello": 1})                # = send("*", ...)
    result = drone.esp32.wait_tx(seq, timeout_s=1.0)   # TxResult(ok, reason) from `esp32.tx`; CommandTimeout if none comes

`send` checks on the client first and sends nothing when the check fails: `to` must be a non-empty string, `data` a JSON
object whose compact UTF-8 JSON is at most 180 bytes (contract §8). It raises `BadArg` otherwise. Queued does not mean
delivered: a unicast is delivered when `wait_tx(seq).ok` (MAC-level ACK), a broadcast only says "transmitted". A failed send
(`ok` False, e.g. `reason` "queue_full") is not retried by the API; the program decides.

**UWB ranges** (uwb_ranging.md §7, Track E: U5): `drone.esp32.ranges` maps a peer id to a `Range` (`distance_m`, `quality` 0..100,
`age_ms`, `age_s`, `stale`). It is built from the **newest** `esp32.ranges` message only, so a peer that is missing from it
disappears from the dict. `Range.age_ms` is the entry's `age_ms` (firmware) plus the local age of the message. `Range.stale` is true when
that total is over 1000 ms (the firmware's own validity window) or the message is older than its `stale_after_ms` (3000 // report_hz,
600 ms at the default 5 Hz). The dict is empty without a UWB module. **Ranges are information only: they never move the drone**
(uwb_ranging.md §1); there is no lease and no command.

**Messages from other drones are information only** (contract §8). Neither this API nor a program may turn a received
`Message` or `PeerState` into a command for this drone's flight controller: movement comes from the pilot and the control lease.
There is no lease for the mesh: the mesh commands can't move the drone.
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from swarm import bus
from swarm.api import types

if TYPE_CHECKING:
    from swarm.api.core import Drone

MAX_DATA_BYTES = 180  # contract §8: the compact JSON of `data`
WAIT_TX_TIMEOUT_S = 1.0
SENT_KEPT = 64  # the bounded record of send start times (see `wait_tx`)


def _check_send(to: Any, data: Any) -> None:
    """Client-side checks (contract §8). Raises `BadArg`; nothing has been sent yet."""
    if not isinstance(to, str) or not to:
        raise bus.BadArg("bad_arg", f"`to` must be a non-empty string (a peer id or '*'), got {to!r}")
    if not isinstance(data, dict):
        raise bus.BadArg("bad_arg", f"`data` must be a JSON object (dict), got {type(data).__name__}")
    try:
        encoded = json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise bus.BadArg("bad_arg", f"`data` is not JSON-serializable: {exc}") from None
    if len(encoded) > MAX_DATA_BYTES:
        raise bus.BadArg("bad_arg", f"`data` is {len(encoded)} bytes as compact JSON, the limit is {MAX_DATA_BYTES}")


class Esp32Namespace:
    def __init__(self, drone: Drone) -> None:
        self._drone = drone
        self._sent: dict[int, float] = {}  # seq -> time.monotonic() just before that `send` went out
        self._sent_lock = threading.Lock()

    # ------------------------------------------------------------------------------------------------ reads

    @property
    def link(self) -> types.Link | None:
        value = self._drone.value("esp32.link")
        return value if isinstance(value, types.Link) else None

    @property
    def status(self) -> types.Esp32Status | None:
        value = self._drone.value("esp32.status")
        return value if isinstance(value, types.Esp32Status) else None

    @property
    def peers(self) -> list[types.Peer]:
        """The firmware's peer table (1 Hz), each peer with its latest state v1. `[]` when there is none (or the service is down)."""
        value = self._drone.value("esp32.peers")
        if not isinstance(value, types.Peers):
            return []
        states = self._drone._peer_states_snapshot()
        return [dataclasses.replace(peer, state_v1=_state_of(peer, states)) for peer in value.peers]

    def peer(self, peer_id: str) -> types.Peer | None:
        """The peer called `peer_id`. A peer whose state arrived before the next `peers` message is found too
        (`from_state=True`: `state` is "active" while its state is fresh, "lost" once stale)."""
        for peer in self.peers:
            if peer.id == peer_id:
                return peer
        state = self._drone._peer_states_snapshot().get(peer_id)
        if state is None:
            return None
        return types.Peer(
            id=state.from_id, mac=state.mac, rssi_dbm=state.rssi_dbm, last_seen_s=state.age_s,
            state="lost" if state.stale else "active", state_v1=state, ts_ms=state.ts_ms, from_state=True,
        )  # fmt: skip

    @property
    def ranges(self) -> dict[str, types.Range]:
        """The UWB distance to each peer of the newest `esp32.ranges` message (see the module docstring). `{}` when there is none."""
        value = self._drone.value("esp32.ranges")
        if not isinstance(value, types.Ranges):
            return {}
        return {entry.peer: entry for entry in value.ranges}

    @property
    def uwb(self) -> types.UwbStatus | None:
        """The `uwb` object of `esp32.status`; None when there is no status or the firmware sends none. Stale after 15 s."""
        status = self._drone.value("esp32.status")
        return None if status is None else types.UwbStatus.from_status(status)

    # ------------------------------------------------------------------------------------------------ callbacks

    def on_message(self, callback: Callable[[types.Message], None]) -> Callable[[types.Message], None]:
        """Register `callback(message)` for every `esp32.rx`. Runs on the subscriber thread. Information only. Returns `callback`."""
        return self._drone.on("esp32.rx", callback)

    def on_peer_state(self, callback: Callable[[types.PeerState], None]) -> Callable[[types.PeerState], None]:
        """Register `callback(state)` for every `esp32.peer_state`. Runs on the subscriber thread. Information only. Returns `callback`."""
        return self._drone.on("esp32.peer_state", callback)

    def on_range(self, callback: Callable[[types.Range], None]) -> Callable[[types.Range], None]:
        """Register `callback(range)` for every entry of every `esp32.ranges` message. Runs on the subscriber thread.

        An exception in `callback` is logged (rate-limited) and does not stop the other entries or the thread. Information only.
        Returns `callback`.
        """

        def each(message: types.Ranges) -> None:
            for entry in message.ranges:
                try:
                    callback(entry)
                except Exception:  # noqa: BLE001 - a program's callback must never stop the subscriber thread
                    self._drone._log_callback_error(callback, "esp32.ranges")

        self._drone.on("esp32.ranges", each)
        return callback

    # ------------------------------------------------------------------------------------------------ send

    def send(self, to: str, data: dict[str, Any]) -> int:
        """Queue `data` for peer `to` ("*" = everybody) and return its `seq`. See the module docstring for the rules.

        Raises `BadArg` (checked here, nothing is sent; the service can also refuse), `DeviceUnavailable` when the ESP32 is
        not connected, `CommandTimeout` when `swarm-comm` doesn't answer.
        """
        _check_send(to, data)
        started = time.monotonic()
        result = self._drone.command("esp32", "send", {"to": to, "data": data})
        seq = result.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise bus.Internal("internal", f"the `send` reply has no integer seq: {result!r}")
        with self._sent_lock:
            self._sent[seq] = started
            while len(self._sent) > SENT_KEPT:
                self._sent.pop(next(iter(self._sent)))
        return seq

    def broadcast(self, data: dict[str, Any]) -> int:
        """`send("*", data)`: to every drone in range (only "transmitted" is reported, no ACK)."""
        return self.send("*", data)

    def wait_tx(self, seq: int, timeout_s: float = WAIT_TX_TIMEOUT_S) -> types.TxResult:
        """Wait for the `esp32.tx` of `seq` (from `send`) and return it. Raises `CommandTimeout` when none arrives in time.

        A result that arrived before this call is returned at once. A result left from an earlier run of the service (its
        seq counter restarted) is not taken for this send.
        """
        with self._sent_lock:
            since = self._sent.get(seq, 0.0)
        return self._drone._wait_tx(seq, since, timeout_s)


def _state_of(peer: types.Peer, states: dict[str, types.PeerState]) -> types.PeerState | None:
    state = states.get(peer.id)
    if state is not None:
        return state
    if peer.mac is not None:  # the id can differ in spelling or arrive late: the MAC identifies the radio
        return next((s for s in states.values() if s.mac == peer.mac), None)
    return None
