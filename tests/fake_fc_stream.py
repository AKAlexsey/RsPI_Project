"""A simulated ArduCopter that streams telemetry, at the level of the pymavlink connection object, for the swarm-fc tests.

    clock = FakeClock()
    sim = SimFC(clock)                      # sends only a 1 Hz HEARTBEAT until it is asked for more (like the real FC)
    rig = Rig(clock, sim)                   # swarm.fc.service.FcService wired to the sim and a recording publisher
    rig.run(10)                             # ten simulated seconds

The sim honours COMMAND_LONG SET_MESSAGE_INTERVAL (511) like the FC does: a message is streamed only after it was requested, at the
requested interval, and `sim.reboot()` forgets every request. It answers each command with a COMMAND_ACK. Everything the service
sends is recorded in `conn.sent` (and anything it calls on the connection that the fake does not know in `conn.unexpected`), so the
never-send tests can prove what leaves the process.

Written independently of swarm.fc (own message objects, own constants) so that a bug in the service is not mirrored.
"""

from __future__ import annotations

import logging
import math
import os
import tempfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from swarm.fc import settings as fc_settings
from swarm.fc.link import Link
from swarm.fc.service import FcService

MAV_TYPE_QUADROTOR, MAV_AUTOPILOT_ARDUPILOTMEGA = 2, 3
MAV_TYPE_ONBOARD_CONTROLLER, MAV_AUTOPILOT_INVALID, MAV_TYPE_GCS = 18, 8, 6
ARMED_BIT = 128
GUIDED_MODE, STABILIZE_MODE = 4, 0               # ArduCopter custom_mode numbers
ID = {"SYS_STATUS": 1, "GPS_RAW_INT": 24, "ATTITUDE": 30, "LOCAL_POSITION_NED": 32, "OPTICAL_FLOW": 100, "DISTANCE_SENSOR": 132,
      "AUTOPILOT_VERSION": 148, "EKF_STATUS_REPORT": 193}
NAME = {number: name for name, number in ID.items()}


class FakeClock:
    def __init__(self) -> None:
        self.t = 5000.0

    def __call__(self) -> float:
        return self.t


@dataclass
class FakeMsg:
    kind: str
    sysid: int = 1
    compid: int = 1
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


class FakeMav:
    """Records every call on `conn.mav`, whatever its name (a method the service must not call shows up in the tests)."""

    def __init__(self, conn: FakeConn) -> None:
        self._conn = conn

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> None:
            if kwargs:
                self._conn.kwargs.append((name, kwargs))       # track D: N5 - the keyword names are part of what is tested
            self._conn.record(name, args + tuple(kwargs.values()))

        return call


class FakeConn:
    def __init__(self, sim: SimFC) -> None:
        self.sim = sim
        self.mav = FakeMav(self)
        self.sent: list[tuple[str, tuple]] = []
        self.kwargs: list[tuple[str, dict[str, Any]]] = []
        self.unexpected: list[str] = []
        self.closed = False
        self.fail_recv: Exception | None = None

    def record(self, name: str, args: tuple) -> None:
        self.sent.append((name, args))
        self.sim.on_sent(name, args)

    def __getattr__(self, name: str) -> Any:         # anything but recv_match / close / mav is unexpected
        if name.startswith("__"):
            raise AttributeError(name)
        self.unexpected.append(name)
        return lambda *a, **k: None

    def close(self) -> None:
        self.closed = True

    def recv_match(self, type: Any = None, blocking: bool = False, timeout: float | None = None) -> FakeMsg | None:  # noqa: A002
        if self.fail_recv is not None:
            raise self.fail_recv
        wanted = set(type) if type else None
        while self.sim.queue:
            msg = self.sim.queue.popleft()
            if wanted is None or msg.kind in wanted:
                return msg
        return None


class SimFC:
    """The FC: heartbeats at 1 Hz and the streams that were requested."""

    def __init__(self, clock: FakeClock, sysid: int = 1) -> None:
        self.clock = clock
        self.sysid = sysid
        self.queue: deque[FakeMsg] = deque()
        self.armed = False
        self.custom_mode = 0                     # STABILIZE
        self.system_status = 3                   # STANDBY
        self.alive = True                        # False: the FC is silent (a lost heartbeat)
        self.heartbeats = True
        self.streams: dict[int, float] = {}      # message id -> requested interval (s)
        self.force_interval: float | None = None  # stream every requested message at this interval whatever was asked
        self.next_due: dict[int, float] = {}
        self.next_beat = clock.t
        self.commands: list[tuple[int, float, float]] = []
        self.ack_result: dict[int, int] = {}     # command -> MAV_RESULT (default 0)
        self.ack_script: dict[int, list[int]] = {}   # command -> the results to answer with, in order ([] = no answer at all)
        self.sensors: set[str] = {"ATTITUDE", "LOCAL_POSITION_NED", "SYS_STATUS", "EKF_STATUS_REPORT", "AUTOPILOT_VERSION"}
        self.down_lidar = False
        self.attitude = (0.0, 0.0, 0.0)          # rad
        self.ekf_flags = 128 | 32                # constant-position mode, baro altitude: what an indoor FC without GPS or flow says
        self.position = (0.0, 0.0, 0.0)
        self.last_hb: tuple[int, bool] = (0, False)   # (custom_mode, armed) of the last HEARTBEAT this FC emitted
        self.setpoints: list[dict[str, Any]] = []     # every SET_POSITION_TARGET_LOCAL_NED received
        self.vel_ned = (0.0, 0.0, 0.0)                # the last velocity setpoint (body frame, vz positive = down)
        self._last_tick = clock.t
        self.extra_heartbeats: list[tuple[int, int, int, int]] = []   # (sysid, compid, type, autopilot) heard besides the FC

    # ---- the wire ----
    def on_sent(self, name: str, args: tuple) -> None:
        if name == "set_position_target_local_ned_send":
            _time, target, comp, frame, mask, x, y, z, vx, vy, vz, afx, afy, afz, yaw, yaw_rate = args
            self.setpoints.append({"t": self.clock.t, "target": (target, comp), "frame": frame, "mask": mask, "pos": (x, y, z),
                                   "vel": (vx, vy, vz), "acc": (afx, afy, afz), "yaw": yaw, "yaw_rate": yaw_rate,
                                   "hb_mode": self.last_hb[0], "hb_armed": self.last_hb[1]})
            self.vel_ned = (vx, vy, vz)
            return
        if name != "command_long_send":
            return
        _target, _comp, command, _conf, p1, p2 = args[:6]
        self.commands.append((int(command), float(p1), float(p2)))
        if command == 511:
            message_id = int(p1)
            if p2 > 0:
                self.streams[message_id] = p2 / 1e6
                self.next_due[message_id] = self.clock.t
            else:
                self.streams.pop(message_id, None)
        elif command == 512 and int(p1) == ID["AUTOPILOT_VERSION"] and self.alive:
            self.queue.append(self.msg("AUTOPILOT_VERSION", flight_sw_version=(4 << 24) | (7 << 16) | (3 << 8) | 255))
        if self.alive:
            for result in self.ack_script.get(int(command), [self.ack_result.get(int(command), 0)]):
                self.queue.append(self.msg("COMMAND_ACK", command=command, result=result))

    def msg(self, kind: str, **fields: Any) -> FakeMsg:
        return FakeMsg(kind, self.sysid, 1, fields)

    def reboot(self) -> None:
        """The FC restarted: it forgets every stream request."""
        self.streams.clear()
        self.next_due.clear()

    # ---- time ----
    def tick(self) -> None:
        now = self.clock.t
        dt, self._last_tick = now - self._last_tick, now
        if self.custom_mode == GUIDED_MODE and self.armed:      # the fake FC flies the velocity it was given (z is down)
            x, y, z = self.position
            self.position = (x, y, z + self.vel_ned[2] * dt)
        else:
            self.vel_ned = (0.0, 0.0, 0.0)
        if not self.alive:
            return
        if self.heartbeats and now >= self.next_beat:
            self.queue.append(self.heartbeat())
            for sysid, compid, mtype, autopilot in self.extra_heartbeats:
                self.queue.append(FakeMsg("HEARTBEAT", sysid, compid, self._hb_fields(mtype, autopilot)))
            self.next_beat += 1.0
        for message_id, interval in list(self.streams.items()):
            kind = NAME.get(message_id)
            if kind is None or kind not in self.sensors:
                continue
            interval = self.force_interval or interval
            while now >= self.next_due.get(message_id, now):
                self.queue.append(self.make(kind))
                self.next_due[message_id] = self.next_due.get(message_id, now) + interval
                if self.next_due[message_id] < now - 1.0:
                    self.next_due[message_id] = now

    def _hb_fields(self, mtype: int, autopilot: int) -> dict[str, Any]:
        return {"type": mtype, "autopilot": autopilot, "base_mode": 81 | (ARMED_BIT if self.armed else 0),
                "custom_mode": self.custom_mode, "system_status": self.system_status, "mavlink_version": 3}

    def give_position(self, alt_m: float) -> None:
        """The EKF has a position: valid flags, and the altitude `alt_m` (LOCAL_POSITION_NED z = -alt)."""
        self.ekf_flags = 8 | 32
        self.position = (self.position[0], self.position[1], -alt_m)

    @property
    def alt_m(self) -> float:
        return -self.position[2]

    def heartbeat(self) -> FakeMsg:
        self.last_hb = (self.custom_mode, self.armed)
        return self.msg("HEARTBEAT", **self._hb_fields(MAV_TYPE_QUADROTOR, MAV_AUTOPILOT_ARDUPILOTMEGA))

    def make(self, kind: str) -> FakeMsg:
        roll, pitch, yaw = self.attitude
        x, y, z = self.position
        if kind == "ATTITUDE":
            return self.msg(kind, roll=roll, pitch=pitch, yaw=yaw, rollspeed=0.1, pitchspeed=-0.2, yawspeed=0.3)
        if kind == "LOCAL_POSITION_NED":
            return self.msg(kind, x=x, y=y, z=z, vx=0.1, vy=0.2, vz=-0.3)
        if kind == "SYS_STATUS":
            return self.msg(kind, voltage_battery=11100, current_battery=250, battery_remaining=77)
        if kind == "EKF_STATUS_REPORT":
            return self.msg(kind, flags=self.ekf_flags)
        if kind == "DISTANCE_SENSOR":
            return self.msg(kind, current_distance=45, min_distance=10, max_distance=1200, orientation=25 if self.down_lidar else 0)
        if kind == "OPTICAL_FLOW":
            return self.msg(kind, quality=200)
        if kind == "GPS_RAW_INT":
            return self.msg(kind, fix_type=3, satellites_visible=9, lat=473977420, lon=85455940, alt=488000, eph=121)
        raise KeyError(kind)

    def statustext(self, text: str, severity: int = 6) -> None:
        self.queue.append(self.msg("STATUSTEXT", severity=severity, text=text))


class Recorder:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict]] = []

    def __call__(self, topic: str, payload: dict) -> None:
        self.items.append((topic, payload))

    def of(self, topic: str) -> list[dict]:
        return [p for t, p in self.items if t == topic]

    def last(self, topic: str) -> dict:
        return self.of(topic)[-1]

    def count(self, topic: str) -> int:
        return len(self.of(topic))

    def clear(self) -> None:
        self.items.clear()


_MODE_DIR = tempfile.mkdtemp(prefix="fc-mode-")      # one valid `pilot` mode file for every test that does not care about the mode
PILOT_MODE_FILE = os.path.join(_MODE_DIR, "fc_control.mode")
Path(PILOT_MODE_FILE).write_text("pilot\n")


def write_mode(path, mode: str) -> str:
    """Write a mode file the way swarm-control does (tmp + rename), so the inode changes; returns the path."""
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(mode if mode.endswith("\n") or mode == "" else mode + "\n")
    os.replace(tmp, target)
    return str(target)


def make_settings(**env: str) -> fc_settings.Settings:
    base = {"SWARM_ENV_FILE": "/nonexistent/drone.env", "FC_ENV_FILE": "/nonexistent/fc.env", "FC_SYSID": "1",
            "FC_CONTROL_MODE_FILE": PILOT_MODE_FILE}
    return fc_settings.resolve({**base, **env})


class FakeTofSub:
    """A stand-in for `swarm.bus.Subscriber` on `tof`: `push(payload)` queues a `tof.obstacles` message, `recv(0)` never blocks."""

    def __init__(self) -> None:
        self.queue: deque[tuple[str, Any]] = deque()
        self.closed = False
        self.reads = 0
        self.fail: Exception | None = None

    def push(self, payload: Any, topic: str = "tof.obstacles") -> None:
        self.queue.append((topic, payload))

    def recv(self, timeout_ms: int | None = None) -> tuple[str, Any] | None:
        assert timeout_ms == 0, "swarm-fc must never block on the tof subscriber"
        self.reads += 1
        if self.fail is not None:
            raise self.fail
        return self.queue.popleft() if self.queue else None

    def close(self) -> None:
        self.closed = True


def tof_payload(clock: FakeClock, sectors: list[dict[str, Any]] | None = None, **fields: Any) -> dict[str, Any]:
    """A `tof.obstacles` payload like drone1's four 60-degree sensors (front 0.80 m, right 1.20 m, back and left unusable)."""
    if sectors is None:
        sectors = [
            {"sensor": 0, "yaw_deg": 0, "width_deg": 60.0, "min_m": 0.8, "valid": True, "max_m": 3.5},
            {"sensor": 1, "yaw_deg": 90, "width_deg": 60.0, "min_m": 1.2, "valid": True, "max_m": 3.5},
            {"sensor": 2, "yaw_deg": 180, "width_deg": 60.0, "min_m": None, "valid": False, "max_m": 3.5},
            {"sensor": 3, "yaw_deg": -90, "width_deg": 60.0, "min_m": None, "valid": False, "max_m": 3.5},
        ]
    return {"v": 1, "ts_ms": int(clock.t * 1000), "sectors": sectors, "min_range_m": 0.1, "max_range_m": 3.5, "band_m": 0.1,
            "up_min_m": None, "down_min_m": None, **fields}


class Rig:
    """The service on a fake link: `run(seconds)` advances the fake clock in 10 ms steps, ticking the sim and the service."""

    DT = 0.01

    def __init__(self, clock: FakeClock, sim: SimFC, settings: fc_settings.Settings | None = None,
                 log: logging.Logger | None = None) -> None:
        self.clock = clock
        self.sim = sim
        self.settings = settings or make_settings()
        self.pub = Recorder()
        self.opened: list[FakeConn] = []
        self.tof = FakeTofSub()
        self.tof_created = 0
        self.service = FcService(self.settings, self.pub, open_link_fn=self._open, clock=clock,
                                 now_ms=lambda: int(clock.t * 1000), log=log or logging.getLogger("test.fc"),
                                 subscriber_fn=self._subscriber)

    def _subscriber(self) -> FakeTofSub:
        self.tof_created += 1
        return self.tof

    def _open(self, st: fc_settings.Settings) -> Link:
        conn = FakeConn(self.sim)
        self.opened.append(conn)
        return Link(conn, st.sysid, send_heartbeat=lambda: conn.record("heartbeat_send", (18, 8, 0, 0, 4)),
                    is_autopilot_heartbeat=lambda m: m.autopilot != 8 and m.type not in (6, 18))

    @property
    def conn(self) -> FakeConn:
        return self.opened[-1]

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds / self.DT)):
            self.clock.t += self.DT
            self.sim.tick()
            self.service.step(0.0)

    def sent(self) -> list[tuple[str, tuple]]:
        return [item for conn in self.opened for item in conn.sent]

    def rate(self, topic: str, seconds: float) -> float:
        return self.pub.count(topic) / seconds


def rad(deg: float) -> float:
    return math.radians(deg)
