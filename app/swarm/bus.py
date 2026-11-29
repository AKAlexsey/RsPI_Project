"""Tiny ZeroMQ PUB/SUB helper for inter-process data (spec 7.3).

One publisher per topic family binds `ipc:///run/swarm/<name>.sock`; any number of subscribers connect to it.
Messages are two frames: the topic (UTF-8) and a JSON payload. Example::

    pub = Publisher("tof")                      # in swarm.tof
    pub.publish("tof.frame", {"channel": 0, "min_mm": 412})

    sub = Subscriber("tof", topics=["tof."])    # in swarm.logic
    msg = sub.recv(timeout_ms=1000)             # -> ("tof.frame", {...}) or None on timeout
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import zmq

RUN_DIR_ENV = "SWARM_RUN_DIR"
DEFAULT_RUN_DIR = "/run/swarm"


def run_dir() -> Path:
    return Path(os.environ.get(RUN_DIR_ENV, DEFAULT_RUN_DIR))


def endpoint(name: str) -> str:
    """ZeroMQ endpoint for the bus called `name` (e.g. 'tof' -> ipc:///run/swarm/tof.sock)."""
    if not name or "/" in name or name.startswith("."):
        raise ValueError(f"invalid bus name: {name!r}")
    return f"ipc://{run_dir() / (name + '.sock')}"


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
        try:
            self._socket.bind(self.endpoint)
        except zmq.ZMQError:
            self.close()
            raise

    def publish(self, topic: str, payload: Any) -> None:
        # PUB never blocks: with no subscriber the message is dropped, which is what we want.
        self._socket.send_multipart(encode(topic, payload))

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
