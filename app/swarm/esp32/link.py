"""Serial transport for the ESP32 link: open the port safely, send JSON commands, wait for events, switch baud.

`Link` wraps a pyserial port (or anything with read/write/flush/in_waiting/baudrate/reset_input_buffer/close).
It keeps the line buffer, drops over-long lines, ignores everything that is not a JSON object, and exposes the
request/reply helpers `info`, `ping` and `set_id`.
"""

from __future__ import annotations

import collections
import time
from collections.abc import Callable
from typing import Any

from swarm.esp32 import protocol
from swarm.esp32.protocol import Timeouts

READ_POLL_S = 0.02  # port read timeout: the longest a single read blocks

Accept = Callable[[dict[str, Any]], bool]


class LinkError(Exception):
    """Problem on the link that the user has to see."""


class DeviceSilent(LinkError):
    """The ESP32 did not answer (wiring, power, baud, or firmware that is busy/not running)."""


class DeviceError(LinkError):
    """The ESP32 answered with an error event."""

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


def open_port(path: str, baud: int) -> Any:
    """Open the UART exclusively with DTR/RTS low.

    On a USB board DTR/RTS drive EN/IO0 through the auto-reset circuit; asserting them would reset the ESP32 on open.
    The levels are set before open() so pyserial does not raise them.
    """
    import serial

    ser = serial.Serial()
    ser.port = path
    ser.baudrate = baud
    ser.timeout = READ_POLL_S
    ser.write_timeout = 5.0
    ser.exclusive = True
    ser.dtr = False
    ser.rts = False
    try:
        ser.open()
    except (OSError, serial.SerialException) as exc:
        raise LinkError(f"cannot open {path}: {exc}") from exc
    return ser


class Link:
    def __init__(self, ser: Any, base_baud: int = protocol.BAUD_NORMAL) -> None:
        self.ser = ser
        self.base_baud = base_baud
        self._buf = bytearray()
        self._skip_rest = False  # the current line is over-long: drop it up to its newline
        self._queue: collections.deque[dict[str, Any]] = collections.deque()

    # ---- low level -------------------------------------------------------------------------------------------

    @property
    def baud(self) -> int:
        return int(self.ser.baudrate)

    def set_baud(self, baud: int) -> None:
        if self.baud != baud:
            self.ser.baudrate = baud
            self._buf.clear()  # a partial line received at the old speed is noise
            self._skip_rest = False

    def write(self, data: bytes) -> None:
        self.ser.write(data)
        self.ser.flush()

    def send(self, cmd: str, **fields: Any) -> None:
        self.write(protocol.encode_cmd(cmd, **fields))

    def drain(self) -> None:
        """Forget everything received so far (stale ACKs, boot noise)."""
        self.ser.reset_input_buffer()
        self._buf.clear()
        self._queue.clear()
        self._skip_rest = False

    def _feed(self, data: bytes) -> None:
        self._buf += data
        while (end := self._buf.find(b"\n")) >= 0:
            line = bytes(self._buf[:end])
            del self._buf[: end + 1]
            if self._skip_rest:
                self._skip_rest = False
                continue
            event = protocol.decode_line(line)
            if event is None and b'{"evt"' in line:
                # ROM boot noise without a final newline can be glued in front of the first JSON line (the hello)
                event = protocol.decode_line(line[line.index(b'{"evt"') :])
            if event is not None:
                self._queue.append(event)
        if len(self._buf) > protocol.MAX_LINE:
            self._buf.clear()
            self._skip_rest = True

    def _pump(self) -> None:
        data = self.ser.read(max(1, int(getattr(self.ser, "in_waiting", 0))))
        if data:
            self._feed(data)

    def poll(self) -> list[dict[str, Any]]:
        """One read (blocks at most the port's read timeout), then every complete event received so far.

        For a service loop that serves several things at once; `wait` and `request` are for the one-shot tools.
        """
        self._pump()
        events = list(self._queue)
        self._queue.clear()
        return events

    # ---- events ----------------------------------------------------------------------------------------------

    def wait(self, accept: Accept, timeout: float) -> dict[str, Any] | None:
        """The first received event for which `accept` is true (others are dropped), or None after `timeout`.

        `accept` may raise to turn a particular event into an error.
        """
        deadline = time.monotonic() + timeout
        while True:
            while self._queue:
                event = self._queue.popleft()
                if accept(event):
                    return event
            if time.monotonic() >= deadline:
                return None
            self._pump()

    def request(self, cmd: str, accept: Accept, *, tries: int, try_s: float, **fields: Any) -> dict[str, Any] | None:
        """Send `cmd` up to `tries` times, waiting `try_s` after each, until `accept` matches a reply."""
        for _ in range(tries):
            self.send(cmd, **fields)
            event = self.wait(accept, try_s)
            if event is not None:
                return event
        return None

    @staticmethod
    def _reply(cmd: str, evt: str) -> Accept:
        """Accept `{"evt": evt}`; an error event for this very command is fatal; hello, banner noise and the rest are ignored."""

        def accept(event: dict[str, Any]) -> bool:
            name = event.get("evt")
            if name == evt:
                return True
            if name == "error" and event.get("cmd") == cmd:
                reason = str(event.get("reason", "?"))
                field = f" (field {event['field']})" if "field" in event else ""
                raise DeviceError(f"{cmd}: device error {reason}{field}", reason)
            return False

        return accept

    # ---- commands --------------------------------------------------------------------------------------------

    def info(self, t: Timeouts) -> dict[str, Any]:
        event = self.request("info", self._reply("info", "info"), tries=t.info_tries, try_s=t.info_try_s)
        if event is None:
            raise DeviceSilent(f"no reply to info within {t.info_tries} x {t.info_try_s:g} s")
        return event

    def ping(self, t: Timeouts, tries: int | None = None) -> tuple[dict[str, Any], float]:
        """(pong event, round trip of the successful try in seconds)."""
        accept = self._reply("ping", "pong")
        for _ in range(tries or t.info_tries):
            started = time.monotonic()
            self.send("ping")
            event = self.wait(accept, t.info_try_s)
            if event is not None:
                return event, time.monotonic() - started
        raise DeviceSilent(f"no pong within {tries or t.info_tries} x {t.info_try_s:g} s")

    def alive(self, t: Timeouts) -> bool:
        """True if the device answers a ping within `alive_s` (used after an abort, at the normal baud)."""
        accept = self._reply("ping", "pong")
        deadline = time.monotonic() + t.alive_s
        while time.monotonic() < deadline:
            try:
                self.send("ping")
                if self.wait(accept, min(t.alive_try_s, max(0.0, deadline - time.monotonic()))) is not None:
                    return True
            except LinkError:
                return False
        return False

    def set_id(self, drone_id: str, t: Timeouts) -> dict[str, Any]:
        if not protocol.valid_id(drone_id):
            raise ValueError(f"invalid id {drone_id!r}, expected {protocol.ID_PATTERN.pattern}")
        event = self.request("set_id", self._reply("set_id", "id"), tries=2, try_s=t.set_id_s, id=drone_id)
        if event is None:
            raise DeviceSilent(f"no reply to set_id within {t.set_id_s:g} s")
        if event.get("id") != drone_id:
            raise DeviceError(f"set_id: device answered id {event.get('id')!r}, expected {drone_id!r}")
        return event

    def close(self) -> None:
        """Back to the normal baud, then close; never raises."""
        try:
            self.set_baud(self.base_baud)
        except Exception:  # port already gone: closing is all that is left to do
            pass
        try:
            self.ser.close()
        except Exception:
            pass

    def __enter__(self) -> Link:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
