"""Device-side simulator of the ESP32 UART contract v1 (docs/contracts/esp32_uart_protocol.md) behind a pty.

    fake = FakeEsp32(Mode(drop_ack_once_seq=2))
    fake.start()                    # fake.port is the pty slave path: open it with pyserial like a real UART
    ...
    fake.stop()                     # re-raises anything the device thread hit

The device side is written independently of swarm.esp32 (own frame parser, own CRC call) so that a bug in the host
code is not mirrored here. It also watches the line speed the host sets on the pty (termios) and treats data sent at
the wrong speed as garbage, in both directions, like a real UART: a host that forgets to switch baud, or to switch
back, simply does not get through. Timing is scaled down through `Mode` (gap, silence, confirm deadline).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import select
import struct
import termios
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

BAUD_CONSTANTS = {getattr(termios, f"B{b}"): b for b in (9600, 38400, 57600, 115200, 230400, 460800, 921600)}
ALLOWED_BAUDS = (115200, 230400, 460800, 921600)
ID_PATTERN = re.compile(r"^[A-Z0-9_]{1,16}$")


@dataclass
class Mode:
    # --- frame level (seq numbers count from 0)
    drop_ack_once_seq: int | None = None  # the frame is written, the first ACK is lost (the resend gets an ACK, no second write)
    drop_ack_always_seq: int | None = None  # the frame is written, no ACK is ever sent for it
    crc_nak_once_seq: int | None = None  # first try is answered with nak crc, not written
    seq_nak_once_seq: int | None = None  # first try is answered with nak seq, not written
    stale_ack_once_seq: int | None = None  # first try: not written, only an ACK for seq-1 is sent
    stall_from_seq: int | None = None  # the parser hangs mid-frame at this seq until the 200 ms gap rule resets it
    error_at_seq: int | None = None  # ota_error write at this seq; the device leaves the OTA
    # --- ota_begin / ota_end
    busy: bool = False  # ota_begin -> ota_error busy
    ready_baud: int | None = None  # force the baud in ota_ready (115200 = no switch; an odd value tests validation)
    ready_chunk: int | None = None
    max_baud: int = 921600  # the highest allowed baud the device grants
    max_chunk: int = 4096
    sha_mismatch_at_end: bool = False  # ota_error sha256 at ota_end (corrupted image)
    no_ota_ok: bool = False  # reboots, but the ota_ok line is lost
    # --- after the reboot
    no_hello: bool = False
    hello_sha: str | None = None  # wrong sha in hello
    hello_noise: bool = False  # ROM banner junk, the last line without newline, glued in front of the hello
    reboot_delay_s: float = 0.05
    confirm_deadline_s: float = 30.0  # rollback if not confirmed in time (scaled in tests)
    drop_confirmed_once: bool = False
    # --- general
    silent: bool = False  # never answers
    silent_info_count: int = 0  # ignores the first N info commands (still booting)
    reset_on_open_s: float | None = None  # USB board (CH340 DTR/RTS): every host open of the port resets the ESP32: all input is
    #                                      ignored for this long (boot, ~0.2 s on the real board), then `hello` (reset "ext");
    #                                      an unconfirmed image is rolled back by that reset
    info_sha_empty: bool = False  # an image flashed over USB: sha256 "" until the first OTA
    noise: bool = False  # junk lines, a non-object JSON line and an over-long line before every reply
    gap_s: float = 0.2  # inter-byte gap that resets the frame parser (contract: 200 ms)
    ota_silence_s: float = 10.0  # the device aborts an OTA by itself after this much silence
    on_frame: Callable[[int], None] | None = None  # called after frame `seq` was processed (e.g. to raise a signal)


@dataclass
class _Ota:
    size: int
    sha: str
    chunk: int
    baud: int
    hasher: Any = field(default_factory=hashlib.sha256)
    received: bytearray = field(default_factory=bytearray)
    next_seq: int = 0
    last_rx: float = field(default_factory=time.monotonic)


def fw_label(image: bytes) -> str:
    """Images that start with b'FW:<name>\\n' carry their version; others get a label from the hash."""
    if image.startswith(b"FW:"):
        return image[3:].split(b"\n", 1)[0].decode()
    return "fw-" + hashlib.sha256(image).hexdigest()[:8]


class FakeEsp32:
    def __init__(self, mode: Mode | None = None, *, fw: str = "1.0.0", mac: str = "24:6F:28:AA:BB:CC",
                 drone_id: str = "", initial_image: bytes = b"FW:1.0.0\ninitial") -> None:
        self.mode = mode or Mode()
        self.mac = mac
        self.id = drone_id
        self.fw = fw
        self.sha = hashlib.sha256(initial_image).hexdigest()
        self.partition = "ota_0"
        self.pending = False
        self._previous: tuple[str, str, str] | None = None  # (fw, sha, partition) to roll back to
        self.boot_t = time.monotonic()
        self.deadline: float | None = None
        # what the tests look at
        self.commands: list[dict[str, Any]] = []
        self.events: list[str] = []  # "ota_begin", "ota_end", "abort", "rollback", "confirm", ...
        self.frames: list[tuple[int, str]] = []  # (seq, "written" | "dup" | "crc" | "seq" | "dropped-ack" ...)
        self.flashed: bytes | None = None
        self.rx_bauds: set[int] = set()
        self.mismatch = 0
        self.errors: list[BaseException] = []
        # internals
        self.dev_baud = 115200
        self.ota: _Ota | None = None
        self._once: set[tuple[str, int]] = set()
        self._info_seen = 0
        self._slave_closed = True  # no process has the pty slave open (yet): a hangup shows up as EIO on the master
        self._ignore_until = 0.0
        self._scheduled: list[tuple[float, Callable[[], None]]] = []
        self._parser = _Parser(self)
        self._master, slave = os.openpty()
        self.port = os.ttyname(slave)
        os.close(slave)  # the pty stays usable while the master is open, and no process but the host holds the slave
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="fake-esp32", daemon=True)

    # ---- lifecycle ----------------------------------------------------------------------------------------------

    def start(self) -> FakeEsp32:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        os.close(self._master)
        if self.errors:
            raise self.errors[0]

    def __enter__(self) -> FakeEsp32:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    # ---- line speed -----------------------------------------------------------------------------------------------

    def host_baud(self) -> int:
        """The speed the host configured on the pty right now (0 if it is not a known one)."""
        attrs = termios.tcgetattr(self._master)
        return BAUD_CONSTANTS.get(attrs[5], 0)

    # ---- device loop ------------------------------------------------------------------------------------------------

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self._tick()
                try:
                    ready, _, _ = select.select([self._master], [], [], 0.003)
                    data = os.read(self._master, 8192) if ready else b""
                except OSError:  # EIO while no process has the slave open
                    self._slave_closed = True
                    time.sleep(0.002)
                    continue
                if ready and not data:
                    self._slave_closed = True
                    time.sleep(0.002)  # hangup: slave not open (yet / any more)
                    continue
                if self._slave_closed:  # first look after a hangup that finds the slave open: the host just opened the port
                    self._slave_closed = False
                    self._host_opened()
                if not data:
                    continue
                if time.monotonic() < self._ignore_until:
                    continue  # the ESP32 is booting after the reset the open caused: it hears nothing
                if self.host_baud() != self.dev_baud:
                    self.mismatch += 1  # received at the wrong speed: garbage
                    continue
                self.rx_bauds.add(self.dev_baud)
                if self.mode.silent:
                    continue
                self._parser.feed(data, time.monotonic())
        except BaseException as exc:  # reported by stop()
            self.errors.append(exc)

    def _host_opened(self) -> None:
        if self.mode.reset_on_open_s is None:
            return
        self._ignore_until = time.monotonic() + self.mode.reset_on_open_s
        self._parser.state, self._parser.buf = "hunt", bytearray()  # whatever was half received is gone
        self.ota = None
        self._schedule(self.mode.reset_on_open_s, self._boot_after_reset)

    def _boot_after_reset(self) -> None:
        if self.pending:  # the bootloader rolls back any reset of an unconfirmed image
            self.events.append("rollback")
            if self._previous is not None:
                self.fw, self.sha, self.partition = self._previous
            self.pending = False
            self.deadline = None
            self._previous = None
        self.events.append("reset-on-open")
        self._boot("ext")

    def _tick(self) -> None:
        now = time.monotonic()
        due = [item for item in self._scheduled if item[0] <= now]
        for item in due:
            self._scheduled.remove(item)
            item[1]()
        if self.ota is not None and now - self.ota.last_rx > self.mode.ota_silence_s:
            self.events.append("ota_timeout")
            self._leave_ota()
            self._send({"evt": "ota_error", "reason": "timeout"})
        if self.deadline is not None and now > self.deadline and self.pending:
            self._rollback()

    # ---- output -------------------------------------------------------------------------------------------------------

    def _write(self, data: bytes) -> None:
        if self.host_baud() != self.dev_baud:
            data = bytes(b ^ 0xFF for b in data)  # what a host at the wrong speed would see
        try:
            os.write(self._master, data)
        except OSError:
            pass

    def _send(self, obj: dict[str, Any]) -> None:
        if self.mode.silent:
            return
        if self.mode.noise:
            self._write(b"E (321) boot: not json at all\r\n[1, 2, 3]\n" + b'{"evt":"junk","pad":"' + b"x" * 600 + b'"}\n')
        self._write(json.dumps(obj, separators=(",", ":")).encode() + b"\r\n")  # the firmware may send CRLF

    def _device_fields(self, with_uptime: bool) -> dict[str, Any]:
        fields: dict[str, Any] = {"proto": 1, "fw": self.fw, "sha256": "" if (self.mode.info_sha_empty and self.flashed is None) else self.sha, "id": self.id,
                                  "mac": self.mac, "partition": self.partition, "ota_pending": self.pending}
        if with_uptime:
            fields["uptime_ms"] = int((time.monotonic() - self.boot_t) * 1000)
        return fields

    # ---- commands -------------------------------------------------------------------------------------------------------

    def on_line(self, line: bytes) -> None:
        try:
            cmd = json.loads(line)
        except ValueError:
            cmd = None
        if not isinstance(cmd, dict) or "cmd" not in cmd:
            self._send({"evt": "error", "reason": "bad_json"})
            return
        self.commands.append(cmd)
        name = cmd["cmd"]
        handler = getattr(self, f"cmd_{name}", None)
        if handler is None:
            self._send({"evt": "error", "reason": "unknown_cmd", "cmd": name})
        else:
            handler(cmd)

    def cmd_info(self, _cmd: dict[str, Any]) -> None:
        self._info_seen += 1
        if self._info_seen <= self.mode.silent_info_count:
            return
        self._send({"evt": "info", **self._device_fields(True)})

    def cmd_ping(self, _cmd: dict[str, Any]) -> None:
        self._send({"evt": "pong", "uptime_ms": int((time.monotonic() - self.boot_t) * 1000)})

    def cmd_set_id(self, cmd: dict[str, Any]) -> None:
        value = cmd.get("id")
        if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
            self._send({"evt": "error", "reason": "bad_arg", "cmd": "set_id", "field": "id"})
            return
        self.id = value
        self._send({"evt": "id", "id": value})

    def cmd_reboot(self, _cmd: dict[str, Any]) -> None:
        self._send({"evt": "rebooting"})
        self._schedule(self.mode.reboot_delay_s, lambda: self._boot("sw"))

    def cmd_ota_begin(self, cmd: dict[str, Any]) -> None:
        m = self.mode
        if self.ota is not None or m.busy:
            self._send({"evt": "ota_error", "reason": "busy"})
            return
        if self.pending:  # Track C firmware: the running image is not confirmed yet
            self._send({"evt": "ota_error", "reason": "begin"})
            return
        size, sha, baud, chunk = cmd.get("size"), cmd.get("sha256"), cmd.get("baud"), cmd.get("chunk")
        if not (isinstance(size, int) and size >= 1 and isinstance(sha, str) and isinstance(baud, int) and isinstance(chunk, int)):
            self._send({"evt": "ota_error", "reason": "begin"})
            return
        grant_baud = max([b for b in ALLOWED_BAUDS if b <= min(baud, m.max_baud)] or [115200])
        grant_chunk = min(chunk, m.max_chunk)
        if m.ready_baud is not None:
            grant_baud = m.ready_baud
        if m.ready_chunk is not None:
            grant_chunk = m.ready_chunk
        self.events.append("ota_begin")
        self.ota = _Ota(size=size, sha=sha, chunk=grant_chunk, baud=grant_baud)
        self._send({"evt": "ota_ready", "baud": grant_baud, "chunk": grant_chunk})
        self.dev_baud = grant_baud if grant_baud in BAUD_CONSTANTS.values() else self.dev_baud  # switch after the reply went out

    def cmd_ota_end(self, _cmd: dict[str, Any]) -> None:
        o = self.ota
        if o is None:
            self._send({"evt": "ota_error", "reason": "begin"})
            return
        self.events.append("ota_end")
        if len(o.received) != o.size:
            reason = "size"
        elif self.mode.sha_mismatch_at_end or o.hasher.hexdigest() != o.sha:
            reason = "sha256"
        else:
            reason = ""
        if reason:
            self._send({"evt": "ota_error", "reason": reason})  # at the transfer baud, then back to 115200
            self._leave_ota()
            return
        image = bytes(o.received)
        self.ota = None
        if not self.mode.no_ota_ok:
            self._send({"evt": "ota_ok"})
        self._schedule(self.mode.reboot_delay_s, lambda: self._boot("sw", new_image=image))

    def cmd_ota_abort(self, _cmd: dict[str, Any]) -> None:
        self.events.append("abort")
        self._send({"evt": "ota_aborted"})
        self._leave_ota()

    def cmd_ota_confirm(self, _cmd: dict[str, Any]) -> None:
        self.events.append("confirm")
        if self.mode.drop_confirmed_once and ("confirm", 0) not in self._once:
            self._once.add(("confirm", 0))
            return
        if self.pending:
            self.pending = False
            self.deadline = None
            self._previous = None
        self._send({"evt": "ota_confirmed"})

    # ---- OTA frames ---------------------------------------------------------------------------------------------------

    def on_frame(self, seq: int, data: bytes, crc_ok: bool) -> None:
        o, m = self.ota, self.mode
        if o is None:
            return
        o.last_rx = time.monotonic()
        if not crc_ok:
            self.frames.append((seq, "crc"))
            self._send({"evt": "ota_nak", "seq": seq, "reason": "crc"})
            return
        if m.stall_from_seq is not None and seq >= m.stall_from_seq:
            self.frames.append((seq, "stalled"))
            self._parser.stall()
            return

        def first(kind: str, wanted: int | None) -> bool:
            if wanted == seq and (kind, seq) not in self._once:
                self._once.add((kind, seq))
                return True
            return False

        if first("crc", m.crc_nak_once_seq):
            self.frames.append((seq, "crc-injected"))
            self._send({"evt": "ota_nak", "seq": seq, "reason": "crc"})
        elif first("seq", m.seq_nak_once_seq):
            self.frames.append((seq, "seq-injected"))
            self._send({"evt": "ota_nak", "seq": seq, "reason": "seq", "expect": o.next_seq})
        elif first("stale", m.stale_ack_once_seq):
            self.frames.append((seq, "stale-ack"))
            self._send({"evt": "ota_ack", "seq": seq - 1})
        elif m.error_at_seq == seq:
            self.frames.append((seq, "write-error"))
            self._send({"evt": "ota_error", "reason": "write"})
            self._leave_ota()
        elif seq == o.next_seq:
            o.received += data
            o.hasher.update(data)
            o.next_seq += 1
            if m.drop_ack_always_seq == seq or first("ack", m.drop_ack_once_seq):
                self.frames.append((seq, "written-ack-dropped"))
            else:
                self.frames.append((seq, "written"))
                self._send({"evt": "ota_ack", "seq": seq})
        elif seq == o.next_seq - 1:
            self.frames.append((seq, "dup"))
            if m.drop_ack_always_seq != seq:
                self._send({"evt": "ota_ack", "seq": seq})
        else:
            self.frames.append((seq, "seq"))
            self._send({"evt": "ota_nak", "seq": seq, "reason": "seq", "expect": o.next_seq})
        if m.on_frame is not None:
            m.on_frame(seq)

    def _leave_ota(self) -> None:
        self.ota = None
        self.dev_baud = 115200

    # ---- reboot / rollback -------------------------------------------------------------------------------------------------

    def _schedule(self, delay: float, fn: Callable[[], None]) -> None:
        self._scheduled.append((time.monotonic() + delay, fn))

    def _boot(self, reason: str, new_image: bytes | None = None) -> None:
        self.dev_baud = 115200
        self.ota = None
        self.boot_t = time.monotonic()
        if new_image is not None:
            self._previous = (self.fw, self.sha, self.partition)
            self.flashed = new_image
            self.fw = fw_label(new_image)
            self.sha = hashlib.sha256(new_image).hexdigest()
            self.partition = "ota_1" if self.partition == "ota_0" else "ota_0"
            self.pending = True
            self.deadline = time.monotonic() + self.mode.confirm_deadline_s
        m = self.mode
        if m.no_hello:
            return
        if m.hello_noise:
            # ROM banner read at the wrong speed: garbage, the last line unterminated
            self._write(b"ets Jun  8 2016 00:22:57\r\n\r\nrst:0x1 (POWERON_RESET),boot:0x13\r\n\xfc\x00\xe6\xfe\x80junk-without-newline")
        fields = self._device_fields(False)
        if m.hello_sha is not None:
            fields["sha256"] = m.hello_sha
        self._send({"evt": "hello", **fields, "reset": reason})

    def _rollback(self) -> None:
        self.events.append("rollback")
        self.deadline = None
        if self._previous is not None:
            self.fw, self.sha, self.partition = self._previous
        self.pending = False
        self._previous = None
        self._boot("sw")


class _Parser:
    """Contract 5.3 device parser: JSON lines and 0xA5 frames, a 200 ms inter-byte gap resets a half-received frame."""

    def __init__(self, dev: FakeEsp32) -> None:
        self.dev = dev
        self.state = "hunt"  # hunt | line | frame | stall
        self.buf = bytearray()
        self.last = 0.0

    def stall(self) -> None:
        self.state = "stall"
        self.buf.clear()

    def feed(self, data: bytes, now: float) -> None:
        if self.state != "hunt" and now - self.last > self.dev.mode.gap_s:
            self.state, self.buf = "hunt", bytearray()
        self.last = now
        for byte in data:
            self._byte(byte)

    def _byte(self, byte: int) -> None:
        if self.state == "stall":
            return
        if self.state == "line":
            if byte == 0x0A:
                line, self.buf, self.state = bytes(self.buf), bytearray(), "hunt"
                self.dev.on_line(line)
            elif len(self.buf) >= 511:
                self.buf, self.state = bytearray(), "hunt"
                self.dev._send({"evt": "error", "reason": "bad_line"})
            else:
                self.buf.append(byte)
            return
        if self.state == "frame":
            self.buf.append(byte)
            self._frame_progress()
            return
        # hunt
        if byte == 0xA5 and self.dev.ota is not None:
            self.state, self.buf = "frame", bytearray([byte])
        elif byte == ord("{"):
            self.state, self.buf = "line", bytearray([byte])

    def _frame_progress(self) -> None:
        buf, o = self.buf, self.dev.ota
        if o is None:
            self.state, self.buf = "hunt", bytearray()
            return
        if len(buf) < 7:
            return
        seq, length = struct.unpack("<IH", bytes(buf[1:7]))
        if length == 0 or length > o.chunk:  # invalid header: drop the 0xA5 and hunt again in what followed it
            rest = bytes(buf[1:])
            self.state, self.buf = "hunt", bytearray()
            for byte in rest:
                self._byte(byte)
            return
        if len(buf) < 7 + length + 4:
            return
        body = bytes(buf[1 : 7 + length])
        (crc,) = struct.unpack("<I", bytes(buf[7 + length : 11 + length]))
        self.state, self.buf = "hunt", bytearray()
        self.dev.on_frame(seq, bytes(buf[7 : 7 + length]), crc == zlib.crc32(body) & 0xFFFFFFFF)


# ---- helpers shared by the tests --------------------------------------------------------------------------------------

def _shared():
    import pytest

    from swarm.esp32.protocol import Timeouts

    fast = Timeouts(info_try_s=0.15, info_tries=3, set_id_s=0.3, ready_s=0.4, switch_delay_s=0.02, ack_s=0.12, max_tries=5,
                    parser_reset_s=0.08, abort_reply_s=0.15, abort_tries=2, alive_s=0.3, alive_try_s=0.1, end_s=0.5,
                    hello_s=0.6, confirm_s=0.15, confirm_tries=3, hello_after_reset_s=0.6)

    @pytest.fixture
    def fake_device():
        """Factory: fake_device(Mode(...), **kwargs) -> started FakeEsp32; all are stopped (and their thread errors raised) at teardown."""
        started: list[FakeEsp32] = []

        def make(mode: Mode | None = None, **kwargs: Any) -> FakeEsp32:
            fake = FakeEsp32(mode, **kwargs).start()
            started.append(fake)
            return fake

        yield make
        for fake in started:
            fake.stop()

    return fast, fake_device


FAST, fake_device = _shared()


def make_image(size: int = 5000, version: str = "2.0.0") -> bytes:
    """A fake firmware image that carries its version (`fw_label`)."""
    head = f"FW:{version}\n".encode()
    return head + bytes((i * 7 + 3) % 251 for i in range(size - len(head)))
