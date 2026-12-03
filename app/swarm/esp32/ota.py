"""Host side of the UART OTA (contract section 5): the state machine that streams an app image to the ESP32.

    ota_begin -> ota_ready -> baud switch -> frames with ACK/retry -> ota_end -> ota_ok -> 115200 -> hello -> ota_confirm

Safety rules implemented here:
- the line is back at the normal baud on EVERY exit path (success, error, exception, signal);
- an ACK counts only for the seq that is in flight; stale ACKs are ignored;
- a device `ota_error` during the transfer is final (no abort is sent to a device that already gave up);
- before `ota_abort` the line is silent long enough for the device parser to reset (a half-received frame would
  swallow the abort); after `ota_ok` an abort is never sent;
- the image is confirmed only if the hello after the reboot reports the sha256 of the image that was sent.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from swarm.esp32 import protocol
from swarm.esp32.link import Link
from swarm.esp32.protocol import Timeouts

Progress = Callable[[int, int, float], None]  # bytes sent, total, bytes/s
Log = Callable[[str], None]


class OtaError(Exception):
    """The update failed; the message says what happened and what the ESP32 is doing now.

    `reason` is the device's `ota_error` reason (contract 5.5: "sha256", "size", ...) when the device refused or gave up.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class OtaOptions:
    baud: int = 460800  # requested transfer baud
    chunk: int = 1024  # requested bytes per frame
    base_baud: int = protocol.BAUD_NORMAL  # the line speed outside the transfer
    confirm: bool = True  # False = leave the image unconfirmed (rollback test)


@dataclass
class OtaResult:
    hello: dict[str, Any]
    confirmed: bool
    size: int
    sha256: str
    baud: int  # transfer baud actually used
    chunk: int
    frames: int
    resends: int
    seconds: float
    warnings: list[str] = field(default_factory=list)

    @property
    def bytes_per_s(self) -> float:
        return self.size / self.seconds if self.seconds > 0 else 0.0


def _noop(*_args: object) -> None:
    return None


def flash(
    link: Link,
    image: bytes,
    options: OtaOptions,
    timeouts: Timeouts | None = None,
    *,
    progress: Progress = _noop,
    log: Log = _noop,
    recover: Callable[[], None] | None = None,
    on_end_sent: Callable[[], None] | None = None,
    announce_sha256: str | None = None,
) -> OtaResult:
    """Stream `image` to the ESP32. `recover` resets the board when it stays silent after an abort (esp32ctl reset).

    `announce_sha256` (lower-case hex) goes into `ota_begin` instead of the image's own hash, and the hello after the reboot
    is checked against it. A different value makes the ESP32 reject the image with `ota_error sha256` (corrupted-image test).

    `on_end_sent` is called just before `ota_end` is written: from then on the device may run the new image unconfirmed.
    """
    t = timeouts or Timeouts()
    if not image:
        raise OtaError("the image is empty")
    sha = announce_sha256 or hashlib.sha256(image).hexdigest()
    size = len(image)
    if not protocol.CHUNK_MIN <= options.chunk <= protocol.CHUNK_MAX:
        raise OtaError(f"chunk {options.chunk} outside {protocol.CHUNK_MIN}..{protocol.CHUNK_MAX}")
    if options.baud not in protocol.OTA_BAUDS:
        raise OtaError(f"baud {options.baud} not one of {protocol.OTA_BAUDS}")

    state = "idle"  # idle -> begun (the device may be in OTA) -> ended (ota_end sent: never abort again)
    device_gave_up = False
    done = False
    try:
        link.set_baud(options.base_baud)
        link.drain()
        state = "begun"
        link.send("ota_begin", size=size, sha256=sha, baud=options.baud, chunk=options.chunk)

        def ready_or_error(event: dict[str, Any]) -> bool:
            if event.get("evt") == "ota_error":
                raise _DeviceGaveUp(f"ota_begin refused: {event.get('reason', '?')}", event.get("reason"))
            return event.get("evt") == "ota_ready"

        ready = link.wait(ready_or_error, t.ready_s)
        if ready is None:
            raise OtaError(f"no ota_ready within {t.ready_s:g} s (firmware without OTA support, or busy)")
        baud, chunk = _validate_ready(ready, options)
        if baud != link.baud:
            link.set_baud(baud)
            time.sleep(t.switch_delay_s)
        link.drain()
        log(f"ota ready: {size} bytes, {chunk} bytes/frame, {baud} baud")

        started = time.monotonic()
        frames, resends = _transfer(link, image, chunk, t, progress)
        elapsed = time.monotonic() - started

        if on_end_sent is not None:
            on_end_sent()  # before the write: from here on the device may have the command
        link.send("ota_end")
        state = "ended"

        def ok_or_error(event: dict[str, Any]) -> bool:
            if event.get("evt") == "ota_error":
                raise _DeviceGaveUp(f"device rejected the image: {event.get('reason', '?')} (it keeps the current firmware)", event.get("reason"))
            return event.get("evt") == "ota_ok"

        warnings: list[str] = []
        if link.wait(ok_or_error, t.end_s) is None:
            warnings.append(f"no ota_ok within {t.end_s:g} s; waiting for the hello anyway")
            log(warnings[-1])
        link.set_baud(options.base_baud)  # no drain: the hello may already be queued, banner junk is ignored anyway

        def hello_or_error(event: dict[str, Any]) -> bool:
            if event.get("evt") == "ota_error":  # an error sent after the drop back to 115200
                raise _DeviceGaveUp(f"device rejected the image: {event.get('reason', '?')} (it keeps the current firmware)", event.get("reason"))
            return event.get("evt") == "hello"

        hello = link.wait(hello_or_error, t.hello_s)
        if hello is None:
            raise OtaError(
                f"no hello within {t.hello_s:g} s after the transfer; the ESP32 rolls back to the previous firmware "
                "unless it is confirmed within 30 s of boot"
            )
        if hello.get("sha256") != sha:
            raise OtaError(
                f"hello reports sha256 {hello.get('sha256')!r}, the image sent is {sha}; not confirming: "
                "the ESP32 will roll back to the previous firmware within 30 s"
            )
        confirmed = False
        if options.confirm:
            confirm(link, t)
            confirmed = True
            log("image confirmed")
        else:
            warnings.append("not confirmed (--no-confirm): the ESP32 rolls back to the previous firmware within 30 s of boot")
            log(warnings[-1])
        done = True
        return OtaResult(hello=hello, confirmed=confirmed, size=size, sha256=sha, baud=baud, chunk=chunk, frames=frames,
                         resends=resends, seconds=elapsed, warnings=warnings)
    except _DeviceGaveUp as exc:
        device_gave_up = True
        raise OtaError(str(exc), exc.reason) from None
    finally:
        if not done:
            _cleanup(link, state, device_gave_up, options, t, recover, log)
        else:
            link.set_baud(options.base_baud)


class _DeviceGaveUp(Exception):
    """The device sent ota_error: it left the OTA by itself."""

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


def _validate_ready(ready: dict[str, Any], options: OtaOptions) -> tuple[int, int]:
    baud, chunk = ready.get("baud"), ready.get("chunk")
    if not isinstance(baud, int) or isinstance(baud, bool) or baud not in protocol.OTA_BAUDS or baud > options.baud:
        raise OtaError(f"ota_ready: baud {baud!r} is not an allowed value <= {options.baud}")
    if not isinstance(chunk, int) or isinstance(chunk, bool) or not protocol.CHUNK_MIN <= chunk <= options.chunk:
        raise OtaError(f"ota_ready: chunk {chunk!r} is not in {protocol.CHUNK_MIN}..{options.chunk}")
    return baud, chunk


def _transfer(link: Link, image: bytes, chunk: int, t: Timeouts, progress: Progress) -> tuple[int, int]:
    size = len(image)
    started = time.monotonic()
    frames = resends = 0
    for seq, offset in enumerate(range(0, size, chunk)):
        frame = protocol.build_frame(seq, image[offset : offset + chunk])
        resends += _send_frame(link, seq, frame, t)
        frames += 1
        sent = min(offset + chunk, size)
        progress(sent, size, sent / max(time.monotonic() - started, 1e-9))
    return frames, resends


def _send_frame(link: Link, seq: int, frame: bytes, t: Timeouts) -> int:
    """Send one frame until it is ACKed; returns the number of resends. `max_tries` failed tries abort the transfer."""

    def verdict(event: dict[str, Any]) -> bool:
        name = event.get("evt")
        if name == "ota_error":
            raise _DeviceGaveUp(f"device aborted the transfer at seq {seq}: {event.get('reason', '?')}", event.get("reason"))
        return name in ("ota_ack", "ota_nak") and event.get("seq") == seq  # anything for another seq is stale

    for attempt in range(1, t.max_tries + 1):
        link.write(frame)
        event = link.wait(verdict, t.ack_s)
        if event is not None and event["evt"] == "ota_ack":
            return attempt - 1
        # NAK (crc / seq / write) or timeout: failed try, send the same frame again
    raise OtaError(f"seq {seq}: no ACK after {t.max_tries} tries")


def confirm(link: Link, t: Timeouts) -> None:
    """Send `ota_confirm` and wait for `ota_confirmed`; OtaError when nothing answers. Harmless if nothing is pending."""

    def accept(event: dict[str, Any]) -> bool:
        return event.get("evt") == "ota_confirmed"

    if link.request("ota_confirm", accept, tries=t.confirm_tries, try_s=t.confirm_s) is None:
        raise OtaError(
            f"no ota_confirmed after {t.confirm_tries} tries; the image is not confirmed and the ESP32 rolls back "
            "to the previous firmware within 30 s of boot"
        )


def _cleanup(link: Link, state: str, device_gave_up: bool, options: OtaOptions, t: Timeouts,
             recover: Callable[[], None] | None, log: Log) -> None:
    """Leave the line and the device in a known state after a failure. Never raises."""
    try:
        if state == "begun" and not device_gave_up:
            time.sleep(t.parser_reset_s)  # let the device parser drop a half-received frame before the abort line
            for _ in range(t.abort_tries):
                link.send("ota_abort")
                if link.wait(lambda e: e.get("evt") in ("ota_aborted", "ota_error"), t.abort_reply_s) is not None:
                    break
        link.set_baud(options.base_baud)
        if state in ("begun",):
            link.drain()
            if not link.alive(t):
                log(f"no answer at {options.base_baud} baud within {t.alive_s:g} s after the abort")
                if recover is not None:
                    recover()
    except Exception as exc:  # the original error is what the user needs to see
        log(f"cleanup after the failed update raised {type(exc).__name__}: {exc}")
        try:
            link.set_baud(options.base_baud)
        except Exception:
            pass
