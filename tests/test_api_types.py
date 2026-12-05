"""swarm.api.types: parsing (unknown fields ignored, bad payloads rejected) and staleness against the contract table."""

import pytest

from fake_services import ClockMs, fc_payloads, tof_payloads
from swarm import bus
from swarm.api import types


@pytest.fixture
def clock(monkeypatch):
    clock = ClockMs()
    monkeypatch.setattr(bus, "now_ms", clock)
    return clock


def payloads():
    return {**fc_payloads(), **tof_payloads()}


def test_every_fc_and_tof_topic_parses_into_its_type(clock):
    for topic, payload in payloads().items():
        value = types.parse(topic, payload)
        assert type(value) is types.TYPES[topic]
        assert value.ts_ms == payload["ts_ms"]
        assert value.raw is payload
        assert value.age_s == 0.0 and not value.stale


def test_typed_fields(clock):
    status = types.parse("fc.status", payloads()["fc.status"])
    assert (status.mode, status.armed, status.guided, status.connected, status.control_mode) == ("GUIDED", True, True, True, "pilot")
    assert status.limits["max_speed_mps"] == 0.5 and status.lease is None
    battery = types.parse("fc.battery", payloads()["fc.battery"])
    assert (battery.voltage_v, battery.current_a, battery.remaining_pct) == (15.8, None, 77.0)
    obstacles = types.parse("tof.obstacles", payloads()["tof.obstacles"])
    assert obstacles.sectors[1].yaw_deg == 90.0 and obstacles.sectors[0].min_m == 1.0 and obstacles.up_min_m == 2.0
    assert obstacles.down_min_m is None
    health = types.parse("tof.health", payloads()["tof.health"])
    assert [s.state for s in health.sensors] == ["ok"] * 5 and health.sensors[0].rate_hz == 9.6
    frame = types.parse("tof.frame", payloads()["tof.frame"])
    assert frame.res == 4 and len(frame.distance_mm) == 16 and frame.pose["pos_m"] == [0.0, 0.0, 0.0]


def test_unknown_fields_are_ignored_and_stay_in_raw(clock):
    payload = payloads()["tof.obstacles"]  # carries extra_future_field
    payload["sectors"][0]["future_sector_field"] = "x"
    value = types.parse("tof.obstacles", payload)
    assert value.raw["extra_future_field"] == 1
    assert not hasattr(value, "extra_future_field")


def test_unknown_topic_is_none():
    assert types.parse("fc.something_new", {"v": 1, "ts_ms": 1}) is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("ts_ms"),
        lambda p: p.pop("v"),
        lambda p: p.update(v=2),
        lambda p: p.pop("mode"),
        lambda p: p.update(armed="yes"),
        lambda p: p.update(connected=1),
    ],
)
def test_bad_status_payloads_raise_parse_error(clock, mutate):
    payload = payloads()["fc.status"]
    mutate(payload)
    with pytest.raises(types.ParseError):
        types.parse("fc.status", payload)


def test_non_object_payload_and_bad_frames_raise(clock):
    with pytest.raises(types.ParseError):
        types.parse("fc.status", [1, 2])
    frame = payloads()["tof.frame"]
    frame["distance_mm"] = frame["distance_mm"][:-1]
    with pytest.raises(types.ParseError, match="zones"):
        types.parse("tof.frame", frame)
    obstacles = payloads()["tof.obstacles"]
    obstacles["sectors"].append("not an object")
    with pytest.raises(types.ParseError):
        types.parse("tof.obstacles", obstacles)
    attitude = payloads()["fc.attitude"]
    attitude["roll"] = True  # a bool is not a number
    with pytest.raises(types.ParseError):
        types.parse("fc.attitude", attitude)


def test_optional_fields_may_be_missing_or_null(clock):
    payload = {"v": 1, "ts_ms": bus.now_ms(), "voltage_v": 12.0}
    battery = types.parse("fc.battery", payload)
    assert battery.current_a is None and battery.remaining_pct is None
    status = payloads()["fc.status"]
    for key in ("system_status", "control_mode", "lease", "limits"):
        status.pop(key)
    parsed = types.parse("fc.status", status)
    assert parsed.lease is None and parsed.limits == {} and parsed.control_mode is None


# staleness: contract §2 (3 x the period, at least 1 s) and §5 (tof.obstacles 0.5 s) ----------------------------------

STALE_TABLE = {
    "fc.status": 1.5, "fc.attitude": 1.0, "fc.local_position": 1.0, "fc.lidar_altitude": 1.0, "fc.flow": 1.0, "fc.battery": 3.0,
    "fc.gps": 3.0, "fc.event": None, "fc.service": 3.0, "tof.frame": 1.0, "tof.obstacles": 0.5, "tof.health": 3.0, "tof.service": 3.0,
}  # fmt: skip


def test_the_staleness_table_matches_the_contract():
    assert {t: types.stale_after_s(t) for t in types.TYPES} == STALE_TABLE
    for topic, limit in STALE_TABLE.items():
        assert limit is None or limit >= types.MIN_STALE_AFTER_S or topic == "tof.obstacles"


@pytest.mark.parametrize("topic", [t for t, limit in STALE_TABLE.items() if limit is not None])
def test_age_and_stale_follow_the_clock(clock, topic):
    value = types.parse(topic, payloads()[topic])
    limit = STALE_TABLE[topic]
    clock.advance(limit - 0.1)
    assert value.age_s == pytest.approx(limit - 0.1) and not value.stale
    clock.advance(0.2)
    assert value.age_s == pytest.approx(limit + 0.1) and value.stale


def test_events_never_go_stale(clock):
    event = types.parse("fc.event", payloads()["fc.event"])
    clock.advance(3600)
    assert event.age_s == 3600.0 and not event.stale


def test_age_is_never_negative(clock):
    value = types.parse("fc.status", payloads()["fc.status"])
    clock.now -= 5000  # a ts_ms from the future
    assert value.age_s == 0.0 and not value.stale
