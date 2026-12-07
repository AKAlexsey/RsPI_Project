"""Device-side simulator of the ESP32 UART contract v1 and v2 (docs/contracts/esp32_uart_protocol.md) behind a pty.

    fake = FakeEsp32(Mode(drop_ack_once_seq=2))
    fake.start()                    # fake.port is the pty slave path: open it with pyserial like a real UART
    ...
    fake.stop()                     # re-raises anything the device thread hit

The device side is written independently of swarm.esp32 (own frame parser, own CRC call) so that a bug in the host
code is not mirrored here. It also watches the line speed the host sets on the pty (termios) and treats data sent at
the wrong speed as garbage, in both directions, like a real UART: a host that forgets to switch baud, or to switch
back, simply does not get through. Timing is scaled down through `Mode` (gap, silence, confirm deadline).

**v2 (mesh, §8, §11):** `FakeEsp32(mesh=True)` reports `proto` 2 and `caps` `["ota","mesh"]` and answers `mesh_config`, `send`,
`set_state`, `peers` (numbered parts, `rid` echoed) and `status`. It keeps a peer table (`add_peer`, `join_peer`, `lose_peer`; two
fake peers with `peers=("DRONE_2", "DRONE_3")`) and pushes unsolicited events from the test thread through `emit_rx` (with `to`),
`emit_peer_state`, `emit_dup_id`, `emit` and the 5 s `status` (`Mode.status_every_s`). Failure modes live in `Mode`: `sent_fail`,
`no_sent`, `sent_delay_s`, `peers_drop_part`, `peers_dup_part`, `reject_mesh_config`, `stray_peer_state_at_ota_begin`; the
`uart_drops` counter is an attribute. A mesh command during an OTA answers `error` `busy`; `reset()` is an unsolicited `hello`
that also forgets the mesh state, as the firmware does (`mesh_config` is not stored). `proto=2, caps=["ota"]` is a firmware whose
radio failed (mesh commands answer `busy`); the default (`proto` 1, no mesh) answers them `unknown_cmd`, like a v1 firmware.

**UWB (track E: U5, docs/contracts/uwb_ranging.md §5-§6):** `FakeEsp32(mesh=True, uwb=...)`. `absent` (the default) is today's firmware, byte for
byte: no "uwb" cap, no `status.uwb`, `uwb_config` answers `unknown_cmd`. `present`: the cap is there, `uwb_config` is validated against
§5 and answered with the effective values (`uwb_cfg`), `status` carries the `uwb` object and `ranges` goes out at `report_hz` for
`uwb_peers` (distances in `uwb_distances`). `late`: no cap at first; `uwb_late_after_s` after every boot the module is read, "uwb" joins
`caps` and a `status` with `uwb.state` "ready" is sent. `no_uwb`: the cap is there but `uwb_config` answers `error` `no_uwb`.
`silent`: the cap is there and `uwb_config` is never answered. `uwb_config` is not stored: a reset forgets it.
Tests read `commands`, `raw_lines` (the bytes of every line the host sent), `sends`, `states` and `mesh_cfg`.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import queue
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
MESH_CMDS = ("mesh_config", "send", "set_state", "peers", "status")
UWB_CMDS = ("uwb_config", "uwb_status")
MAX_DATA_BYTES = 180
MESH_DEFAULTS = {"channel": 1, "tx_power_dbm": 8, "state_hz": 5, "state_max_age_ms": 500, "peer_timeout_ms": 3000, "announce_ms": 1000}
MESH_RANGES = {"channel": (1, 13), "tx_power_dbm": (2, 20), "state_hz": (1, 10), "state_max_age_ms": (100, 5000),
               "peer_timeout_ms": (1000, 10000), "announce_ms": (200, 5000)}
UWB_MODES = ("absent", "present", "late", "no_uwb", "silent")
UWB_DEFAULTS: dict[str, Any] = {"enable": True, "channel": 9, "slot_ms": 10, "guard_ms": 2, "sched_ms": 1000, "reply_delay_us": 1500,
                                "ant_delay": 16385, "filter_n": 5, "gate_m": 1.0, "max_range_m": 60, "report_hz": 5}
UWB_RANGES = {"slot_ms": (5, 50), "guard_ms": (1, 10), "sched_ms": (200, 5000), "reply_delay_us": (500, 5000), "ant_delay": (15000, 17500),
              "filter_n": (1, 15), "gate_m": (0.1, 10), "max_range_m": (5, 60), "report_hz": (1, 5)}
# The radio driver quantises the TX power (contract §8.1, ESP-IDF 5.5.3): the requested dBm -> the effective whole dBm.
TX_POWER_EFFECTIVE = {2: 0, 3: 0, 8: 7, 16: 15, 19: 18, 20: 18}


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
    # --- v2 mesh (only with FakeEsp32(mesh=True) or proto=2)
    status_every_s: float | None = None  # unsolicited `status` event period (the firmware: 5 s)
    sent_delay_s: float = 0.0  # the `sent` line comes this long after `send`
    sent_fail: str | None = None  # every `send` ends `ok:false` with this reason ("tx_fail", "queue_full", ...)
    no_sent: bool = False  # `send` is accepted but no `sent` line ever comes
    peers_per_line: int = 4  # entries per `peers` line (a 512-byte line holds about 4)
    peers_drop_part: int | None = None  # the first `peers` reply loses this part
    peers_dup_part: int | None = None  # the first `peers` reply sends this part twice
    reject_mesh_config: str | None = None  # `mesh_config` answers bad_arg with this field (the radio refused)
    stray_peer_state_at_ota_begin: bool = False  # one peer_state line between ota_begin and ota_ready (Track F note)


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
                 drone_id: str = "", initial_image: bytes = b"FW:1.0.0\ninitial", mesh: bool = False, proto: int | None = None,
                 caps: list[str] | None = None, peers: tuple[str, ...] = (), uwb: str = "absent",
                 uwb_peers: tuple[str, ...] = (), uwb_late_after_s: float = 0.4) -> None:
        assert uwb in UWB_MODES, uwb
        self.mode = mode or Mode()
        self.proto = proto if proto is not None else (2 if mesh else 1)
        self.caps = list(caps) if caps is not None else (["ota", "mesh"] if mesh else ["ota"])  # reported from proto 2 on
        if uwb in ("present", "no_uwb", "silent") and "uwb" not in self.caps:
            self.caps.append("uwb")  # DEV_ID read at boot; `late` gets it later (`_uwb_boot`)
        self.uwb = uwb
        self.uwb_late_after_s = uwb_late_after_s
        self.uwb_peers = list(uwb_peers)
        self.uwb_distances: dict[str, float] = {peer: 1.5 + 0.5 * index for index, peer in enumerate(self.uwb_peers)}
        self.uwb_cfg: dict[str, Any] = dict(UWB_DEFAULTS)
        self.uwb_ready = uwb in ("present", "silent")  # the module has been read (state ready/ranging)
        self._next_ranges: float | None = None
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
        # v2 mesh state (the firmware forgets it all in a reset)
        self.raw_lines: list[bytes] = []  # every line the host sent, as bytes
        self.mesh_cfg: dict[str, int] = dict(MESH_DEFAULTS)
        self.peer_table: dict[str, dict[str, Any]] = {}  # id -> {mac, rssi, state, seen (monotonic)}
        self.sends: list[dict[str, Any]] = []  # accepted `send`s: seq, to, data
        self.states: list[tuple[float, dict[str, Any]]] = []  # (monotonic time, data) of every `set_state`
        self.uart_drops = 0
        self.tx_ok = self.tx_fail = self.rx_count = 0
        self._sent_seq = 0
        self._rx_seq = 0
        self._outbox: queue.SimpleQueue[Any] = queue.SimpleQueue()  # events and calls posted by the test thread, run by the device thread
        self._next_status: float | None = None
        # internals
        self.dev_baud = 115200
        self.ota: _Ota | None = None
        self._once: set[tuple[str, int]] = set()
        self._info_seen = 0
        self._slave_closed = True  # no process has the pty slave open (yet): a hangup shows up as EIO on the master
        self._ignore_until = 0.0
        self._scheduled: list[tuple[float, Callable[[], None]]] = []
        self._parser = _Parser(self)
        if uwb == "late":
            self._schedule(uwb_late_after_s, self._uwb_read)
        for index, peer_id in enumerate(peers):
            self.add_peer(peer_id, mac=f"24:6F:28:00:00:{index + 2:02X}")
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
        self._mesh_tick(now)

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
        fields: dict[str, Any] = {"proto": self.proto, "fw": self.fw, "sha256": "" if (self.mode.info_sha_empty and self.flashed is None) else self.sha, "id": self.id,
                                  "mac": self.mac, "partition": self.partition, "ota_pending": self.pending}
        if self.proto >= 2:
            fields["caps"] = list(self.caps)
        if with_uptime:
            fields["uptime_ms"] = int((time.monotonic() - self.boot_t) * 1000)
        return fields

    def _reply(self, cmd: dict[str, Any], obj: dict[str, Any]) -> None:
        """A direct reply: the ESP32 copies the request's `rid` (contract §2)."""
        if "rid" in cmd:
            obj = {**obj, "rid": cmd["rid"]}
        self._send(obj)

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
        self.raw_lines.append(bytes(line))
        name = cmd["cmd"]
        handler = getattr(self, f"cmd_{name}", None)
        if name in UWB_CMDS and self.uwb == "absent":
            handler = None  # firmware from before UWB: the command is unknown
        if name in MESH_CMDS:
            if self.proto < 2:
                handler = None  # a v1 firmware does not know the mesh commands
            elif self.ota is not None or "mesh" not in self.caps:
                self._reply(cmd, {"evt": "error", "reason": "busy", "cmd": name})  # mesh paused (OTA) or no radio
                return
        if handler is None:
            self._send({"evt": "error", "reason": "unknown_cmd", "cmd": name})
        else:
            handler(cmd)

    def cmd_info(self, _cmd: dict[str, Any]) -> None:
        self._info_seen += 1
        if self._info_seen <= self.mode.silent_info_count:
            return
        self._reply(_cmd, {"evt": "info", **self._device_fields(True)})

    def cmd_ping(self, cmd: dict[str, Any]) -> None:
        self._reply(cmd, {"evt": "pong", "uptime_ms": int((time.monotonic() - self.boot_t) * 1000)})

    def cmd_set_id(self, cmd: dict[str, Any]) -> None:
        value = cmd.get("id")
        if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
            self._send({"evt": "error", "reason": "bad_arg", "cmd": "set_id", "field": "id"})
            return
        self.id = value
        self._reply(cmd, {"evt": "id", "id": value})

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
        if m.stray_peer_state_at_ota_begin and self.proto >= 2:  # a line the ESP32 had already started writing
            self._send({"evt": "peer_state", "from": "DRONE_9", "mac": "24:6F:28:00:00:09", "rssi": -60, "age_ms": 5, "data": {"sv": 1}})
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

    # ---- v2 mesh (contract §8) ------------------------------------------------------------------------------------------------

    @staticmethod
    def _size(data: Any) -> int:
        return len(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    def _error(self, cmd: dict[str, Any], reason: str, field: str | None = None) -> None:
        obj: dict[str, Any] = {"evt": "error", "reason": reason, "cmd": cmd["cmd"]}
        if field is not None:
            obj["field"] = field
        self._reply(cmd, obj)

    def cmd_mesh_config(self, cmd: dict[str, Any]) -> None:
        new = dict(self.mesh_cfg)
        for name, (low, high) in MESH_RANGES.items():
            if name in cmd:
                value = cmd[name]
                if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                    self._error(cmd, "bad_arg", name)
                    return
                new[name] = value
        if new["peer_timeout_ms"] < 2 * new["announce_ms"]:
            self._error(cmd, "bad_arg", "peer_timeout_ms")
            return
        if self.mode.reject_mesh_config is not None:
            self._error(cmd, "bad_arg", self.mode.reject_mesh_config)
            return
        self.mesh_cfg = new
        self._reply(cmd, {"evt": "mesh_config", **self._effective_cfg()})

    def _effective_cfg(self) -> dict[str, int]:
        cfg = dict(self.mesh_cfg)
        cfg["tx_power_dbm"] = TX_POWER_EFFECTIVE.get(cfg["tx_power_dbm"], cfg["tx_power_dbm"])
        return cfg

    def cmd_send(self, cmd: dict[str, Any]) -> None:
        if not self.id:
            self._error(cmd, "bad_arg", "id")
            return
        to, data = cmd.get("to"), cmd.get("data")
        if not isinstance(to, str) or not to:
            self._error(cmd, "bad_arg", "to")
            return
        if not isinstance(data, dict):
            self._error(cmd, "bad_arg", "data")
            return
        self._sent_seq = self._sent_seq % 0xFFFF + 1
        seq = self._sent_seq
        if self._size(data) > MAX_DATA_BYTES:
            ok, reason = False, "too_big"
        elif self.mode.sent_fail is not None:
            ok, reason = False, self.mode.sent_fail
        elif to != "*" and self.peer_table.get(to, {}).get("state") != "active":
            ok, reason = False, "no_peer"
        else:
            ok, reason = True, None
        self.sends.append({"seq": seq, "to": to, "data": data})
        if ok:
            self.tx_ok += 1
        else:
            self.tx_fail += 1
        if self.mode.no_sent:
            return
        line = {"evt": "sent", "seq": seq, "ok": ok, "reason": reason}
        if self.mode.sent_delay_s > 0:
            self._schedule(self.mode.sent_delay_s, lambda: self._reply(cmd, line))
        else:
            self._reply(cmd, line)

    def cmd_set_state(self, cmd: dict[str, Any]) -> None:
        if not self.id:
            self._error(cmd, "bad_arg", "id")
        elif not isinstance(cmd.get("data"), dict):
            self._error(cmd, "bad_arg", "data")
        elif self._size(cmd["data"]) > MAX_DATA_BYTES:
            self._error(cmd, "too_big")
        else:
            self.states.append((time.monotonic(), cmd["data"]))  # no reply, by contract

    def cmd_peers(self, cmd: dict[str, Any]) -> None:
        now = time.monotonic()
        table = sorted(self.peer_table.items(), key=lambda item: (item[1]["state"] != "active", -item[1]["seen"]))  # active first, newest first
        entries = [{"id": peer_id, "mac": p["mac"], "rssi": p["rssi"], "last_seen_ms": int((now - p["seen"]) * 1000), "state": p["state"]}
                   for peer_id, p in table]
        size = max(1, self.mode.peers_per_line)
        chunks = [entries[i:i + size] for i in range(0, len(entries), size)] or [[]]
        lines = [{"evt": "peers", "part": index + 1, "parts": len(chunks), "peers": chunk} for index, chunk in enumerate(chunks)]
        first = ("peers", 0) not in self._once
        self._once.add(("peers", 0))
        if first and self.mode.peers_drop_part is not None:
            lines = [line for line in lines if line["part"] != self.mode.peers_drop_part]
        if first and self.mode.peers_dup_part is not None:
            lines = [x for line in lines for x in ([line, line] if line["part"] == self.mode.peers_dup_part else [line])]
        for line in lines:
            self._reply(cmd, line)

    def cmd_status(self, cmd: dict[str, Any]) -> None:
        self._reply(cmd, self._status_event())

    # ---- UWB (only with uwb != "absent") ---------------------------------------------------------------------------------------

    def _uwb_read(self) -> None:
        """`late`: the DEV_ID read succeeded after the hello: the cap appears and `status` says ready."""
        if "uwb" not in self.caps:
            self.caps.append("uwb")
        self.uwb_ready = True
        if self.proto >= 2 and self.ota is None and not self.mode.silent:
            self._send(self._status_event())

    def uwb_object(self) -> dict[str, Any]:
        if self.uwb == "no_uwb":
            state = "absent"
        elif not self.uwb_ready:
            state = "init"
        elif self.uwb_cfg["enable"] and self.uwb_peers:
            state = "ranging"
        else:
            state = "ready"
        return {"state": state, "dev_id": None if state in ("absent", "init") else "0xDECA0302", "participants": 1 + len(self.uwb_peers) if state == "ranging" else 1,
                "ok": 0, "fail": 0, "outlier": 0, "sched_age_ms": 0}

    def cmd_uwb_config(self, cmd: dict[str, Any]) -> None:
        if self.uwb == "silent":
            return
        if self.uwb == "no_uwb" or not self.uwb_ready:
            self._reply(cmd, {"evt": "error", "reason": "no_uwb", "cmd": "uwb_config"})
            return
        if self.ota is not None:
            self._reply(cmd, {"evt": "error", "reason": "busy", "cmd": "uwb_config"})
            return
        new = dict(self.uwb_cfg)
        for name in UWB_DEFAULTS:
            if name not in cmd:
                continue
            value = cmd[name]
            if name == "enable":
                ok = isinstance(value, bool)
            elif name == "channel":
                ok = isinstance(value, int) and not isinstance(value, bool) and value in (5, 9)
            else:
                low, high = UWB_RANGES[name]
                ok = isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high
            if not ok:
                self._error(cmd, "bad_arg", name)
                return
            new[name] = value
        if new["guard_ms"] >= new["slot_ms"] / 2:
            self._error(cmd, "bad_arg", "guard_ms")
            return
        self.uwb_cfg = new
        self._next_ranges = None
        self._reply(cmd, {"evt": "uwb_config", **new})

    def cmd_uwb_status(self, cmd: dict[str, Any]) -> None:
        self._reply(cmd, {"evt": "uwb_status", **self.uwb_object()})

    def uwb_range_entries(self) -> list[dict[str, Any]]:
        return [{"peer": peer, "distance_m": round(self.uwb_distances[peer], 3), "quality": 90, "age_ms": 20} for peer in self.uwb_peers]

    def emit_ranges(self, entries: list[Any]) -> None:
        """An unsolicited `ranges` line with exactly these entries (a test can put bad ones in)."""
        self.emit({"evt": "ranges", "t": int((time.monotonic() - self.boot_t) * 1000), "r": entries})

    def _ranges_tick(self, now: float) -> None:
        if self.uwb == "absent" or not self.uwb_ready or self.uwb == "no_uwb" or not self.uwb_peers or not self.uwb_cfg["enable"]:
            return
        if self.proto < 2 or self.ota is not None:
            return
        if self._next_ranges is None:
            self._next_ranges = now
        if now >= self._next_ranges:
            self._next_ranges = now + 1.0 / self.uwb_cfg["report_hz"]
            self._send({"evt": "ranges", "t": int((now - self.boot_t) * 1000), "r": self.uwb_range_entries()})

    def _status_event(self) -> dict[str, Any]:
        event = self._status_counters()
        if self.uwb != "absent":
            event["uwb"] = self.uwb_object()
        return event

    def _status_counters(self) -> dict[str, Any]:
        cfg = self._effective_cfg()
        return {"evt": "status", "peers": sum(1 for p in self.peer_table.values() if p["state"] == "active"), "tx_ok": self.tx_ok,
                "tx_fail": self.tx_fail, "rx": self.rx_count, "uart_drops": self.uart_drops, "state_stale": 0, "channel": cfg["channel"],
                "tx_power_dbm": cfg["tx_power_dbm"], "uptime_ms": int((time.monotonic() - self.boot_t) * 1000)}

    def _mesh_tick(self, now: float) -> None:
        while True:  # what the test thread posted: events (dict) or calls
            try:
                item = self._outbox.get_nowait()
            except queue.Empty:
                break
            if callable(item):
                item()
            elif self.ota is None:  # the mesh is paused during an OTA: no mesh UART events
                self._send(item)
        self._ranges_tick(now)
        every = self.mode.status_every_s
        if every is None or self.proto < 2 or "mesh" not in self.caps or self.ota is not None:
            return
        if self._next_status is None:
            self._next_status = now + every
        elif now >= self._next_status:
            self._next_status = now + every
            self._send(self._status_event())

    # ---- v2: what the tests drive from their own thread ---------------------------------------------------------------------

    def add_peer(self, peer_id: str, mac: str | None = None, rssi: int = -50, state: str = "active", age_s: float = 0.1) -> None:
        mac = mac or f"24:6F:28:00:01:{len(self.peer_table) + 1:02X}"
        self.peer_table[peer_id] = {"mac": mac, "rssi": rssi, "state": state, "seen": time.monotonic() - age_s}

    def join_peer(self, peer_id: str, mac: str | None = None, rssi: int = -50) -> None:
        """The peer appears: it is in the table and a `peer` `joined` event goes out."""
        self.add_peer(peer_id, mac, rssi)
        self.emit({"evt": "peer", "from": peer_id, "mac": self.peer_table[peer_id]["mac"], "state": "joined"})

    def lose_peer(self, peer_id: str) -> None:
        """Not heard for `peer_timeout_ms`: it stays in the table as `lost` and a `peer` `lost` event goes out."""
        peer = self.peer_table[peer_id]
        peer["state"] = "lost"
        self.emit({"evt": "peer", "from": peer_id, "mac": peer["mac"], "state": "lost"})

    def emit(self, obj: dict[str, Any]) -> None:
        """Send an unsolicited line (from any thread; the device thread writes it)."""
        self._outbox.put(obj)

    def emit_rx(self, from_id: str, data: dict[str, Any], to: str | None = "*", rssi: int = -50) -> None:
        self._rx_seq += 1
        self.rx_count += 1
        mac = self.peer_table.get(from_id, {}).get("mac", "24:6F:28:00:09:09")
        line: dict[str, Any] = {"evt": "rx", "from": from_id, "mac": mac, "rssi": rssi, "seq": self._rx_seq, "data": data}
        if to is not None:
            line = {"evt": "rx", "from": from_id, "to": to, **{k: v for k, v in line.items() if k not in ("evt", "from")}}
        self.emit(line)

    def emit_peer_state(self, from_id: str, data: dict[str, Any], age_ms: int = 20, rssi: int = -50) -> None:
        mac = self.peer_table.get(from_id, {}).get("mac", "24:6F:28:00:09:09")
        self.emit({"evt": "peer_state", "from": from_id, "mac": mac, "rssi": rssi, "age_ms": age_ms, "data": data})

    def emit_dup_id(self, peer_id: str, mac: str) -> None:
        self.emit({"evt": "error", "reason": "dup_id", "id": peer_id, "mac": mac})

    def reset(self, reason: str = "ext") -> None:
        """An ESP32 reset the Pi did not ask for (EN pulse, brownout, panic): an unsolicited `hello`, all mesh state gone."""
        self._outbox.put(lambda: self._boot(reason))

    def last_state(self) -> dict[str, Any] | None:
        return self.states[-1][1] if self.states else None

    # ---- reboot / rollback -------------------------------------------------------------------------------------------------

    def _schedule(self, delay: float, fn: Callable[[], None]) -> None:
        self._scheduled.append((time.monotonic() + delay, fn))

    def _boot(self, reason: str, new_image: bytes | None = None) -> None:
        self.dev_baud = 115200
        self.ota = None
        self.boot_t = time.monotonic()
        self.mesh_cfg = dict(MESH_DEFAULTS)  # `mesh_config` is not stored in NVS; the peer table and the state are RAM
        self.uwb_cfg = dict(UWB_DEFAULTS)  # nor is `uwb_config`
        self._next_ranges = None
        if self.uwb == "late":  # DEV_ID is read again after every boot, a while after the hello
            self.uwb_ready = False
            if "uwb" in self.caps:
                self.caps.remove("uwb")
            self._schedule(self.uwb_late_after_s, self._uwb_read)
        self.peer_table.clear()
        self.states.clear()
        self._sent_seq = 0
        self._next_status = None if self.mode.status_every_s is None else time.monotonic() + self.mode.status_every_s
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
