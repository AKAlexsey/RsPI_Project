"""The FC side of fc-params: heartbeat tracking, the parameter dump, reads and verified writes.

Only these messages are ever sent: HEARTBEAT (onboard computer), PARAM_REQUEST_LIST, PARAM_REQUEST_READ, PARAM_SET and, from
`reboot()` only, COMMAND_LONG MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN. There is no code path for arming, mode changes or RC override.
`set_param` and `reboot` check right before sending that the last heartbeat is fresh and the armed bit is clear.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from swarm.fcparams import values
from swarm.fcparams.errors import FcError, ReadbackMismatch, Refused, Timeout, Unreachable
from swarm.fcparams.link import Link
from swarm.fcparams.settings import Settings

MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN = 246
MAV_RESULT_ACCEPTED = 0
MAV_MODE_FLAG_SAFETY_ARMED = 128
AUTOPILOT_COMPONENT = 1       # MAV_COMP_ID_AUTOPILOT1: the heartbeat and every answer must come from it
REBOOT_AUTOPILOT = 1          # PREFLIGHT_REBOOT_SHUTDOWN param1: reboot the autopilot (2 would be shutdown, 3 bootloader)
# The vehicle id parameter: MAV_SYSID since ArduPilot 4.7 (drone1: 4.7.3), SYSID_THISMAV before. After it changes, the FC answers to the new id only.
SYSID_PARAMS = ("MAV_SYSID", "SYSID_THISMAV")
RECV_TYPES = ["HEARTBEAT", "PARAM_VALUE", "COMMAND_ACK"]
HEARTBEAT_PERIOD_S = 1.0
RECV_SLICE_S = 0.25
NO_INDEX = 0xFFFF             # ArduPilot echoes this index for the answer to PARAM_SET
REBOOT_ACK_TIMEOUT_S = 3.0
MAX_DRAIN = 5000


class Clock:
    """The time source of the tool; the tests replace `CLOCK` with a fake that moves only when the fake FC is read."""

    def now(self) -> float:
        return time.monotonic()


CLOCK = Clock()


@dataclass
class Param:
    name: str
    value: float
    ptype: int
    index: int


def _text(raw: Any) -> str:
    if isinstance(raw, bytes | bytearray):
        raw = bytes(raw).decode("ascii", errors="replace")
    return str(raw).split("\x00", 1)[0]


class FcClient:
    def __init__(self, link: Link, st: Settings) -> None:
        self.link = link
        self.conn = link.conn
        self.st = st
        self.fc_sysid = st.sysid
        self.accept_sysids = {st.sysid}
        self.other_sysids: set[int] = set()
        self.hb_time: float | None = None
        self.armed: bool | None = None
        self.params: dict[str, Param] = {}
        self.by_index: dict[int, str] = {}
        self.count: int | None = None
        self.seq: dict[str, int] = {}
        self.acks: dict[int, int] = {}
        self._next_beat = 0.0

    # ---- messages in -------------------------------------------------------------------------------------------

    def _ingest(self, msg: Any) -> None:
        kind = msg.get_type()
        sysid, compid = msg.get_srcSystem(), msg.get_srcComponent()
        if kind == "HEARTBEAT":
            if compid != AUTOPILOT_COMPONENT or not self.link.is_autopilot_heartbeat(msg):
                return
            if sysid not in self.accept_sysids:
                self.other_sysids.add(sysid)
                return
            self.hb_time = CLOCK.now()
            self.armed = bool(msg.base_mode & MAV_MODE_FLAG_SAFETY_ARMED)
            return
        if sysid not in self.accept_sysids or compid != AUTOPILOT_COMPONENT:
            return
        if kind == "PARAM_VALUE":
            param = Param(_text(msg.param_id), float(msg.param_value), int(msg.param_type), int(msg.param_index))
            self.params[param.name] = param
            if param.index != NO_INDEX:
                self.by_index[param.index] = param.name
            self.count = int(msg.param_count)
            self.seq[param.name] = self.seq.get(param.name, 0) + 1
        elif kind == "COMMAND_ACK":
            self.acks[int(msg.command)] = int(msg.result)

    def _beat(self) -> None:
        if CLOCK.now() >= self._next_beat:
            self.link.send_heartbeat()
            self._next_beat = CLOCK.now() + HEARTBEAT_PERIOD_S

    def _recv(self, timeout: float) -> Any | None:
        self._beat()
        if timeout > 0:
            msg = self.conn.recv_match(type=RECV_TYPES, blocking=True, timeout=min(timeout, RECV_SLICE_S))
        else:
            msg = self.conn.recv_match(type=RECV_TYPES, blocking=False)
        if msg is not None:
            self._ingest(msg)
        return msg

    def _drain(self) -> None:
        for _ in range(MAX_DRAIN):
            if self._recv(0) is None:
                return

    def _wait(self, done: Callable[[], bool], timeout: float) -> bool:
        deadline = CLOCK.now() + timeout
        while not done():
            remaining = deadline - CLOCK.now()
            if remaining <= 0:
                return False
            self._recv(remaining)
        return True

    # ---- messages out (the complete list) ----------------------------------------------------------------------

    def _send_list(self) -> None:
        self.conn.mav.param_request_list_send(self.fc_sysid, AUTOPILOT_COMPONENT)

    def _send_read(self, name: str | None, index: int, target: int) -> None:
        raw = name.encode("ascii") if name is not None else b""
        self.conn.mav.param_request_read_send(target, AUTOPILOT_COMPONENT, raw, -1 if name is not None else index)

    def _send_set(self, name: str, value: float, ptype: int) -> None:
        self.conn.mav.param_set_send(self.fc_sysid, AUTOPILOT_COMPONENT, name.encode("ascii"), float(value), ptype)

    # ---- connection and the disarmed check ---------------------------------------------------------------------

    def connect(self) -> None:
        """Wait for the first autopilot heartbeat. No heartbeat at all means the FC is unreachable (exit 2)."""
        if not self._wait(lambda: self.hb_time is not None, self.st.connect_timeout):
            elsewhere = f"; heartbeats seen from sysid {sorted(self.other_sysids)} (FC_SYSID or --sysid is wrong?)" if self.other_sysids else ""
            raise Unreachable(
                f"no autopilot heartbeat from sysid {self.st.sysid} compid {AUTOPILOT_COMPONENT} on "
                f"udp {self.st.host}:{self.st.port} within {self.st.connect_timeout:g} s{elsewhere}"
            )

    def _fresh(self) -> bool:
        return self.hb_time is not None and CLOCK.now() - self.hb_time <= self.st.heartbeat_max_age

    def require_writable(self) -> None:
        """Right before anything that changes the FC: a heartbeat at most `heartbeat_max_age` old, with the armed bit clear."""
        self._drain()
        self._wait(self._fresh, self.st.heartbeat_max_age)
        if not self._fresh():
            raise Refused(
                f"no fresh heartbeat from the FC (none for more than {self.st.heartbeat_max_age:g} s): writes are refused",
                reason="stale_heartbeat",
            )
        if self.armed:
            raise Refused("the FC is armed: parameter writes are refused", reason="armed")

    # ---- reads -------------------------------------------------------------------------------------------------

    def dump(self) -> dict[str, Param]:
        """Every parameter: PARAM_REQUEST_LIST, then the missing indices one by one, all within `dump_timeout`."""
        st = self.st
        deadline = CLOCK.now() + st.dump_timeout
        self.params.clear()
        self.by_index.clear()
        self.count = None
        for _ in range(st.retries):  # the request itself can be lost
            self._send_list()
            if self._wait(lambda: self.count is not None, st.idle_timeout):
                break
        if self.count is None:
            raise Timeout("no PARAM_VALUE after PARAM_REQUEST_LIST")

        last_progress = CLOCK.now()
        while self.count is not None and len(self.by_index) < self.count and CLOCK.now() < deadline:
            before = len(self.by_index)
            self._recv(min(RECV_SLICE_S, deadline - CLOCK.now()))
            if len(self.by_index) > before:
                last_progress = CLOCK.now()
            elif CLOCK.now() - last_progress >= st.idle_timeout:
                break  # the stream went quiet: ask for the missing indices one by one

        count = self.count
        missing: list[int] = []
        for index in range(count):
            if index in self.by_index:
                continue
            for _ in range(st.retries):
                if CLOCK.now() >= deadline:
                    raise Timeout(f"dump timed out after {st.dump_timeout:g} s with {count - len(self.by_index)} of {count} parameters missing")
                self._send_read(None, index, self.fc_sysid)
                if self._wait(lambda index=index: index in self.by_index, st.read_timeout):
                    break
            else:
                missing.append(index)
        if missing:
            raise Timeout(f"dump incomplete: {len(missing)} of {count} parameters never arrived (indices {missing[:10]}...)")
        return {name: self.params[name] for name in self.by_index.values()}

    def _read_targets(self) -> list[int]:
        # after the vehicle id parameter changed, the FC answers only to the new id: try it first, then the old one
        return [self.fc_sysid] + sorted(self.accept_sysids - {self.fc_sysid})

    def read_param(self, name: str) -> Param | None:
        """PARAM_REQUEST_READ by name with retries; None when the FC never answers (the name is unknown to it)."""
        targets = self._read_targets()
        for attempt in range(self.st.retries):
            before = self.seq.get(name, 0)
            self._send_read(name, -1, targets[attempt % len(targets)])
            if self._wait(lambda: self.seq.get(name, 0) > before, self.st.read_timeout):
                return self.params[name]
        return None

    # ---- verified write ----------------------------------------------------------------------------------------

    def set_param(self, name: str, wanted: values.Number, ptype: int) -> Param:
        """One PARAM_SET (disarmed, fresh heartbeat), then the PARAM_VALUE echo and an explicit PARAM_REQUEST_READ must both match."""
        echo: Param | None = None
        if name in SYSID_PARAMS:
            self.accept_sysids.add(int(wanted))  # the answer may already come from the new sysid
        for _ in range(self.st.retries):
            self.require_writable()
            before = self.seq.get(name, 0)
            self._send_set(name, float(wanted), ptype)
            if self._wait(lambda: self.seq.get(name, 0) > before, self.st.read_timeout):
                echo = self.params[name]
                break
        if echo is None:
            raise Timeout(f"{name}: no PARAM_VALUE after PARAM_SET", parameter=name)
        if not values.values_equal(ptype, echo.value, wanted):
            raise ReadbackMismatch(
                f"{name}: wrote {values.format_value(ptype, float(wanted))}, the FC answered {values.format_value(ptype, echo.value)}",
                parameter=name,
            )
        if name in SYSID_PARAMS:
            self.fc_sysid = int(round(echo.value))  # from now on the FC answers to the new id (the old one stays accepted)
            # pymavlink sends from the encoder, and recreates it from source_system on a protocol change.
            self.conn.source_system = self.fc_sysid
            self.conn.mav.srcSystem = self.fc_sysid
        param = self.read_param(name)
        if param is None:
            raise Timeout(f"{name}: no answer to the read-back PARAM_REQUEST_READ", parameter=name)
        if not values.values_equal(ptype, param.value, wanted):
            raise ReadbackMismatch(
                f"{name}: wrote {values.format_value(ptype, float(wanted))}, the read-back is {values.format_value(ptype, param.value)}",
                parameter=name,
            )
        return param

    def reboot(self) -> int | None:
        """MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, the only command this tool can send; only called for `--reboot`, only disarmed.

        Returns the MAV_RESULT of the COMMAND_ACK, or None when no ACK arrived (the FC may already be rebooting).
        """
        self.require_writable()
        self.acks.pop(MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, None)
        self.conn.mav.command_long_send(
            self.fc_sysid, AUTOPILOT_COMPONENT, MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, 0, REBOOT_AUTOPILOT, 0, 0, 0, 0, 0, 0
        )
        self._wait(lambda: MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN in self.acks, REBOOT_ACK_TIMEOUT_S)
        ack = self.acks.get(MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN)
        if ack is not None and ack != MAV_RESULT_ACCEPTED:
            raise FcError(f"the FC rejected the reboot (MAV_RESULT {ack})", reason="reboot_rejected")
        return ack
