"""swarm.comm.state: the drone state v1 (docs/contracts/swarm_bus.md §8.1) built from this drone's fc.* topics."""

import json

import pytest

from swarm.comm import state

NOW = 5_000_000


def status(ts=NOW, **over):
    return {"v": 1, "ts_ms": ts, "connected": True, "armed": False, "mode": "STABILIZE", "guided": False, "system_status": "STANDBY",
            "control_mode": "pilot", "lease": None, "limits": {}, **over}  # fmt: skip


def lidar(ts=NOW, **over):
    return {"v": 1, "ts_ms": ts, "altitude_m": 0.5234, "min_m": 0.05, "max_m": 8.0, "valid": True, **over}


def battery(ts=NOW, **over):
    return {"v": 1, "ts_ms": ts, "voltage_v": 15.8, "current_a": None, "remaining_pct": 77, **over}


def latest(**over):
    data = {"fc.status": status(), "fc.lidar_altitude": lidar(), "fc.battery": battery()}
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


NO_FC = {"sv": 1, "id": "DRONE_1", "fc": False, "armed": None, "mode": None, "guided": None, "alt_m": None, "bat_pct": None}


def test_fresh_fc_data_fills_every_field():
    assert state.build("DRONE_1", latest(), NOW) == {
        "sv": 1, "id": "DRONE_1", "fc": True, "armed": False, "mode": "STABILIZE", "guided": False, "alt_m": 0.52, "bat_pct": 77,
    }  # fmt: skip


def test_the_state_has_exactly_the_contract_fields_in_the_documented_order():
    assert list(state.build("DRONE_1", latest(), NOW)) == ["sv", "id", "fc", "armed", "mode", "guided", "alt_m", "bat_pct"]


def test_an_armed_guided_drone_is_reported_as_it_is():
    built = state.build("DRONE_2", latest(**{"fc.status": status(armed=True, mode="GUIDED", guided=True)}), NOW)
    assert (built["id"], built["armed"], built["mode"], built["guided"]) == ("DRONE_2", True, "GUIDED", True)


def test_stale_fc_status_means_fc_false_and_every_other_field_null():
    stale = latest(**{"fc.status": status(ts=NOW - 1501)})
    assert state.build("DRONE_1", stale, NOW) == NO_FC  # swarm-fc stopped publishing: nothing of the old state survives
    assert state.build("DRONE_1", latest(**{"fc.status": status(ts=NOW - 1500)}), NOW)["fc"] is True  # exactly at the limit is still fresh


def test_swarm_fc_down_never_published_anything():
    assert state.build("DRONE_1", {}, NOW) == NO_FC


def test_a_disconnected_fc_is_fc_false_with_nulls_even_with_fresh_messages():
    built = state.build("DRONE_1", latest(**{"fc.status": status(connected=False, armed=True, mode="GUIDED", guided=True)}), NOW)
    assert built == NO_FC  # fresh lidar and battery are not reported either: the fc is not there


def test_invalid_lidar_gives_null_alt():
    for payload in (lidar(valid=False), lidar(altitude_m=None), lidar(altitude_m="1.0"), lidar(altitude_m=float("nan")), None):
        assert state.build("DRONE_1", latest(**{"fc.lidar_altitude": payload}), NOW)["alt_m"] is None
    assert state.build("DRONE_1", latest(**{"fc.lidar_altitude": lidar(ts=NOW - 1001)}), NOW)["alt_m"] is None  # stale lidar (1 s)
    assert state.build("DRONE_1", latest(**{"fc.lidar_altitude": lidar(altitude_m=0.0049)}), NOW)["alt_m"] == 0.0


def test_alt_is_rounded_to_a_centimetre():
    assert state.build("DRONE_1", latest(**{"fc.lidar_altitude": lidar(altitude_m=1.2349)}), NOW)["alt_m"] == 1.23
    assert state.build("DRONE_1", latest(**{"fc.lidar_altitude": lidar(altitude_m=1.236)}), NOW)["alt_m"] == 1.24


def test_battery_percentage_is_an_int_or_null():
    assert state.build("DRONE_1", latest(**{"fc.battery": battery(remaining_pct=76.6)}), NOW)["bat_pct"] == 77
    assert state.build("DRONE_1", latest(**{"fc.battery": battery(remaining_pct=None)}), NOW)["bat_pct"] is None
    assert state.build("DRONE_1", latest(**{"fc.battery": battery(remaining_pct=True)}), NOW)["bat_pct"] is None
    assert state.build("DRONE_1", latest(**{"fc.battery": battery(ts=NOW - 3001)}), NOW)["bat_pct"] is None  # stale after 3 s
    assert state.build("DRONE_1", latest(**{"fc.battery": battery(ts=NOW - 2999)}), NOW)["bat_pct"] == 77
    assert state.build("DRONE_1", latest(**{"fc.battery": None}), NOW)["bat_pct"] is None


def test_wrong_types_in_the_status_become_nulls_not_errors():
    built = state.build("DRONE_1", latest(**{"fc.status": status(armed="yes", mode=7, guided=1)}), NOW)
    assert (built["fc"], built["armed"], built["mode"], built["guided"]) == (True, None, None, None)
    assert state.build("DRONE_1", {"fc.status": "garbage"}, NOW) == NO_FC
    assert state.build("DRONE_1", {"fc.status": {"connected": True}}, NOW) == NO_FC  # no ts_ms: cannot be called fresh
    assert state.build("DRONE_1", {"fc.status": status(ts=True)}, NOW) == NO_FC


def test_a_timestamp_from_the_future_counts_as_fresh():
    assert state.build("DRONE_1", latest(**{"fc.status": status(ts=NOW + 50)}), NOW)["fc"] is True


@pytest.mark.parametrize("payload", [state.build("DRONE_1", latest(), NOW), NO_FC])
def test_the_normal_state_is_about_a_hundred_bytes(payload):
    assert state.encoded_size(payload) <= 120
    assert state.fit(payload) is payload


def test_an_oversized_state_loses_its_mode_text_and_a_hopeless_one_is_not_sent():
    long_mode = "M" * 200
    built = state.build("DRONE_1", latest(**{"fc.status": status(mode=long_mode)}), NOW)
    assert state.encoded_size(built) > state.MAX_STATE_BYTES
    fitted = state.fit(built)
    assert fitted is not None and fitted["mode"] is None and fitted["fc"] is True and state.encoded_size(fitted) <= state.MAX_STATE_BYTES
    assert state.fit({**built, "id": "X" * 400}) is None


def test_the_size_rule_is_compact_utf8_json_like_the_api():
    assert state.encoded_size({"t": "é"}) == len('{"t":"é"}'.encode()) == 10  # é is two bytes
    assert state.encoded_size({"a": 1, "b": [1, 2]}) == len(json.dumps({"a": 1, "b": [1, 2]}, separators=(",", ":")))
