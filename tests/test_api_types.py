"""swarm.api.types: parsing (unknown fields ignored, bad payloads rejected) and staleness against the contract table."""

import pytest

from fake_services import ClockMs, esp32_payloads, fc_payloads, status_payload, tof_payloads
from swarm import bus
from swarm.api import types


@pytest.fixture
def clock(monkeypatch):
    clock = ClockMs()
    monkeypatch.setattr(bus, "now_ms", clock)
    return clock


def payloads():
    return {**fc_payloads(), **tof_payloads(), **esp32_payloads()}


def test_every_fc_tof_and_esp32_topic_parses_into_its_type(clock):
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
    "esp32.link": 15.0, "esp32.peers": 3.0, "esp32.peer_state": 1.0, "esp32.status": 15.0, "esp32.service": 3.0, "esp32.rx": None, "esp32.tx": None, "esp32.ranges": 3.0,  # track E: U5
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


@pytest.mark.parametrize("topic", ["fc.event", "esp32.rx", "esp32.tx"])
def test_events_never_go_stale(clock, topic):
    event = types.parse(topic, payloads()[topic])
    clock.advance(3600)
    assert event.age_s == 3600.0 and not event.stale


def test_age_is_never_negative(clock):
    value = types.parse("fc.status", payloads()["fc.status"])
    clock.now -= 5000  # a ts_ms from the future
    assert value.age_s == 0.0 and not value.stale


# fc.status when the FC is disconnected (N8a review, should-fix) -------------------------------------------------------


@pytest.mark.parametrize("nulls", [{"armed": None, "mode": None, "guided": None}, {"armed": None, "mode": None}, {}])
def test_a_disconnected_status_with_null_fields_is_kept(clock, nulls):
    payload = status_payload(connected=False, **nulls)
    for key in ("armed", "mode", "guided"):
        if key not in nulls:
            payload.pop(key)  # also: the fields missing altogether
    status = types.parse("fc.status", payload)
    assert status.connected is False and status.armed is None and status.mode is None and status.guided is False


def test_a_disconnected_status_never_reports_guided_and_ignores_malformed_fields(clock):
    payload = status_payload(connected=False, guided=True, armed="maybe", mode=7)  # nothing from a dead FC can be trusted
    status = types.parse("fc.status", payload)
    assert (status.connected, status.armed, status.mode, status.guided) == (False, None, None, False)


@pytest.mark.parametrize("key", ["armed", "mode", "guided"])
def test_a_connected_status_with_a_null_or_missing_field_is_dropped(clock, key):
    for mutate in (lambda p: p.update({key: None}), lambda p: p.pop(key)):
        payload = status_payload(connected=True)
        mutate(payload)
        with pytest.raises(types.ParseError):
            types.parse("fc.status", payload)


# esp32 types ------------------------------------------------------------------------------------------------------


def test_esp32_typed_fields(clock):
    link = types.parse("esp32.link", payloads()["esp32.link"])
    assert (link.connected, link.proto, link.fw, link.id, link.caps, link.uptime_s) == (True, 2, "0.2.0", "DRONE_1", ("mesh", "ota"), 42.0)
    peers = types.parse("esp32.peers", payloads()["esp32.peers"])
    assert [(p.id, p.state, p.rssi_dbm, p.last_seen_s) for p in peers.peers] == [("DRONE_2", "active", -52.0, 0.2), ("DRONE_3", "lost", -80.0, 12.0)]
    assert all(p.state_v1 is None for p in peers.peers)
    message = types.parse("esp32.rx", payloads()["esp32.rx"])
    assert (message.from_id, message.seq, message.data, message.rssi_dbm) == ("DRONE_2", 1, {"hello": 1}, -52.0)
    tx = types.parse("esp32.tx", payloads()["esp32.tx"])
    assert (tx.seq, tx.to, tx.ok, tx.reason) == (1, "DRONE_2", True, None)
    status = types.parse("esp32.status", payloads()["esp32.status"])
    assert (status.tx_ok, status.tx_fail, status.rx, status.channel, status.tx_power_dbm) == (10, 1, 25, 1, 19.5)


def test_esp32_link_when_the_esp32_is_not_connected_keeps_the_message(clock):
    from fake_services import esp32_link_payload

    link = types.parse("esp32.link", esp32_link_payload(connected=False))
    assert link.connected is False and link.fw is None and link.caps == () and link.uptime_s is None


def test_peer_state_v1_fields_may_be_null_and_unknown_ones_are_ignored(clock):
    from fake_services import drone_state_v1, esp32_peer_state_payload

    data = drone_state_v1(armed=None, mode=None, guided=None, alt_m=None, bat_pct=None, future_field=[1], sv=2)
    state = types.parse("esp32.peer_state", esp32_peer_state_payload(data=data))
    assert (state.armed, state.mode, state.guided, state.alt_m, state.bat_pct) == (None, None, None, None, None)
    assert state.fc is True and state.sv == 2 and state.drone_id == "DRONE_2"
    assert state.data["future_field"] == [1] and state.raw["data"]["sv"] == 2  # a newer sv stays reachable
    assert not hasattr(state, "future_field")


def test_peer_state_with_wrong_typed_state_fields_is_kept_with_none(clock):
    from fake_services import drone_state_v1, esp32_peer_state_payload

    state = types.parse("esp32.peer_state", esp32_peer_state_payload(data=drone_state_v1(armed="yes", alt_m="high", bat_pct=True)))
    assert (state.armed, state.alt_m, state.bat_pct) == (None, None, None) and state.mode == "STABILIZE"
    empty = types.parse("esp32.peer_state", esp32_peer_state_payload(data={}))
    assert empty.sv is None and empty.armed is None


@pytest.mark.parametrize(
    "mutate",
    [lambda p: p.pop("from"), lambda p: p.pop("age_ms"), lambda p: p.update(data=[1]), lambda p: p.pop("data"), lambda p: p.update(age_ms="x")],
)
def test_bad_peer_state_payloads_raise_parse_error(clock, mutate):
    payload = payloads()["esp32.peer_state"]
    mutate(payload)
    with pytest.raises(types.ParseError):
        types.parse("esp32.peer_state", payload)


@pytest.mark.parametrize(
    ("topic", "mutate"),
    [
        ("esp32.rx", lambda p: p.pop("seq")), ("esp32.rx", lambda p: p.update(data="text")), ("esp32.tx", lambda p: p.pop("ok")),
        ("esp32.tx", lambda p: p.update(seq=True)), ("esp32.link", lambda p: p.pop("connected")), ("esp32.peers", lambda p: p.update(peers=[1])),
        ("esp32.peers", lambda p: p["peers"][0].pop("state")), ("esp32.peers", lambda p: p.pop("peers")),
    ],
)  # fmt: skip
def test_bad_esp32_payloads_raise_parse_error(clock, topic, mutate):
    payload = payloads()[topic]
    mutate(payload)
    with pytest.raises(types.ParseError):
        types.parse(topic, payload)


def test_peer_state_staleness_is_age_ms_plus_the_local_age_with_a_1_s_limit(clock):
    from fake_services import esp32_peer_state_payload

    state = types.parse("esp32.peer_state", esp32_peer_state_payload(age_ms=400))
    assert state.age_s == pytest.approx(0.4) and not state.stale  # old already when it was received
    clock.advance(0.5)
    assert state.age_s == pytest.approx(0.9) and not state.stale
    clock.advance(0.2)
    assert state.age_s == pytest.approx(1.1) and state.stale
    assert types.parse("esp32.peer_state", esp32_peer_state_payload(age_ms=1500)).stale  # stale on arrival
