"""Tiny ZeroMQ PUB/SUB helper for inter-process data (spec 7.3).

One publisher per topic family binds `ipc:///run/swarm/<name>.sock`; any number of subscribers connect to it.
Messages are two frames: the topic (UTF-8) and a JSON payload. Example::

    pub = Publisher("tof")                      # in swarm.tof
    pub.publish("tof.frame", {"channel": 0, "min_mm": 412})

    sub = Subscriber("tof", topics=["tof."])    # in swarm.logic
    msg = sub.recv(timeout_ms=1000)             # -> ("tof.frame", {...}) or None on timeout

Besides telemetry there is a request/reply command channel (contract docs/contracts/swarm_bus.md §6): a ROUTER
`CommandServer` in the service on `<name>.cmd.sock`, a DEALER `CommandClient` in the program::

    server = CommandServer("tof", {"set_gain": handler}, service="tof", version="1", snapshot=pub.snapshot)
    server.serve_forever(stop)                  # in the service; the socket stays in this one thread

    with CommandClient("tof", "my_program") as client:
        client.call("ping")                     # -> {"uptime_s": 12.3}; raises CommandError / CommandTimeout
"""

from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import zmq

RUN_DIR_ENV = "SWARM_RUN_DIR"
DEFAULT_RUN_DIR = "/run/swarm"
CONTRACT_VERSION = 1


def now_ms() -> int:
    """Monotonic milliseconds: the `ts_ms` of every payload (contract §2)."""
    return time.monotonic_ns() // 1_000_000


SNAPSHOT_SKIP_SUFFIX = ".frame"


def run_dir() -> Path:
    return Path(os.environ.get(RUN_DIR_ENV, DEFAULT_RUN_DIR))


def endpoint(name: str) -> str:
    """ZeroMQ endpoint for the bus called `name` (e.g. 'tof' -> ipc:///run/swarm/tof.sock)."""
    if not name or "/" in name or name.startswith("."):
        raise ValueError(f"invalid bus name: {name!r}")
    return f"ipc://{run_dir() / (name + '.sock')}"


def cmd_endpoint(name: str) -> str:
    """ZeroMQ endpoint of the command channel of bus `name` (e.g. 'tof' -> ipc:///run/swarm/tof.cmd.sock)."""
    if not name or "/" in name or name.startswith("."):
        raise ValueError(f"invalid bus name: {name!r}")
    return f"ipc://{run_dir() / (name + '.cmd.sock')}"


def encode(topic: str, payload: Any) -> list[bytes]:
    return [topic.encode("utf-8"), json.dumps(payload, separators=(",", ":")).encode("utf-8")]


def decode(frames: list[bytes]) -> tuple[str, Any]:
    if len(frames) != 2:
        raise ValueError(f"expected 2 frames (topic, payload), got {len(frames)}")
    return frames[0].decode("utf-8"), json.loads(frames[1].decode("utf-8"))


class Publisher:
    """Binds the IPC socket of bus `name`. Create it in exactly one process per bus."""

    def __init__(self, name: str, context: zmq.Context | None = None) -> None:
        self._own_context = context is None
        self._context = context or zmq.Context()
        self.endpoint = endpoint(name)
        self._socket = self._context.socket(zmq.PUB)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._latest: dict[str, bytes] = {}  # topic -> encoded payload (no aliasing of the caller's objects)
        self._latest_lock = threading.Lock()
        try:
            self._socket.bind(self.endpoint)
        except zmq.ZMQError:
            self.close()
            raise

    def publish(self, topic: str, payload: Any) -> None:
        # PUB never blocks: with no subscriber the message is dropped, which is what we want.
        frames = encode(topic, payload)
        self._socket.send_multipart(frames)
        if not topic.endswith(SNAPSHOT_SKIP_SUFFIX):
            with self._latest_lock:
                self._latest[topic] = frames[1]

    def snapshot(self) -> dict[str, Any]:
        """Latest payload of every topic published so far (the `snapshot` command, contract §6).

        Topics ending in `.frame` (raw sensor frames) are not kept. Safe to call from another thread than `publish`.
        """
        with self._latest_lock:
            latest = dict(self._latest)
        return {topic: json.loads(raw) for topic, raw in latest.items()}

    def close(self) -> None:
        self._socket.close()
        if self._own_context:
            self._context.term()

    def __enter__(self) -> Publisher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class Subscriber:
    """Connects to the IPC socket of bus `name`; `topics` are prefixes ('' or empty list = everything)."""

    def __init__(self, name: str, topics: Iterable[str] = ("",), context: zmq.Context | None = None) -> None:
        self._own_context = context is None
        self._context = context or zmq.Context()
        self.endpoint = endpoint(name)
        self._socket = self._context.socket(zmq.SUB)
        self._socket.setsockopt(zmq.LINGER, 0)
        for topic in list(topics) or [""]:
            self._socket.setsockopt(zmq.SUBSCRIBE, topic.encode("utf-8"))
        self._socket.connect(self.endpoint)

    def recv(self, timeout_ms: int | None = None) -> tuple[str, Any] | None:
        """Next (topic, payload), or None if nothing arrived within `timeout_ms` (None = wait forever)."""
        if timeout_ms is not None and not self._socket.poll(timeout_ms):
            return None
        return decode(self._socket.recv_multipart())

    def close(self) -> None:
        self._socket.close()
        if self._own_context:
            self._context.term()

    def __enter__(self) -> Subscriber:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def poll_subscribers(subscribers: Iterable[Subscriber], timeout_ms: int) -> list[Subscriber]:
    """Wait up to `timeout_ms` until one of the `subscribers` has a message; return those that do (empty on timeout).

    One thread can serve several namespaces this way (`swarm.api`). Call it from the thread that owns the sockets.
    """
    subs = list(subscribers)
    if not subs:
        time.sleep(max(0, timeout_ms) / 1000.0)
        return []
    poller = zmq.Poller()
    for sub in subs:
        poller.register(sub._socket, zmq.POLLIN)
    ready = {sock for sock, _ in poller.poll(timeout_ms)}
    return [sub for sub in subs if sub._socket in ready]


# --------------------------------------------------------------------------------------------------------------------
# Command channel (contract §6): ROUTER on the service, DEALER in the program. One request frame, one reply frame.
# --------------------------------------------------------------------------------------------------------------------


class CommandError(Exception):
    """An error reply (contract §6). `.code` is the wire code, `.msg` the text, `.details` the extra `error` fields
    (e.g. ``{"held_by": "other_program"}``). A subclass per contract code exists, see `ERRORS`; a handler can raise
    ``LeaseHeld(msg="held by x", details={"held_by": "x"})`` and the client gets the same exception type back.
    """

    code = "internal"

    def __init__(self, code: str | None = None, msg: str = "", details: dict[str, Any] | None = None) -> None:
        self.code = code if code is not None else type(self).code
        self.msg = msg
        self.details = dict(details or {})
        super().__init__(f"{self.code}: {msg}" if msg else self.code)


class BadRequest(CommandError):
    code = "bad_request"


class UnknownCmd(CommandError):
    code = "unknown_cmd"


class BadArg(CommandError):
    code = "bad_arg"


class LeaseRequired(CommandError):
    code = "lease_required"


class LeaseHeld(CommandError):
    code = "lease_held"


class NotGuided(CommandError):
    code = "not_guided"


class NotArmed(CommandError):
    code = "not_armed"


class NotAllowed(CommandError):
    code = "not_allowed"


class FcUnavailable(CommandError):
    code = "fc_unavailable"


class DeviceUnavailable(CommandError):
    code = "device_unavailable"


class Rejected(CommandError):
    code = "rejected"


class Internal(CommandError):
    code = "internal"


ERRORS: dict[str, type[CommandError]] = {
    cls.code: cls
    for cls in (
        BadRequest,
        UnknownCmd,
        BadArg,
        LeaseRequired,
        LeaseHeld,
        NotGuided,
        NotArmed,
        NotAllowed,
        FcUnavailable,
        DeviceUnavailable,
        Rejected,
        Internal,
    )
}


class CommandTimeout(CommandError):
    """No reply within the client timeout. Raised by the client only; never sent on the wire."""

    code = "timeout"


@dataclass
class Request:
    """A validated request as a handler sees it. `identity` is the ROUTER routing frame (internal to `swarm.bus`)."""

    id: str
    client: str
    cmd: str
    args: dict[str, Any] = field(default_factory=dict)
    lease: str | None = None
    identity: bytes = field(default=b"", repr=False, compare=False)


class _Deferred:
    def __repr__(self) -> str:
        return "DEFERRED"


DEFERRED: Any = _Deferred()
"""Return this from a handler to reply later with `CommandServer.reply` / `reply_error` (from any thread)."""

SLOW_HANDLER_S = 0.2  # contract §6: a service replies within 200 ms; a slower synchronous handler logs a warning
ERROR_LOG_INTERVAL_S = 5.0  # one log line per (command, code) per interval: a looping client can't flood journald
MAX_REQUESTS_PER_POLL = 256  # bounded so one poll() can't starve the caller's loop (the rest is read next poll)


def _ok_reply(req_id: str | None, result: dict[str, Any]) -> dict[str, Any]:
    return {"v": CONTRACT_VERSION, "id": req_id, "ok": True, "result": result}


def _error_reply(req_id: str | None, code: str, msg: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    error = dict(details or {})
    error["code"] = code
    error["msg"] = msg
    return {"v": CONTRACT_VERSION, "id": req_id, "ok": False, "error": error}


class CommandServer:
    """The command channel of a service: a ROUTER socket on `<name>.cmd.sock`.

    **Threading:** the ZeroMQ socket is used only by the thread that calls `poll()` / `serve_forever()` (and `close()`).
    Handlers run in that thread, so they must return within about 200 ms; slower work returns `DEFERRED` and is
    answered later with `reply` / `reply_error`, which are safe to call from any thread: they queue the reply and the
    polling thread sends it at its next `poll()` (at most `poll_ms` later).

    Built-in commands, which `handlers` cannot override: `ping`, `version`, `snapshot`.
    Successful commands are not logged (`set_velocity` runs at 10 Hz and journald volume matters on the Zero 2W);
    errors log one line each (at most one per command and code every few seconds).
    """

    def __init__(
        self,
        name: str,
        handlers: dict[str, Callable[[Request], dict[str, Any] | object]],
        *,
        service: str,
        version: str,
        snapshot: Callable[[], dict[str, Any]] | None = None,
        context: zmq.Context | None = None,
        log: logging.Logger | None = None,
    ) -> None:
        self.log = log or logging.getLogger(f"swarm.bus.{name}")
        self.service = service
        self.version = version
        self._snapshot = snapshot
        self._started = time.monotonic()
        self._builtin = {"ping": self._ping, "version": self._version, "snapshot": self._snapshot_cmd}
        overridden = sorted(set(handlers) & set(self._builtin))
        if overridden:
            self.log.warning("handlers for %s are ignored: built-in commands can't be overridden", ", ".join(overridden))
        self._handlers = {cmd: fn for cmd, fn in handlers.items() if cmd not in self._builtin}
        self._deferred: queue.SimpleQueue[tuple[bytes, dict[str, Any]]] = queue.SimpleQueue()
        self._log_state: dict[tuple[str, str], tuple[float, int]] = {}
        self._own_context = context is None
        self._context = context or zmq.Context()
        self.endpoint = cmd_endpoint(name)
        self._socket = self._context.socket(zmq.ROUTER)
        self._socket.setsockopt(zmq.LINGER, 0)
        try:
            self._socket.bind(self.endpoint)
        except zmq.ZMQError:
            self.close()
            raise

    # -- built-in commands ----------------------------------------------------------------------------------------

    def _ping(self, _req: Request) -> dict[str, Any]:
        return {"uptime_s": round(time.monotonic() - self._started, 3)}

    def _version(self, _req: Request) -> dict[str, Any]:
        return {"contract": CONTRACT_VERSION, "service": self.service, "version": self.version}

    def _snapshot_cmd(self, _req: Request) -> dict[str, Any]:
        return {"topics": self._snapshot() if self._snapshot is not None else {}}

    # -- socket loop (owner thread only) --------------------------------------------------------------------------

    def poll(self, timeout_ms: int = 0) -> int:
        """Wait up to `timeout_ms` for requests, handle every pending one, send the queued deferred replies.

        Returns the number of requests handled. Must be called from the thread that owns the socket.
        """
        self._flush()
        handled = 0
        if self._socket.poll(timeout_ms, zmq.POLLIN):
            while handled < MAX_REQUESTS_PER_POLL:
                try:
                    frames = self._socket.recv_multipart(zmq.NOBLOCK)
                except zmq.Again:
                    break
                handled += 1
                self._handle_frames(frames)
            self._flush()
        return handled

    def serve_forever(self, stop: threading.Event, poll_ms: int = 50) -> None:
        """Run `poll(poll_ms)` until `stop` is set. `poll_ms` bounds both the stop latency and the deferred-reply latency."""
        while not stop.is_set():
            self.poll(poll_ms)
        self._flush()

    def reply(self, req: Request, result: dict[str, Any]) -> None:
        """Answer a request whose handler returned `DEFERRED`. Thread-safe."""
        self._deferred.put((req.identity, _ok_reply(req.id, result)))

    def reply_error(self, req: Request, code: str, msg: str, **details: Any) -> None:
        """Answer a deferred request with an error. Thread-safe."""
        self._deferred.put((req.identity, _error_reply(req.id, code, msg, details)))

    def close(self) -> None:
        self._socket.close()
        if self._own_context:
            self._context.term()

    def __enter__(self) -> CommandServer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals ------------------------------------------------------------------------------------------------

    def _flush(self) -> None:
        while True:
            try:
                identity, reply = self._deferred.get_nowait()
            except queue.Empty:
                return
            self._send(identity, reply)

    def _send(self, identity: bytes, reply: dict[str, Any]) -> None:
        try:
            payload = json.dumps(reply, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            self._log_limited(("", "internal"), logging.ERROR, "reply for %s is not JSON-serializable: %s", reply.get("id"), exc)
            payload = json.dumps(_error_reply(reply.get("id"), "internal", "reply not serializable"), separators=(",", ":")).encode()
        try:
            self._socket.send_multipart([identity, payload], zmq.NOBLOCK)
        except zmq.ZMQError as exc:  # the client is gone or its queue is full: nothing to do, it will time out
            self._log_limited(("", "send"), logging.WARNING, "reply %s not sent: %s", reply.get("id"), exc)

    def _log_limited(self, key: tuple[str, str], level: int, msg: str, *args: Any, exc_info: bool = False) -> None:
        now = time.monotonic()
        last, suppressed = self._log_state.get(key, (None, 0))
        if last is not None and now - last < ERROR_LOG_INTERVAL_S:
            self._log_state[key] = (last, suppressed + 1)
            return
        if len(self._log_state) > 256:  # keys come from clients (unknown command names): keep the table bounded
            self._log_state.clear()
        self._log_state[key] = (now, 0)
        if suppressed:
            msg += f" (+{suppressed} similar suppressed)"
        self.log.log(level, msg, *args, exc_info=exc_info)

    def _reject(self, identity: bytes, req_id: str | None, code: str, msg: str, cmd: str = "") -> None:
        self._log_limited((cmd, code), logging.WARNING, "request rejected: %s: %s", code, msg)
        self._send(identity, _error_reply(req_id, code, msg))

    def _handle_frames(self, frames: list[bytes]) -> None:
        if len(frames) != 2:
            self._log_limited(("", "framing"), logging.WARNING, "dropped a message with %d frames (expected 2)", len(frames))
            return
        identity, raw = frames
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._reject(identity, None, "bad_request", "not JSON")
            return
        if not isinstance(msg, dict):
            self._reject(identity, None, "bad_request", "request must be a JSON object")
            return
        req_id = msg.get("id") if isinstance(msg.get("id"), str) else None
        cmd = msg.get("cmd")
        problem = None
        if req_id is None:
            problem = "missing or non-string 'id'"
        elif not isinstance(cmd, str):
            problem = "missing or non-string 'cmd'"
        elif type(msg.get("v")) is not int or msg["v"] != CONTRACT_VERSION:
            problem = f"unsupported 'v' (this service speaks v{CONTRACT_VERSION})"
        elif "args" in msg and not isinstance(msg["args"], dict):
            problem = "'args' must be an object"
        elif msg.get("lease") is not None and not isinstance(msg["lease"], str):
            problem = "'lease' must be a string"
        if problem is not None:
            self._reject(identity, req_id, "bad_request", problem)
            return
        handler = self._builtin.get(cmd) or self._handlers.get(cmd)
        if handler is None:
            self._reject(identity, req_id, "unknown_cmd", f"no such command: {cmd[:64]}")
            return
        client = msg.get("client") if isinstance(msg.get("client"), str) else "?"
        req = Request(req_id, client, cmd, msg.get("args", {}), msg.get("lease"), identity)
        self._run_handler(handler, req)

    def _run_handler(self, handler: Callable[[Request], Any], req: Request) -> None:
        started = time.monotonic()
        try:
            result = handler(req)
        except CommandTimeout:  # client-side only: never on the wire
            self._internal(req, "handler raised CommandTimeout", "handler failed")
        except CommandError as exc:
            if exc.code not in ERRORS:  # contract §6: only the documented codes go on the wire
                self._internal(req, f"handler for {req.cmd} raised CommandError with non-contract code {exc.code!r}: {exc.msg}", "internal error")
            else:
                self._log_limited((req.cmd, exc.code), logging.WARNING, "%s from %s failed: %s", req.cmd, req.client, exc)
                self._send(req.identity, _error_reply(req.id, exc.code, exc.msg, exc.details))
        except Exception:  # a bug in a handler must not stop the service
            self._internal(req, f"handler for {req.cmd} from {req.client} raised", "internal error", exc_info=True)
        else:
            if result is DEFERRED:
                pass
            elif isinstance(result, dict):
                self._send(req.identity, _ok_reply(req.id, result))
            else:
                self._internal(req, f"handler for {req.cmd} returned {type(result).__name__}, not a dict", "internal error")
        elapsed = time.monotonic() - started
        if elapsed > SLOW_HANDLER_S:
            self._log_limited(
                (req.cmd, "slow"), logging.WARNING, "handler for %s took %.0f ms (limit %.0f ms)", req.cmd, elapsed * 1000, SLOW_HANDLER_S * 1000
            )

    def _internal(self, req: Request, log_msg: str, msg: str, exc_info: bool = False) -> None:
        self._log_limited((req.cmd, "internal"), logging.ERROR, "%s", log_msg, exc_info=exc_info)
        self._send(req.identity, _error_reply(req.id, "internal", msg))


class CommandClient:
    """The program side of the command channel: a DEALER socket connected to `<name>.cmd.sock`.

    `IMMEDIATE` is set, so a request is never queued for a server that isn't connected, and the socket is closed and
    recreated after every timeout: a request that timed out can never reach a server that starts later (an old
    `set_velocity` must not run after a restart). `call` is thread-safe (one lock; calls are serialized).
    """

    def __init__(self, name: str, client: str, *, timeout_s: float = 1.0, context: zmq.Context | None = None) -> None:
        self.client = client
        self.timeout_s = timeout_s
        self.endpoint = cmd_endpoint(name)
        self._own_context = context is None
        self._context = context or zmq.Context()
        self._lock = threading.Lock()
        self._prefix = f"{client}-{secrets.token_hex(2)}"  # unique across restarts of this process
        self._counter = 0
        self._closed = False
        self._socket = self._open()

    def _open(self) -> zmq.Socket:
        sock = self._context.socket(zmq.DEALER)
        sock.setsockopt(zmq.LINGER, 0)
        sock.setsockopt(zmq.IMMEDIATE, 1)
        sock.connect(self.endpoint)
        return sock

    def _reset(self) -> None:
        self._socket.close()
        self._socket = self._open()

    def call(
        self, cmd: str, args: dict[str, Any] | None = None, *, lease: str | None = None, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """Send one command and return its `result`. Raises a `CommandError` subclass for an error reply and
        `CommandTimeout` when nothing valid arrived within `timeout_s` (default: the client's), send included."""
        timeout = self.timeout_s if timeout_s is None else timeout_s
        with self._lock:
            if self._closed:
                raise RuntimeError("CommandClient is closed")
            self._counter += 1
            req_id = f"{self._prefix}-{self._counter}"
            request: dict[str, Any] = {"v": CONTRACT_VERSION, "id": req_id, "client": self.client, "cmd": cmd, "args": args or {}}
            if lease is not None:
                request["lease"] = lease
            payload = json.dumps(request, separators=(",", ":")).encode("utf-8")
            deadline = time.monotonic() + timeout
            try:
                reply = self._exchange(payload, req_id, deadline)
            except BaseException:  # timeout, a socket error or Ctrl-C: the request may be in flight, so drop the socket
                self._reset()
                raise
        if reply["ok"]:
            return reply["result"]
        error = dict(reply["error"])
        code, msg = error.pop("code"), error.pop("msg", "")
        raise ERRORS.get(code, CommandError)(code, msg, error)

    def _exchange(self, payload: bytes, req_id: str, deadline: float) -> dict[str, Any]:
        def remaining_ms() -> int:
            return max(0, int((deadline - time.monotonic()) * 1000) + 1)

        timeout = CommandTimeout("timeout", f"no reply to {req_id} from {self.endpoint}")
        if not self._socket.poll(remaining_ms(), zmq.POLLOUT):  # IMMEDIATE: writable only once a server is connected
            raise timeout
        try:
            self._socket.send(payload, zmq.NOBLOCK)
        except zmq.Again:
            raise timeout from None
        while True:
            if not self._socket.poll(remaining_ms(), zmq.POLLIN):
                raise timeout
            try:
                frames = self._socket.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                continue
            reply = self._parse_reply(frames)
            if reply is not None and reply["id"] == req_id:
                return reply
            # anything else is a late reply to an earlier request, or garbage: drop it and keep waiting

    @staticmethod
    def _parse_reply(frames: list[bytes]) -> dict[str, Any] | None:
        if len(frames) != 1:
            return None
        try:
            reply = json.loads(frames[0].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(reply, dict) or not isinstance(reply.get("id"), str):
            return None
        if reply.get("ok") is True and isinstance(reply.get("result"), dict):
            return reply
        error = reply.get("error")
        if reply.get("ok") is False and isinstance(error, dict) and isinstance(error.get("code"), str):
            return reply
        return None

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._socket.close()
            if self._own_context:
                self._context.term()

    def __enter__(self) -> CommandClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
