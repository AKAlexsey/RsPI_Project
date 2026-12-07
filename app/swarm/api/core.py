"""`Drone`: the program's view of its own drone over the bus (contract docs/contracts/swarm_bus.md §2, §4, §5, §6, §8, §10).

Thread model
    * The program's thread(s) call the properties (`drone.fc.status`, `drone.tof.obstacles`, ...) and the commands.
    * **One subscriber thread per `Drone`** (`swarm-api-sub`) polls the SUB sockets of `fc`, `tof` and `esp32` together, parses every
      message into its typed value (`swarm.api.types`) and stores the latest one per topic. Values are immutable, so a
      reader never sees a half-updated value. `on_frame(cb)`, `on_message(cb)` and `on_peer_state(cb)` callbacks run on this thread: keep them short.
    * `fc.control()` adds one more short-lived thread per active lease (the renew thread, see `swarm.api.fc`).
    * Commands use one `swarm.bus.CommandClient` per namespace (thread-safe, calls are serialized). The default timeout is
      1 s (contract §6); `gripper` uses 3 s.

Start-up
    The constructor connects the SUB sockets first, then asks every namespace for its `snapshot` (contract §6) so the first
    values are there before the first PUB. A namespace whose service isn't running gives `None` values and one log line,
    not an error (for `esp32` that is `swarm-comm`); its topics are picked up as soon as the service publishes (the SUB socket reconnects by itself, also
    after a service restart). Values then go stale (`.stale`) while a service is down and recover when it is back.

No hardware access: this module needs only `swarm.bus` (and `swarm.tof.geometry` through `swarm.api.tof`).
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

import zmq

from swarm import bus
from swarm.api import types
from swarm.api.esp32 import Esp32Namespace
from swarm.api.fc import FcNamespace
from swarm.api.tof import TofNamespace

log = logging.getLogger("swarm.api")

NAMESPACES = ("fc", "tof", "esp32")
SERVICE_UNITS = {"fc": "swarm-fc", "tof": "swarm-tof", "esp32": "swarm-comm"}  # the systemd unit behind each bus namespace
POLL_MS = 50  # the subscriber thread's poll: also the latency of close()
MAX_MESSAGES_PER_WAKEUP = 200  # per socket, so one busy namespace can't starve the other
EVENTS_KEPT = 50  # the bounded `fc.events` deque
TX_KEPT = 64  # the bounded record of `esp32.tx` results
PEER_STATES_KEPT = 64  # the bounded per-peer record of `esp32.peer_state`
CALLBACK_LOG_INTERVAL_S = 10.0  # one log line per failing callback per interval


class Drone:
    """Connects to this drone's services. A context manager: `with Drone(client="my_program") as drone: ...`.

    `client` is the short program name the services see (logs, lease ownership). Thread-safe for reads and commands.
    """

    def __init__(
        self,
        client: str = "program",
        *,
        snapshot_timeout_s: float = 0.3,
        command_timeout_s: float = 1.0,
    ) -> None:
        self.client = client
        self.command_timeout_s = command_timeout_s
        self._ctx = zmq.Context()
        self._closed = False
        self._close_lock = threading.Lock()
        self._cond = threading.Condition()  # guards the cache below, notified on every update
        self._latest: dict[str, types.Value] = {}
        self._frames: dict[int, types.TofFrame] = {}
        self._events: deque[types.FcEvent] = deque(maxlen=EVENTS_KEPT)
        self._peer_states: dict[str, types.PeerState] = {}  # peer id -> its latest state v1
        self._tx: dict[int, tuple[types.TxResult, float]] = {}  # seq -> (result, time.monotonic() when it arrived)
        self._callbacks: dict[str, list[Callable[[Any], None]]] = {}
        self._callbacks_lock = threading.Lock()
        self._callback_errors: dict[int, tuple[float, int]] = {}  # id(callback) -> (last logged, suppressed since)
        self._dropped: set[str] = set()  # topics for which a drop was already logged
        self._controls: set[Any] = set()
        self._controls_lock = threading.Lock()
        self._subs: dict[str, bus.Subscriber] = {}
        self._cmds: dict[str, bus.CommandClient] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        try:
            for ns in NAMESPACES:
                self._subs[ns] = bus.Subscriber(ns, [""], context=self._ctx)
                self._cmds[ns] = bus.CommandClient(ns, client, timeout_s=command_timeout_s, context=self._ctx)
            for ns in NAMESPACES:
                self._load_snapshot(ns, snapshot_timeout_s)
            self.fc = FcNamespace(self)
            self.tof = TofNamespace(self)
            self.esp32 = Esp32Namespace(self)
            self._thread = threading.Thread(target=self._run, name="swarm-api-sub", daemon=True)
            self._thread.start()
        except BaseException:
            self.close()
            raise

    # ------------------------------------------------------------------------------------------------ reading

    def value(self, topic: str) -> types.Value | None:
        """The latest typed value of `topic` (e.g. "fc.status"), or None if none was received yet."""
        with self._cond:
            return self._latest.get(topic)

    def service(self, namespace: str) -> types.ServiceHealth | None:
        """The `<namespace>.service` health ("fc", "tof", "esp32"), or None if never received."""
        if namespace not in NAMESPACES:
            raise ValueError(f"unknown namespace {namespace!r} (known: {', '.join(NAMESPACES)})")
        value = self.value(f"{namespace}.service")
        return value if isinstance(value, types.ServiceHealth) else None

    def wait_ready(self, topics: Iterable[str], timeout_s: float = 5.0) -> None:
        """Wait until every topic in `topics` has a value that is not stale. Raises `CommandTimeout` naming the missing ones."""
        wanted = list(topics)
        unknown = [t for t in wanted if t not in types.TYPES or types.TYPES[t].STALE_AFTER_S is None]
        if unknown:
            raise ValueError(f"unknown topics, or events that are never 'ready': {', '.join(unknown)}")
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                missing = [t for t in wanted if (v := self._latest.get(t)) is None or v.stale]
                if not missing:
                    return
                left = deadline - time.monotonic()
                if left <= 0:
                    raise bus.CommandTimeout("timeout", f"no fresh value after {timeout_s:g} s for: {', '.join(missing)}")
                self._cond.wait(min(left, 0.1))  # short slices: a value can become stale while we wait

    def on(self, topic: str, callback: Callable[[Any], None]) -> Callable[[Any], None]:
        """Call `callback(value)` for every new message of `topic`, on the subscriber thread. Returns `callback`."""
        if topic not in types.TYPES:
            raise ValueError(f"unknown topic {topic!r}")
        with self._callbacks_lock:
            self._callbacks.setdefault(topic, []).append(callback)
        return callback

    def off(self, topic: str, callback: Callable[[Any], None]) -> None:
        with self._callbacks_lock:
            if callback in self._callbacks.get(topic, []):
                self._callbacks[topic].remove(callback)

    # ------------------------------------------------------------------------------------------------ commands

    def command(
        self, namespace: str, cmd: str, args: dict[str, Any] | None = None, *, lease: str | None = None, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """Send one command to a service and return its result (contract §6). Raises the typed `swarm.bus` errors."""
        if namespace not in self._cmds:
            raise ValueError(f"unknown namespace {namespace!r} (known: {', '.join(NAMESPACES)})")
        return self._cmds[namespace].call(cmd, args, lease=lease, timeout_s=timeout_s)

    # ------------------------------------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        """Stop the subscriber thread, release open leases and close every socket. Safe to call twice."""
        if threading.current_thread() is self._thread:
            raise RuntimeError("Drone.close() must not be called from a callback (the subscriber thread)")
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        with self._controls_lock:
            controls = list(self._controls)
        for control in controls:
            control.release()
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        for sub in self._subs.values():
            sub.close()
        for cmd in self._cmds.values():
            cmd.close()
        self._ctx.term()

    def __enter__(self) -> Drone:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------------------------------------ internals for the namespaces

    def _events_snapshot(self) -> tuple[types.FcEvent, ...]:
        with self._cond:
            return tuple(self._events)

    def _frames_snapshot(self) -> dict[int, types.TofFrame]:
        with self._cond:
            return dict(self._frames)

    def _peer_states_snapshot(self) -> dict[str, types.PeerState]:
        with self._cond:
            return dict(self._peer_states)

    def _wait_tx(self, seq: int, since: float, timeout_s: float) -> types.TxResult:
        """The `esp32.tx` of `seq` that arrived at `since` (a `time.monotonic()` reading) or later; `CommandTimeout` after `timeout_s`."""
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                entry = self._tx.get(seq)
                if entry is not None and entry[1] >= since:
                    return entry[0]
                left = deadline - time.monotonic()
                if left <= 0:
                    raise bus.CommandTimeout("timeout", f"no esp32.tx for seq {seq} after {timeout_s:g} s")
                self._cond.wait(left)

    def _new_command_client(self, namespace: str) -> bus.CommandClient:
        """A separate DEALER (its own socket) for the lease renew thread, so a slow `gripper` can't block a renew."""
        return bus.CommandClient(namespace, self.client, timeout_s=self.command_timeout_s, context=self._ctx)

    def _register_control(self, control: Any) -> None:
        with self._controls_lock:
            self._controls.add(control)

    def _unregister_control(self, control: Any) -> None:
        with self._controls_lock:
            self._controls.discard(control)

    # ------------------------------------------------------------------------------------------------ ingest

    def _load_snapshot(self, namespace: str, timeout_s: float) -> None:
        try:
            result = self._cmds[namespace].call("snapshot", timeout_s=timeout_s)
        except bus.CommandError as exc:
            log.warning(
                "%s: no answer to `snapshot` (%s); its values stay None until the service publishes (is %s running?)",
                namespace, exc, SERVICE_UNITS[namespace],
            )  # fmt: skip
            return
        topics = result.get("topics")
        if not isinstance(topics, dict):
            log.warning("%s: `snapshot` reply has no topics", namespace)
            return
        for topic, payload in topics.items():
            self._ingest(topic, payload, live=False)

    def _ingest(self, topic: str, payload: Any, *, live: bool) -> None:
        """Parse and store one message. `live` is False for the start-up snapshot (no callbacks; its `fc.event` only seeds `fc.events`, marked `from_snapshot`)."""
        try:
            value = types.parse(topic, payload)
        except types.ParseError as exc:
            if topic not in self._dropped:  # one line per topic: a broken publisher at 10 Hz must not flood journald
                self._dropped.add(topic)
                log.warning("dropping an invalid %s message (%s); further drops of this topic are not logged", topic, exc)
            return
        if value is None:
            return  # a topic this version doesn't know: ignored (contract §2)
        with self._cond:
            if isinstance(value, types.FcEvent):
                if not live:
                    self._events.append(dataclasses.replace(value, from_snapshot=True))  # the seed: marked, first, no callbacks
                else:
                    seed = self._events[0] if self._events else None
                    if seed is None or not (seed.from_snapshot and (seed.ts_ms, seed.text) == (value.ts_ms, value.text)):
                        self._events.append(value)
            elif isinstance(value, types.Message):
                pass  # a received message is delivered to the callbacks only: it is not a state to keep
            elif isinstance(value, types.TxResult):
                self._store_tx(value)
            else:
                old = self._latest.get(topic)
                if old is None or value.ts_ms >= old.ts_ms:  # a snapshot can be newer than a message queued before it
                    self._latest[topic] = value
                if isinstance(value, types.PeerState):
                    self._store_peer_state(value)
                if isinstance(value, types.TofFrame):
                    old_frame = self._frames.get(value.sensor)
                    if old_frame is None or value.ts_ms >= old_frame.ts_ms:
                        self._frames[value.sensor] = value
            self._cond.notify_all()
        if live:
            self._dispatch(topic, value)

    def _store_tx(self, result: types.TxResult) -> None:
        """Called with `_cond` held. Kept so `wait_tx` also finds a result that arrived before it was called."""
        self._tx.pop(result.seq, None)  # re-insert at the end: the oldest entry is the first to go
        self._tx[result.seq] = (result, time.monotonic())
        while len(self._tx) > TX_KEPT:
            self._tx.pop(next(iter(self._tx)))

    def _store_peer_state(self, state: types.PeerState) -> None:
        """Called with `_cond` held: the latest state per peer (by the sender's id)."""
        old = self._peer_states.get(state.from_id)
        if old is None or state.ts_ms >= old.ts_ms:
            self._peer_states[state.from_id] = state
        while len(self._peer_states) > PEER_STATES_KEPT:  # a bounded record, whatever ids arrive
            oldest = min(self._peer_states.values(), key=lambda s: s.ts_ms)
            del self._peer_states[oldest.from_id]

    def _dispatch(self, topic: str, value: types.Value) -> None:
        with self._callbacks_lock:
            callbacks = list(self._callbacks.get(topic, ()))
        for callback in callbacks:
            try:
                callback(value)
            except Exception:  # noqa: BLE001 - a program's callback must never stop the subscriber thread
                self._log_callback_error(callback, topic)

    def _log_callback_error(self, callback: Callable[[Any], None], topic: str) -> None:
        now = time.monotonic()
        last, suppressed = self._callback_errors.get(id(callback), (None, 0))
        if last is not None and now - last < CALLBACK_LOG_INTERVAL_S:
            self._callback_errors[id(callback)] = (last, suppressed + 1)
            return
        self._callback_errors[id(callback)] = (now, 0)
        extra = f" (+{suppressed} similar suppressed)" if suppressed else ""
        log.exception("callback %r for %s raised%s", callback, topic, extra)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                for sub in bus.poll_subscribers(self._subs.values(), POLL_MS):
                    self._drain(sub)
            except Exception:  # noqa: BLE001 - the thread must outlive any surprise
                if not self._stop.is_set():
                    log.exception("subscriber thread: unexpected error (continuing)")
                    self._stop.wait(0.1)

    def _drain(self, sub: bus.Subscriber) -> None:
        for _ in range(MAX_MESSAGES_PER_WAKEUP):
            try:
                message = sub.recv(0)
            except ValueError as exc:  # not two frames, or not JSON
                key = f"undecodable:{sub.endpoint}"
                if key not in self._dropped:
                    self._dropped.add(key)
                    log.warning("dropping an undecodable message on %s (%s); further ones are not logged", sub.endpoint, exc)
                continue
            if message is None:
                return
            self._ingest(message[0], message[1], live=True)
