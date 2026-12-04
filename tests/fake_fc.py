"""A simulated ArduPilot parameter server at the level of the pymavlink connection object, for the fc-params tests.

    clock = FakeClock()
    fc = FakeFC(clock, {"FLOW_TYPE": (0, INT8), "FENCE_ALT_MAX": (100.0, REAL32)})
    conn = FakeConn(fc)          # conn.mav.<x>_send(...) and conn.recv_match(...) like pymavlink's

Time is fake: it only moves while the client waits (`recv_match` with nothing queued advances it to the next heartbeat or to the
end of the timeout), so the tests run instantly and deterministically. Every `mav.*_send` call is recorded in `fc.sent`,
whatever its name, so a test can prove which messages a command may send.

Written independently of swarm.fcparams (own float32 handling, own message objects) so that a bug in the tool is not mirrored.
"""

from __future__ import annotations

import struct
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

UINT8, INT8, UINT16, INT16, UINT32, INT32, REAL32 = 1, 2, 3, 4, 5, 6, 9
HEARTBEAT_PERIOD = 1.0
MAV_TYPE_QUADROTOR, MAV_AUTOPILOT_ARDUPILOTMEGA = 2, 3
ARMED_BIT = 128
NO_INDEX = 65535


def float32(value: float) -> float:
    return struct.unpack("<f", struct.pack("<f", value))[0]


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def now(self) -> float:
        return self.t


@dataclass
class FakeMsg:
    kind: str
    sysid: int
    compid: int
    fields: dict[str, Any] = field(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        try:
            return self.__dict__["fields"][name]
        except KeyError:
            raise AttributeError(name) from None

    def get_type(self) -> str:
        return self.kind

    def get_srcSystem(self) -> int:  # noqa: N802 (pymavlink's name)
        return self.sysid

    def get_srcComponent(self) -> int:  # noqa: N802
        return self.compid


class FakeFC:
    def __init__(self, clock: FakeClock, params: dict[str, tuple[float, int]], sysid: int = 1, armed: bool = False) -> None:
        self.clock = clock
        self.names = list(params)
        self.values = {name: value for name, (value, _) in params.items()}
        self.types = {name: ptype for name, (_, ptype) in params.items()}
        self.sysid = sysid
        self.armed = armed
        self.queue: deque[FakeMsg] = deque()
        self.sent: list[tuple[str, tuple]] = []
        self.heartbeats = True               # False: the FC goes silent
        self.next_beat = clock.t + 0.1
        # behaviour knobs
        self.list_drop: set[int] = set()     # indices missing from the PARAM_REQUEST_LIST stream (PARAM_REQUEST_READ by index works)
        self.list_requests_ignored = 0       # the first N PARAM_REQUEST_LIST are lost
        self.never_answer_index: set[int] = set()
        self.read_drops: dict[Any, int] = {}  # name or ("i", index) -> replies to drop
        self.set_drops: dict[str, int] = {}   # name -> PARAM_SET echoes to drop
        self.set_echo: dict[str, float] = {}  # name -> the value the echo reports instead
        self.set_stored: dict[str, float] = {}  # name -> the value that is really stored instead (the read-back differs)
        self.after_set: Callable[[FakeFC, str], None] | None = None
        self.on_set: Callable[[FakeFC, str], None] | None = None  # runs before the value is stored
        self.on_list: Callable[[FakeFC], None] | None = None  # runs when PARAM_REQUEST_LIST arrives
        self.ack_result: int | None = 0      # None: no COMMAND_ACK
        self.rebooted = False

    # ---- the FC side ----
    def emit(self, kind: str, **fields: Any) -> None:
        self.queue.append(FakeMsg(kind, self.sysid, 1, fields))

    def heartbeat(self) -> None:
        self.emit("HEARTBEAT", type=MAV_TYPE_QUADROTOR, autopilot=MAV_AUTOPILOT_ARDUPILOTMEGA,
                  base_mode=81 | (ARMED_BIT if self.armed else 0), custom_mode=0, system_status=3, mavlink_version=3)

    def arm(self) -> None:
        """The pilot arms: an armed heartbeat is on the wire right now."""
        self.armed = True
        self.heartbeat()

    def _stored(self, name: str, value: float) -> float:
        ptype = self.types[name]
        return float(int(round(value))) if ptype != REAL32 else float32(value)

    def _value_msg(self, name: str, index: int, value: float | None = None) -> None:
        self.emit("PARAM_VALUE", param_id=name, param_value=self.values[name] if value is None else value,
                  param_type=self.types[name], param_count=len(self.names), param_index=index)

    def _drop(self, bucket: dict, key: Any) -> bool:
        if bucket.get(key, 0) > 0:
            bucket[key] -= 1
            return True
        return False

    def handle(self, name: str, args: tuple) -> None:
        self.sent.append((name, args))
        if name == "param_request_list_send":
            if args[0] != self.sysid:
                return
            if self.list_requests_ignored > 0:
                self.list_requests_ignored -= 1
                return
            if self.on_list:
                self.on_list(self)
            for index, pname in enumerate(self.names):
                if index not in self.list_drop:
                    self._value_msg(pname, index)
        elif name == "param_request_read_send":
            target, _comp, raw, index = args
            if target != self.sysid:
                return
            pname = raw.decode().rstrip("\x00") if isinstance(raw, bytes) else str(raw)
            if pname:
                if pname not in self.values or self._drop(self.read_drops, pname):
                    return
                self._value_msg(pname, self.names.index(pname))
            else:
                if not 0 <= index < len(self.names) or index in self.never_answer_index or self._drop(self.read_drops, ("i", index)):
                    return
                self._value_msg(self.names[index], index)
        elif name == "param_set_send":
            target, _comp, raw, value, ptype = args
            pname = raw.decode().rstrip("\x00") if isinstance(raw, bytes) else str(raw)
            if target != self.sysid or pname not in self.values:
                return
            if self.on_set:
                self.on_set(self, pname)
            self.values[pname] = self.set_stored.get(pname, self._stored(pname, value))
            if pname in ("SYSID_THISMAV", "MAV_SYSID"):
                self.sysid = int(self.values[pname])
            if not self._drop(self.set_drops, pname):
                self._value_msg(pname, NO_INDEX, self.set_echo.get(pname, self.values[pname]))
            if self.after_set:
                self.after_set(self, pname)
        elif name == "command_long_send":
            target, _comp, command = args[0], args[1], args[2]
            if command == 246:
                self.rebooted = True
                if self.ack_result is not None:
                    self.emit("COMMAND_ACK", command=246, result=self.ack_result)

    def pump(self) -> None:
        while self.heartbeats and self.clock.t >= self.next_beat:
            self.heartbeat()
            self.next_beat += HEARTBEAT_PERIOD

    # ---- what the tests look at ----
    def names_sent(self) -> list[str]:
        return [name for name, _ in self.sent]

    def sets(self) -> list[tuple]:
        return [args for name, args in self.sent if name == "param_set_send"]

    def set_names(self) -> list[str]:
        return [args[2].decode() for args in self.sets()]

    def commands(self) -> list[int]:
        return [args[2] for name, args in self.sent if name == "command_long_send"]


class FakeMav:
    def __init__(self, fc: FakeFC) -> None:
        self._fc = fc

    def __getattr__(self, name: str) -> Callable[..., None]:
        if not name.endswith("_send"):
            raise AttributeError(name)

        def send(*args: Any, **kwargs: Any) -> None:
            self._fc.handle(name, args if not kwargs else args + tuple(kwargs.values()))

        return send


class FakeConn:
    def __init__(self, fc: FakeFC) -> None:
        self.fc = fc
        self.mav = FakeMav(fc)
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def recv_match(self, type: Any = None, blocking: bool = False, timeout: float | None = None) -> FakeMsg | None:  # noqa: A002
        fc, clock = self.fc, self.fc.clock
        wanted = {type} if isinstance(type, str) else set(type) if type else None
        end = clock.t + (0.25 if timeout is None else timeout)
        while True:
            fc.pump()
            while fc.queue:
                msg = fc.queue.popleft()
                clock.t += 0.001
                if wanted is None or msg.kind in wanted:
                    return msg
            if not blocking:
                return None
            upcoming = fc.next_beat if fc.heartbeats else float("inf")
            if upcoming > end:
                clock.t = max(clock.t, end)
                return None
            clock.t = max(clock.t, upcoming)


def standard_params(extra_filler: int = 300) -> dict[str, tuple[float, int]]:
    """A small ArduCopter-like list: the names of the N2a sets plus filler so the dump has hundreds of indices."""
    params: dict[str, tuple[float, int]] = {
        "SYSID_THISMAV": (1, INT16), "FENCE_ALT_MAX": (100.0, REAL32), "WPNAV_SPEED": (500.0, REAL32),
        "FLOW_TYPE": (0, INT8), "RNGFND1_TYPE": (0, INT8), "SERIAL2_PROTOCOL": (2, INT8), "SERIAL2_BAUD": (57, INT8),
        "PRX1_TYPE": (0, INT8), "GRIP_ENABLE": (0, INT8), "EK3_SRC1_POSXY": (3, INT8), "AVOID_MARGIN": (2.0, REAL32),
        "LOIT_SPEED": (1250.0, REAL32), "TEST_REAL": (0.5, REAL32), "TEST_U8": (7, UINT8), "TEST_I32": (-70000, INT32),
        "TEST_U32": (4000000000, UINT32), "TEST_U16": (65000, UINT16),
    }
    for i in range(extra_filler):
        params[f"FILL{i:04d}"] = (float32(i * 0.25), REAL32) if i % 2 else (i, INT16)
    return params


def build_link(fc: FakeFC) -> Any:
    """What `swarm.fcparams.link.open_link` returns in the tests."""
    from swarm.fcparams.link import Link

    conn = FakeConn(fc)
    return Link(
        conn,
        send_heartbeat=lambda: conn.mav.heartbeat_send(18, 8, 0, 0, 4),
        is_autopilot_heartbeat=lambda m: m.autopilot != 8 and m.type not in (6, 18),
    )
