"""Typed values of the `fc`, `tof` and `esp32` topics (contract docs/contracts/swarm_bus.md §4, §5, §7, §8) and their staleness.

Every value is a frozen dataclass with:
    ts_ms   when the service produced the message (monotonic ms, contract §2)
    raw     the payload dict as received (unknown fields stay reachable here)
    age_s   seconds since `ts_ms`, against `swarm.bus.now_ms()` (computed on each access)
    stale   `age_s` is above the topic's `stale_after` (the table below); events never go stale

Parsing rules (contract §2): unknown fields are ignored; a payload without its required fields (or with a wrong type)
raises `ParseError`, and the caller drops the message (and logs it once per topic).

Staleness table: contract §2 says 3 x the topic period, at least 1 s; `tof.obstacles` is 0.5 s (§5).

    topic               period     stale_after
    fc.status           2 Hz       1.5 s
    fc.attitude         10 Hz      1.0 s
    fc.local_position   10 Hz      1.0 s
    fc.lidar_altitude   10 Hz      1.0 s
    fc.flow             5 Hz       1.0 s
    fc.battery          1 Hz       3.0 s
    fc.gps              1 Hz       3.0 s
    fc.event            on event   never (an event is a fact, not a state)
    fc.service          1 Hz       3.0 s
    tof.frame           10-15 Hz   1.0 s (per sensor)
    tof.obstacles       10 Hz      0.5 s
    tof.health          1 Hz       3.0 s
    tof.service         1 Hz       3.0 s
    esp32.link          5 s        15.0 s
    esp32.peers         1 Hz       3.0 s
    esp32.peer_state    5 Hz       1.0 s  (age_ms of the state + the local age of the message)
    esp32.status        5 s        15.0 s
    esp32.service       1 Hz       3.0 s
    esp32.rx, esp32.tx  per event  never (a received message and a send result are facts, not state)
    esp32.ranges        1-5 Hz     the message's own `stale_after_ms` (3000 // report_hz); 3.0 s in this table (report_hz 1)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

from swarm import bus

MIN_STALE_AFTER_S = 1.0  # contract §2: stale_after is at least this


class ParseError(ValueError):
    """A payload that doesn't have the fields of its topic (the message is dropped)."""


# ---- field helpers (strict about types, lenient about extra fields) -------------------------------------------------


def _missing(key: str) -> ParseError:
    return ParseError(f"missing field {key!r}")


def _float(p: dict[str, Any], key: str) -> float:
    if key not in p:
        raise _missing(key)
    value = p[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ParseError(f"field {key!r} is not a number: {value!r}")
    return float(value)


def _int(p: dict[str, Any], key: str) -> int:
    if key not in p:
        raise _missing(key)
    value = p[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ParseError(f"field {key!r} is not an integer: {value!r}")
    return value


def _bool(p: dict[str, Any], key: str) -> bool:
    if key not in p:
        raise _missing(key)
    if not isinstance(p[key], bool):
        raise ParseError(f"field {key!r} is not a boolean: {p[key]!r}")
    return p[key]


def _str(p: dict[str, Any], key: str) -> str:
    if key not in p:
        raise _missing(key)
    if not isinstance(p[key], str):
        raise ParseError(f"field {key!r} is not a string: {p[key]!r}")
    return p[key]


def _opt(fn: Callable[[dict[str, Any], str], Any], p: dict[str, Any], key: str) -> Any:
    """`fn(p, key)` when the field is present and not null, else None."""
    return None if p.get(key) is None else fn(p, key)


def _lenient(fn: Callable[[dict[str, Any], str], Any], p: dict[str, Any], key: str) -> Any:
    """`fn(p, key)`, or None when the field is missing, null or of the wrong type (for data that must never drop a message)."""
    try:
        return _opt(fn, p, key)
    except ParseError:
        return None


def _dict(p: dict[str, Any], key: str) -> dict[str, Any]:
    if key not in p:
        raise _missing(key)
    if not isinstance(p[key], dict):
        raise ParseError(f"field {key!r} is not an object: {p[key]!r}")
    return dict(p[key])


def _list(p: dict[str, Any], key: str) -> list[Any]:
    if key not in p:
        raise _missing(key)
    if not isinstance(p[key], list):
        raise ParseError(f"field {key!r} is not a list: {p[key]!r}")
    return p[key]


def _int_list(p: dict[str, Any], key: str) -> tuple[int, ...]:
    items = _list(p, key)
    if any(isinstance(i, bool) or not isinstance(i, int) for i in items):
        raise ParseError(f"field {key!r} has a non-integer item")
    return tuple(items)


# ---- base ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Value:
    """Base of every typed value: when it was produced, the payload it came from, and its age."""

    ts_ms: int
    raw: dict[str, Any] = field(repr=False, compare=False, hash=False)

    TOPIC: ClassVar[str] = ""
    STALE_AFTER_S: ClassVar[float | None] = MIN_STALE_AFTER_S  # None: never stale

    @property
    def age_s(self) -> float:
        """Seconds since the service produced this value (never negative)."""
        return max(0.0, (bus.now_ms() - self.ts_ms) / 1000.0)

    @property
    def stale(self) -> bool:
        limit = self.STALE_AFTER_S
        return limit is not None and (bus.now_ms() - self.ts_ms) / 1000.0 > limit

    @classmethod
    def from_payload(cls, payload: Any) -> Value:
        """Parse a bus payload. Raises `ParseError` when a required field is missing or has a wrong type."""
        if not isinstance(payload, dict):
            raise ParseError("payload is not a JSON object")
        if payload.get("v") != bus.CONTRACT_VERSION:
            raise ParseError(f"unsupported contract version {payload.get('v')!r}")
        return cls(ts_ms=_int(payload, "ts_ms"), raw=payload, **cls._fields(payload))

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


# ---- common --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class ServiceHealth(Value):
    """`<ns>.service` (contract §7)."""

    state: str  # starting | ok | degraded | error
    detail: str
    uptime_s: float
    seq: int

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {"state": _str(p, "state"), "detail": _opt(_str, p, "detail") or "", "uptime_s": _float(p, "uptime_s"), "seq": _int(p, "seq")}


@dataclass(frozen=True, kw_only=True)
class FcService(ServiceHealth):
    TOPIC: ClassVar[str] = "fc.service"
    STALE_AFTER_S: ClassVar[float | None] = 3.0


@dataclass(frozen=True, kw_only=True)
class TofService(ServiceHealth):
    TOPIC: ClassVar[str] = "tof.service"
    STALE_AFTER_S: ClassVar[float | None] = 3.0


# ---- fc ------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class FcStatus(Value):
    """`fc.status`. `guided` is True while the pilot has handed the drone over (mode GUIDED).

    When `connected` is False (no FC heartbeat) the service may send `armed` / `mode` / `guided` as null: then `armed` and
    `mode` are None and `guided` is False. A "disconnected" status is never dropped. When `connected` is True the three
    fields are required and a null is a bad message (dropped).
    """

    TOPIC: ClassVar[str] = "fc.status"
    STALE_AFTER_S: ClassVar[float | None] = 1.5

    connected: bool
    armed: bool | None
    mode: str | None
    guided: bool
    system_status: str | None = None
    control_mode: str | None = None  # "pilot" | "follower"
    lease: dict[str, Any] | None = field(default=None, compare=False, hash=False)  # {"client": str, "expires_in_s": float} or None
    limits: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)  # max_speed_mps, max_climb_mps, ...

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        connected = _bool(p, "connected")
        if connected:
            armed, mode, guided = _bool(p, "armed"), _str(p, "mode"), _bool(p, "guided")
        else:  # nothing the FC reports can be trusted: keep what is well-formed, never drop the "disconnected" message
            armed, mode, guided = _lenient(_bool, p, "armed"), _lenient(_str, p, "mode"), False
        return {
            "connected": connected,
            "armed": armed,
            "mode": mode,
            "guided": guided,
            "system_status": _opt(_str, p, "system_status"),
            "control_mode": _opt(_str, p, "control_mode"),
            "lease": _opt(_dict, p, "lease"),
            "limits": _opt(_dict, p, "limits") or {},
        }


@dataclass(frozen=True, kw_only=True)
class Attitude(Value):
    """`fc.attitude`: degrees and deg/s; yaw 0-360 from the FC heading."""

    TOPIC: ClassVar[str] = "fc.attitude"
    roll: float
    pitch: float
    yaw: float
    roll_rate: float | None = None
    pitch_rate: float | None = None
    yaw_rate: float | None = None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {
            "roll": _float(p, "roll"), "pitch": _float(p, "pitch"), "yaw": _float(p, "yaw"),
            "roll_rate": _opt(_float, p, "roll_rate"), "pitch_rate": _opt(_float, p, "pitch_rate"), "yaw_rate": _opt(_float, p, "yaw_rate"),
        }  # fmt: skip


@dataclass(frozen=True, kw_only=True)
class Position(Value):
    """`fc.local_position`: local NED in metres and m/s, relative to this drone's EKF origin (contract §3)."""

    TOPIC: ClassVar[str] = "fc.local_position"
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    alt_m: float
    valid: bool

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {k: _float(p, k) for k in ("x", "y", "z", "vx", "vy", "vz", "alt_m")} | {"valid": _bool(p, "valid")}


@dataclass(frozen=True, kw_only=True)
class LidarAltitude(Value):
    """`fc.lidar_altitude`: the downward lidar; `valid` = within `min_m`..`max_m`."""

    TOPIC: ClassVar[str] = "fc.lidar_altitude"
    altitude_m: float
    min_m: float | None
    max_m: float | None
    valid: bool

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {"altitude_m": _float(p, "altitude_m"), "min_m": _opt(_float, p, "min_m"), "max_m": _opt(_float, p, "max_m"), "valid": _bool(p, "valid")}


@dataclass(frozen=True, kw_only=True)
class Flow(Value):
    """`fc.flow`: optical-flow quality 0-255 (low = indoor position hold is unreliable)."""

    TOPIC: ClassVar[str] = "fc.flow"
    quality: int
    valid: bool

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {"quality": _int(p, "quality"), "valid": _bool(p, "valid")}


@dataclass(frozen=True, kw_only=True)
class Battery(Value):
    """`fc.battery`: `current_a` and `remaining_pct` are None when the FC doesn't know them."""

    TOPIC: ClassVar[str] = "fc.battery"
    STALE_AFTER_S: ClassVar[float | None] = 3.0
    voltage_v: float
    current_a: float | None
    remaining_pct: float | None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {"voltage_v": _float(p, "voltage_v"), "current_a": _opt(_float, p, "current_a"), "remaining_pct": _opt(_float, p, "remaining_pct")}


@dataclass(frozen=True, kw_only=True)
class Gps(Value):
    """`fc.gps`: indoors normally `fix_type` 0."""

    TOPIC: ClassVar[str] = "fc.gps"
    STALE_AFTER_S: ClassVar[float | None] = 3.0
    fix_type: int
    satellites: int
    lat: float | None = None
    lon: float | None = None
    alt_msl_m: float | None = None
    hdop: float | None = None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {
            "fix_type": _int(p, "fix_type"), "satellites": _int(p, "satellites"),
            "lat": _opt(_float, p, "lat"), "lon": _opt(_float, p, "lon"), "alt_msl_m": _opt(_float, p, "alt_msl_m"), "hdop": _opt(_float, p, "hdop"),
        }  # fmt: skip


@dataclass(frozen=True, kw_only=True)
class FcEvent(Value):
    """`fc.event` (a STATUSTEXT). Events never go stale.

    `from_snapshot` is True for the one event seeded from the start-up `snapshot` (it happened before this program
    started: use `age_s` to judge how old); False for every live event.
    """

    TOPIC: ClassVar[str] = "fc.event"
    STALE_AFTER_S: ClassVar[float | None] = None
    severity: str
    text: str
    from_snapshot: bool = False

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {"severity": _str(p, "severity"), "text": _str(p, "text")}


# ---- tof -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Sector:
    """One horizontal sensor's sector in `tof.obstacles`. `min_m` is None when `valid` is False."""

    sensor: int | None
    yaw_deg: float
    width_deg: float
    min_m: float | None
    valid: bool
    max_m: float | None


@dataclass(frozen=True, kw_only=True)
class Obstacles(Value):
    """`tof.obstacles`: `sectors` of the horizontal sensors; `up_min_m` / `down_min_m` from the up / down sensors."""

    TOPIC: ClassVar[str] = "tof.obstacles"
    STALE_AFTER_S: ClassVar[float | None] = 0.5
    sectors: tuple[Sector, ...]
    min_range_m: float | None = None
    max_range_m: float | None = None
    band_m: float | None = None
    up_min_m: float | None = None
    down_min_m: float | None = None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        sectors = []
        for item in _list(p, "sectors"):
            if not isinstance(item, dict):
                raise ParseError("a sector is not an object")
            sectors.append(
                Sector(
                    sensor=_opt(_int, item, "sensor"),
                    yaw_deg=_float(item, "yaw_deg"),
                    width_deg=_float(item, "width_deg"),
                    min_m=_opt(_float, item, "min_m"),
                    valid=_bool(item, "valid"),
                    max_m=_opt(_float, item, "max_m"),
                )
            )
        return {
            "sectors": tuple(sectors),
            "min_range_m": _opt(_float, p, "min_range_m"),
            "max_range_m": _opt(_float, p, "max_range_m"),
            "band_m": _opt(_float, p, "band_m"),
            "up_min_m": _opt(_float, p, "up_min_m"),
            "down_min_m": _opt(_float, p, "down_min_m"),
        }


@dataclass(frozen=True)
class SensorHealth:
    """One sensor in `tof.health`. `state`: ok | missing | error | stale."""

    sensor: int
    channel: int
    yaw_deg: float | None
    state: str
    rate_hz: float | None
    res: int | None = None
    hz: float | None = None
    name: str | None = None


@dataclass(frozen=True, kw_only=True)
class TofHealth(Value):
    """`tof.health`: the state and measured rate of every enabled sensor."""

    TOPIC: ClassVar[str] = "tof.health"
    STALE_AFTER_S: ClassVar[float | None] = 3.0
    sensors: tuple[SensorHealth, ...]

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        sensors = []
        for item in _list(p, "sensors"):
            if not isinstance(item, dict):
                raise ParseError("a sensor entry is not an object")
            sensors.append(
                SensorHealth(
                    sensor=_int(item, "sensor"),
                    channel=_int(item, "channel"),
                    yaw_deg=_opt(_float, item, "yaw_deg"),
                    state=_str(item, "state"),
                    rate_hz=_opt(_float, item, "rate_hz"),
                    res=_opt(_int, item, "res"),
                    hz=_opt(_float, item, "hz"),
                    name=_opt(_str, item, "name"),
                )
            )
        return {"sensors": tuple(sensors)}


@dataclass(frozen=True, kw_only=True)
class TofFrame(Value):
    """`tof.frame`: one sensor's zones, row-major as the sensor delivers them (mm and ST status codes).

    `pose`, `fov_deg` and `max_range_m` (contract §5.1) let `swarm.tof.geometry` turn the zones into body-frame points;
    they are None when the service doesn't send them.
    """

    TOPIC: ClassVar[str] = "tof.frame"
    sensor: int
    channel: int
    yaw_deg: float | None
    res: int
    distance_mm: tuple[int, ...]
    status: tuple[int, ...]
    pose: dict[str, Any] | None = None
    fov_deg: tuple[float, ...] | None = None
    max_range_m: float | None = None
    min_range_m: float | None = None
    name: str | None = None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        res = _int(p, "res")
        distance_mm, status = _int_list(p, "distance_mm"), _int_list(p, "status")
        if len(distance_mm) != res * res or len(status) != res * res:
            raise ParseError(f"frame has {len(distance_mm)}/{len(status)} zones, expected {res * res}")
        fov = _opt(_list, p, "fov_deg")
        return {
            "sensor": _int(p, "sensor"),
            "channel": _int(p, "channel"),
            "yaw_deg": _opt(_float, p, "yaw_deg"),
            "res": res,
            "distance_mm": distance_mm,
            "status": status,
            "pose": _opt(_dict, p, "pose"),
            "fov_deg": None if fov is None else tuple(float(v) for v in fov),
            "max_range_m": _opt(_float, p, "max_range_m"),
            "min_range_m": _opt(_float, p, "min_range_m"),
            "name": _opt(_str, p, "name"),
        }


# ---- esp32 ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Esp32Service(ServiceHealth):
    TOPIC: ClassVar[str] = "esp32.service"
    STALE_AFTER_S: ClassVar[float | None] = 3.0


@dataclass(frozen=True, kw_only=True)
class Link(Value):
    """`esp32.link`: the UART link to the ESP32 and what the firmware reported in its hello.

    When `connected` is False the other fields may be None (nothing is known about the firmware).
    """

    TOPIC: ClassVar[str] = "esp32.link"
    STALE_AFTER_S: ClassVar[float | None] = 15.0  # every 5 s (and on change)
    connected: bool
    proto: int | None = None
    fw: str | None = None
    id: str | None = None  # the drone id the ESP32 reports
    mac: str | None = None
    caps: tuple[str, ...] = ()
    uptime_s: float | None = None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        caps = _lenient(_list, p, "caps") or []
        return {
            "connected": _bool(p, "connected"), "proto": _lenient(_int, p, "proto"), "fw": _lenient(_str, p, "fw"),
            "id": _lenient(_str, p, "id"), "mac": _lenient(_str, p, "mac"), "caps": tuple(c for c in caps if isinstance(c, str)),
            "uptime_s": _lenient(_float, p, "uptime_s"),
        }  # fmt: skip


@dataclass(frozen=True, kw_only=True)
class PeerState(Value):
    """`esp32.peer_state`: another drone's **drone state v1** (contract §8.1), information only.

    The fields `sv` ... `bat_pct` are read from `data`; each is None when the peer sent null (§8.1: `armed`, `mode`, `guided`,
    `alt_m`, `bat_pct` can be null), when it is missing, or when it has the wrong type (the data comes from another drone
    and must never drop the message). Unknown fields are ignored; a newer `sv` is kept in `data` / `raw`.

    Staleness: `age_s` = the `age_ms` the firmware measured when it received the state + the local age of this message;
    **`stale` = older than 1 s** (5 periods at the 5 Hz `state_hz`).
    **A peer's state is information. Never turn it into a command for this drone's FC** (contract §8).
    """

    TOPIC: ClassVar[str] = "esp32.peer_state"
    STALE_AFTER_S: ClassVar[float | None] = 1.0

    from_id: str  # the sender's drone id (`from` on the wire)
    age_ms: float
    data: dict[str, Any] = field(compare=False, hash=False)
    mac: str | None = None
    rssi_dbm: float | None = None
    sv: int | None = None
    drone_id: str | None = None  # `id` in the state
    fc: bool | None = None
    armed: bool | None = None
    mode: str | None = None
    guided: bool | None = None
    alt_m: float | None = None
    bat_pct: int | None = None

    @property
    def age_s(self) -> float:
        return max(0.0, self.age_ms / 1000.0 + (bus.now_ms() - self.ts_ms) / 1000.0)

    @property
    def stale(self) -> bool:
        return self.age_s > self.STALE_AFTER_S  # type: ignore[operator]

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        data = _dict(p, "data")
        return {
            "from_id": _str(p, "from"), "age_ms": _float(p, "age_ms"), "data": data, "mac": _lenient(_str, p, "mac"),
            "rssi_dbm": _lenient(_float, p, "rssi_dbm"), "sv": _lenient(_int, data, "sv"), "drone_id": _lenient(_str, data, "id"),
            "fc": _lenient(_bool, data, "fc"), "armed": _lenient(_bool, data, "armed"), "mode": _lenient(_str, data, "mode"),
            "guided": _lenient(_bool, data, "guided"), "alt_m": _lenient(_float, data, "alt_m"), "bat_pct": _lenient(_int, data, "bat_pct"),
        }  # fmt: skip


@dataclass(frozen=True)
class Peer:
    """One drone of the mesh, as `esp32.peers` lists it, with its latest state v1 merged in (`state_v1`, may be None).

    `state` is the firmware's "active" or "lost". `age_s` / `stale` are those of the `esp32.peers` message (3 s); the
    state's own freshness is `state_v1.stale` (1 s). A peer known only from `esp32.peer_state` (before the next `peers`
    message) has `from_state=True`, `state` "active" while its state is fresh and "lost" once it is stale.
    """

    id: str
    mac: str | None
    rssi_dbm: float | None
    last_seen_s: float | None
    state: str
    state_v1: PeerState | None = None
    ts_ms: int = 0
    from_state: bool = False

    @property
    def age_s(self) -> float:
        return max(0.0, (bus.now_ms() - self.ts_ms) / 1000.0)

    @property
    def stale(self) -> bool:
        return (bus.now_ms() - self.ts_ms) / 1000.0 > Peers.STALE_AFTER_S  # type: ignore[operator]


@dataclass(frozen=True, kw_only=True)
class Peers(Value):
    """`esp32.peers`: the firmware's peer table (without the states: `drone.esp32.peers` merges those in)."""

    TOPIC: ClassVar[str] = "esp32.peers"
    STALE_AFTER_S: ClassVar[float | None] = 3.0  # 1 Hz
    peers: tuple[Peer, ...]

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        peers = []
        for item in _list(p, "peers"):
            if not isinstance(item, dict):
                raise ParseError("a peer is not an object")
            peers.append(
                Peer(
                    id=_str(item, "id"), mac=_lenient(_str, item, "mac"), rssi_dbm=_lenient(_float, item, "rssi_dbm"),
                    last_seen_s=_lenient(_float, item, "last_seen_s"), state=_str(item, "state"), ts_ms=_int(p, "ts_ms"),
                )
            )  # fmt: skip
        return {"peers": tuple(peers)}


@dataclass(frozen=True, kw_only=True)
class Message(Value):
    """`esp32.rx`: a message another drone sent to this one (or broadcast). Never stale: it is a fact, not a state.

    **Information only** (contract §8): never turn `data` into a command for this drone's FC.
    """

    TOPIC: ClassVar[str] = "esp32.rx"
    STALE_AFTER_S: ClassVar[float | None] = None
    from_id: str  # the sender's drone id (`from` on the wire)
    seq: int
    data: dict[str, Any] = field(compare=False, hash=False)
    mac: str | None = None
    rssi_dbm: float | None = None
    to: str | None = None  # "*" for a broadcast, else this drone's id (UART v2 §8.2), when the service sends it

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {
            "from_id": _str(p, "from"), "seq": _int(p, "seq"), "data": _dict(p, "data"), "mac": _lenient(_str, p, "mac"),
            "rssi_dbm": _lenient(_float, p, "rssi_dbm"), "to": _lenient(_str, p, "to"),
        }  # fmt: skip


@dataclass(frozen=True, kw_only=True)
class TxResult(Value):
    """`esp32.tx`: the result of one `send`. A unicast `ok` means MAC-acknowledged; a broadcast `ok` only "transmitted".

    `reason` is None when `ok`, else the firmware's reason (`no_peer`, `tx_fail`, `too_big`, `queue_full`, ...).
    """

    TOPIC: ClassVar[str] = "esp32.tx"
    STALE_AFTER_S: ClassVar[float | None] = None
    seq: int
    to: str | None
    ok: bool
    reason: str | None = None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        return {"seq": _int(p, "seq"), "to": _lenient(_str, p, "to"), "ok": _bool(p, "ok"), "reason": _lenient(_str, p, "reason")}


@dataclass(frozen=True, kw_only=True)
class Esp32Status(Value):
    """`esp32.status`: the firmware counters. A counter the firmware doesn't report is None."""

    TOPIC: ClassVar[str] = "esp32.status"
    STALE_AFTER_S: ClassVar[float | None] = 15.0  # every 5 s
    tx_ok: int | None = None
    tx_fail: int | None = None
    rx: int | None = None
    uart_drops: int | None = None
    state_stale: int | None = None
    channel: int | None = None
    tx_power_dbm: float | None = None

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {k: _lenient(_int, p, k) for k in ("tx_ok", "tx_fail", "rx", "uart_drops", "state_stale", "channel")}
        out["tx_power_dbm"] = _lenient(_float, p, "tx_power_dbm")
        return out


# ---- UWB (track E: U5, contract docs/contracts/uwb_ranging.md §6, §7) -------------------------------------------------


@dataclass(frozen=True)
class Range:
    """The distance to one peer, from `esp32.ranges`. **Information only: a range never moves the drone** (uwb_ranging.md §1).

    `age_ms` is what the firmware says (how old its measurement was when it sent the line) **plus** the local age of the
    message, so it keeps growing while no new line arrives. `stale` is true when either that total age is over 1000 ms (the
    firmware's own validity window for a range, §6.2) or the message is older than its `stale_after_ms` (3000 // report_hz).
    """

    peer: str
    distance_m: float
    quality: int  # 0..100
    reported_age_ms: float  # `age_ms` as the firmware sent it
    ts_ms: int  # when swarm-comm published the message
    stale_after_ms: int

    VALID_MS: ClassVar[int] = 1000  # §6.2: one entry per peer with a valid range younger than 1 s

    @property
    def message_age_ms(self) -> float:
        return max(0.0, float(bus.now_ms() - self.ts_ms))

    @property
    def age_ms(self) -> float:
        return self.reported_age_ms + self.message_age_ms

    @property
    def age_s(self) -> float:
        return self.age_ms / 1000.0

    @property
    def stale(self) -> bool:
        return self.age_ms > self.VALID_MS or self.message_age_ms > self.stale_after_ms


@dataclass(frozen=True, kw_only=True)
class Ranges(Value):
    """`esp32.ranges`: one message per UART `ranges` line (the newest one is the current set of ranges)."""

    TOPIC: ClassVar[str] = "esp32.ranges"
    STALE_AFTER_S: ClassVar[float | None] = 3.0  # the longest case (report_hz 1); each message carries its own `stale_after_ms`
    ranges: tuple[Range, ...]
    stale_after_ms: int

    @property
    def stale(self) -> bool:
        return (bus.now_ms() - self.ts_ms) > self.stale_after_ms

    @classmethod
    def _fields(cls, p: dict[str, Any]) -> dict[str, Any]:
        stale_after_ms = _int(p, "stale_after_ms")
        if stale_after_ms <= 0:
            raise ParseError("stale_after_ms must be positive")
        ts_ms = _int(p, "ts_ms")
        entries = []
        for item in _list(p, "ranges"):
            if not isinstance(item, dict):
                continue
            try:  # the entries come from another process: a bad one is skipped, the others are kept
                peer, distance, quality, age = _str(item, "peer"), _float(item, "distance_m"), _int(item, "quality"), _float(item, "age_ms")
            except ParseError:
                continue
            entries.append(Range(peer=peer, distance_m=distance, quality=quality, reported_age_ms=age, ts_ms=ts_ms, stale_after_ms=stale_after_ms))
        return {"ranges": tuple(entries), "stale_after_ms": stale_after_ms}


@dataclass(frozen=True, kw_only=True)
class UwbStatus(Value):
    """The `uwb` object of `esp32.status` (uwb_ranging.md §6.3). Its age and staleness are those of `esp32.status` (15 s).

    `state` is "absent", "init", "ready", "ranging" or "error"; fields the firmware did not send are None. The whole
    object as received is `raw` (unknown fields stay reachable there).
    """

    TOPIC: ClassVar[str] = "esp32.status"
    STALE_AFTER_S: ClassVar[float | None] = 15.0
    state: str
    dev_id: str | None = None
    participants: int | None = None
    ok: int | None = None
    fail: int | None = None
    outlier: int | None = None
    sched_age_ms: int | None = None

    @classmethod
    def from_status(cls, status: Value) -> UwbStatus | None:
        """The UWB status of an `esp32.status` value, or None when the firmware sends none (or it is unusable)."""
        raw = status.raw.get("uwb")
        if not isinstance(raw, dict):
            return None
        try:
            state = _str(raw, "state")
        except ParseError:
            return None
        fields = {k: _lenient(_int, raw, k) for k in ("participants", "ok", "fail", "outlier", "sched_age_ms")}
        return cls(ts_ms=status.ts_ms, raw=raw, state=state, dev_id=_lenient(_str, raw, "dev_id"), **fields)


# ---- registry ------------------------------------------------------------------------------------------------------

TYPES: dict[str, type[Value]] = {
    cls.TOPIC: cls
    for cls in (
        FcStatus, Attitude, Position, LidarAltitude, Flow, Battery, Gps, FcEvent, FcService,
        TofFrame, Obstacles, TofHealth, TofService,
        Link, Peers, Message, PeerState, TxResult, Esp32Status, Esp32Service, Ranges,
    )
}  # fmt: skip


def parse(topic: str, payload: Any) -> Value | None:
    """The typed value of a message, None for a topic this version doesn't know. Raises `ParseError` for a bad payload."""
    cls = TYPES.get(topic)
    return None if cls is None else cls.from_payload(payload)


def stale_after_s(topic: str) -> float | None:
    """The staleness limit of `topic` in seconds (None: never stale; KeyError: unknown topic)."""
    return TYPES[topic].STALE_AFTER_S
