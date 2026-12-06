"""swarm.comm.uart: peer parts (UART §8.1a), payload conversions (bus §8), the data limit and the port client."""

import json
import time

import pytest
from fake_esp32 import FakeEsp32, Mode, fake_device  # noqa: F401

from swarm.comm import uart
from swarm.esp32 import protocol

# ---- the peers reply in numbered parts -----------------------------------------------------------------------------------


def line(part, parts, peers, rid=7):
    return {"evt": "peers", "part": part, "parts": parts, "peers": peers, "rid": rid}


def entry(n, state="active"):
    return {"id": f"DRONE_{n}", "mac": f"24:6F:28:00:00:{n:02X}", "rssi": -40 - n, "last_seen_ms": 100 * n, "state": state}


def test_parts_in_order_are_merged_when_the_last_one_arrives():
    parts = uart.PeerParts()
    parts.begin(7)
    assert parts.add(line(1, 3, [entry(1), entry(2)])) is None
    assert parts.add(line(2, 3, [entry(3)])) is None
    assert parts.add(line(3, 3, [entry(4, "lost")])) == [entry(1), entry(2), entry(3), entry(4, "lost")]


def test_parts_arriving_out_of_order_are_merged_in_part_order():
    parts = uart.PeerParts()
    parts.begin(7)
    parts.add(line(2, 2, [entry(2)]))
    assert parts.add(line(1, 2, [entry(1)])) == [entry(1), entry(2)]


def test_a_table_in_one_line_and_an_empty_table_are_part_1_of_1():
    parts = uart.PeerParts()
    parts.begin(7)
    assert parts.add(line(1, 1, [entry(1)])) == [entry(1)]
    parts.begin(8)
    assert parts.add(line(1, 1, [], rid=8)) == []


def test_a_missing_part_never_completes_and_the_next_request_says_which():
    parts = uart.PeerParts()
    parts.begin(7)
    parts.add(line(1, 3, [entry(1)]))
    assert parts.add(line(3, 3, [entry(3)])) is None
    assert parts.begin(8) == "parts [2] of 3 never arrived"
    assert parts.begin(9) == "no reply"  # request 8 got nothing at all


def test_a_duplicate_part_ruins_the_reply_even_when_the_rest_arrives():
    parts = uart.PeerParts()
    parts.begin(7)
    parts.add(line(1, 2, [entry(1)]))
    assert parts.add(line(1, 2, [entry(1)])) is None
    assert parts.add(line(2, 2, [entry(2)])) is None  # dropped: the reply was given up
    assert "arrived twice" in parts.begin(8)
    assert parts.add(line(1, 1, [entry(1)], rid=8)) == [entry(1)]  # the next request starts clean


@pytest.mark.parametrize("bad", [line(0, 2, []), line(3, 2, []), line(1, 0, []), line(1, 17, []), line("1", 2, []), line(1.0, 2, []),
                                 {"evt": "peers", "part": 1, "parts": 1, "rid": 7}, line(1, 1, "nope"), line(True, 1, [])])
def test_an_out_of_range_or_malformed_part_ruins_the_reply(bad):
    parts = uart.PeerParts()
    parts.begin(7)
    assert parts.add(bad) is None
    assert parts.reason is not None
    assert parts.add(line(1, 1, [entry(1)])) is None  # nothing is accepted any more for this request


def test_the_part_count_must_not_change_within_one_reply():
    parts = uart.PeerParts()
    parts.begin(7)
    parts.add(line(1, 2, [entry(1)]))
    assert parts.add(line(2, 3, [entry(2)])) is None and "changed" in parts.reason


def test_lines_of_another_request_or_without_a_rid_are_ignored():
    parts = uart.PeerParts()
    parts.begin(8)
    assert parts.add(line(1, 1, [entry(1)], rid=7)) is None and parts.reason is None  # a late reply to request 7
    no_rid = line(1, 1, [entry(1)])
    del no_rid["rid"]
    assert parts.add(no_rid) is None and parts.reason is None
    assert parts.add(line(1, 1, [entry(2)], rid=8)) == [entry(2)]


def test_a_finished_reply_ignores_late_duplicates():
    parts = uart.PeerParts()
    parts.begin(7)
    assert parts.add(line(1, 1, [entry(1)])) == [entry(1)]
    assert parts.add(line(1, 1, [entry(1)])) is None and parts.begin(8) is None


# ---- conversions ---------------------------------------------------------------------------------------------------------


def test_peer_entries_are_converted_to_the_bus_units():
    assert uart.peer_entry(entry(2)) == {"id": "DRONE_2", "mac": "24:6F:28:00:00:02", "rssi_dbm": -42, "last_seen_s": 0.2, "state": "active"}
    assert uart.peer_entry({"id": "A", "state": "lost", "last_seen_ms": 12345})["last_seen_s"] == 12.345
    assert uart.peer_entry({"id": "A", "state": "lost"}) == {"id": "A", "mac": None, "rssi_dbm": None, "last_seen_s": None, "state": "lost"}


@pytest.mark.parametrize("bad", [None, [], {"state": "active"}, {"id": 3, "state": "active"}, {"id": "A", "state": "gone"}, {"id": "A"}])
def test_a_malformed_peer_entry_drops_the_whole_table(bad):
    assert uart.peer_entry(bad) is None
    assert uart.peer_table([entry(1), bad]) is None


def test_the_link_fields_convert_uptime_and_default_the_caps_of_v1():
    info = {"evt": "info", "proto": 2, "caps": ["ota", "mesh"], "fw": "edad59c", "id": "DRONE_1", "mac": "8C:94:DF:8F:36:08", "uptime_ms": 12345}
    assert uart.link_fields(info) == {"connected": True, "proto": 2, "fw": "edad59c", "id": "DRONE_1", "mac": "8C:94:DF:8F:36:08",
                                      "caps": ["ota", "mesh"], "uptime_s": 12.345}  # fmt: skip
    assert uart.link_fields({"proto": 1, "fw": "a92b660", "id": "", "mac": "x"})["caps"] == ["ota"]


def test_mesh_needs_proto_2_and_the_mesh_cap():
    assert uart.has_mesh({"proto": 2, "caps": ["ota", "mesh"]})
    assert not uart.has_mesh({"proto": 2, "caps": ["ota"]})
    assert not uart.has_mesh({"proto": 1})
    assert not uart.has_mesh({"proto": 1, "caps": ["ota", "mesh"]})


def test_rx_keeps_to_and_renames_rssi():
    event = {"evt": "rx", "from": "DRONE_2", "to": "DRONE_1", "mac": "24:6F:28:00:00:02", "rssi": -57, "seq": 12, "data": {"hello": 1}}
    assert uart.rx_payload(event) == {"from": "DRONE_2", "mac": "24:6F:28:00:00:02", "rssi_dbm": -57, "seq": 12, "data": {"hello": 1}, "to": "DRONE_1"}
    assert uart.rx_payload({k: v for k, v in event.items() if k != "to"}).get("to") is None
    for broken in ({**event, "data": [1]}, {**event, "from": 1}, {**event, "seq": "1"}, {**event, "seq": True}):
        assert uart.rx_payload(broken) is None


def test_peer_state_is_published_as_received_with_the_rssi_renamed():
    event = {"evt": "peer_state", "from": "DRONE_2", "mac": "24:6F:28:00:00:02", "rssi": -60, "age_ms": 35, "data": {"sv": 1, "fc": True}}
    assert uart.peer_state_payload(event) == {"from": "DRONE_2", "mac": "24:6F:28:00:00:02", "rssi_dbm": -60, "age_ms": 35, "data": {"sv": 1, "fc": True}}
    assert uart.peer_state_payload({**event, "age_ms": None}) is None


def test_status_publishes_the_seven_counters_and_the_effective_tx_power_as_received():
    event = {"evt": "status", "peers": 2, "tx_ok": 5, "tx_fail": 1, "rx": 9, "uart_drops": 3, "state_stale": 2, "channel": 1, "tx_power_dbm": 7,
             "uptime_ms": 5000}  # fmt: skip
    assert uart.status_payload(event) == {"tx_ok": 5, "tx_fail": 1, "rx": 9, "uart_drops": 3, "state_stale": 2, "channel": 1, "tx_power_dbm": 7}
    assert uart.status_payload({"evt": "status"})["tx_ok"] is None


def test_tx_comes_from_sent_with_the_remembered_target():
    assert uart.tx_payload({"evt": "sent", "seq": 4, "ok": False, "reason": "no_peer"}, "DRONE_9") == {"seq": 4, "to": "DRONE_9", "ok": False, "reason": "no_peer"}
    assert uart.tx_payload({"evt": "sent", "seq": 4, "ok": True, "reason": None}, "*")["reason"] is None
    assert uart.tx_payload({"evt": "sent", "seq": "4", "ok": True}, "*") is None
    assert uart.tx_payload({"evt": "sent", "seq": 4, "ok": 1}, "*") is None


# ---- the data limit ------------------------------------------------------------------------------------------------------


def test_check_send_applies_the_rules_of_the_api():
    assert uart.check_send("DRONE_2", {"a": 1}) is None
    assert uart.check_send("*", {}) is None
    assert "non-empty" in uart.check_send("", {"a": 1}) and "non-empty" in uart.check_send(None, {"a": 1})
    assert "object" in uart.check_send("*", [1]) and "object" in uart.check_send("*", "x")
    assert "serializable" in uart.check_send("*", {"a": {1, 2}}) and "serializable" in uart.check_send("*", {"a": float("nan")})


def test_the_limit_is_180_bytes_of_compact_utf8_json():
    exact = {"t": "x" * 172}  # {"t":"..."} is 8 bytes of frame
    assert uart.check_send("*", exact) is None and len(json.dumps(exact, separators=(",", ":")).encode()) == 180
    assert "181 bytes" in uart.check_send("*", {"t": "x" * 173})


def test_non_ascii_text_counts_as_utf8_bytes_not_as_escapes():
    fits = {"t": "€" * 57}  # 3 bytes each: 8 + 171 = 179
    assert uart.check_send("*", fits) is None
    assert "182 bytes" in uart.check_send("*", {"t": "€" * 58})
    wire = protocol.encode_cmd_utf8("send", to="*", data=fits, rid=1)
    assert "\\u" not in wire.decode() and "€" * 57 in wire.decode()  # raw UTF-8, as the limit was measured


# ---- the port client against the simulator ------------------------------------------------------------------------------------


def test_the_client_talks_v2_to_the_simulated_board(fake_device):
    fake = fake_device(Mode(), mesh=True, drone_id="DRONE_1")
    client = uart.Uart.open(fake.port, 115200)
    try:
        client.send("info", rid=5)
        events = []
        deadline = time.monotonic() + 2
        while not events and time.monotonic() < deadline:
            events = client.poll()
        assert events[0]["evt"] == "info" and events[0]["rid"] == 5 and events[0]["caps"] == ["ota", "mesh"]
    finally:
        client.close()


def test_opening_a_missing_port_is_a_port_error(tmp_path):
    with pytest.raises(uart.PortError) as exc:
        uart.Uart.open(str(tmp_path / "nope"), 115200)
    assert "cannot open" in str(exc.value)
