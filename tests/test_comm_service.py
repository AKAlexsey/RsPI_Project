"""swarm-comm (swarm.comm.service) against the simulated v2 ESP32: start-up, topics, peers parts, send, state broadcast, resets.

Plan N7 §3. The service is stepped in the test's own thread with short timings (tests/comm_rig.py); the bus side is recorded.
"""

import dataclasses
import logging

import pytest
from comm_rig import FAST, FAST_MESH, Rig, make_rig
from fake_esp32 import Mode, fake_device  # noqa: F401

from swarm import bus
from swarm.comm import settings as settings_mod


def kinds(fake):
    return [c["cmd"] for c in fake.commands]


def link_flags(rig):
    return [p["connected"] for p in rig.pub.topic("esp32.link")]


# 1. start-up ---------------------------------------------------------------------------------------------------------------


def test_start_up_reads_info_then_configures_the_mesh_with_the_knobs(fake_device):
    mesh = dataclasses.replace(FAST_MESH, channel=6, tx_power_dbm=16, announce_ms=500, peer_timeout_ms=2500)
    rig = make_rig(fake_device, mesh=mesh)
    rig.up()
    assert kinds(rig.fake)[:2] == ["info", "mesh_config"]
    config = rig.fake.commands[1]
    assert {k: config[k] for k in mesh.as_fields()} == mesh.as_fields() and isinstance(config["rid"], int)
    assert rig.fake.mesh_cfg == mesh.as_fields()
    assert rig.service.effective["tx_power_dbm"] == 15  # the driver's effective value (16 requested), not the request
    assert rig.service.phase == "up" and rig.service_state() == "ok"


def test_the_link_topic_shows_down_until_info_and_then_the_identity(fake_device):
    rig = make_rig(fake_device)
    rig.up()
    flags = link_flags(rig)
    assert flags[0] is False and flags[-1] is True
    down = rig.pub.topic("esp32.link")[0]
    assert down == {**down, "proto": None, "fw": None, "id": None, "mac": None, "caps": [], "uptime_s": None}
    link = rig.pub.last("esp32.link")
    assert (link["proto"], link["fw"], link["id"], link["mac"], link["caps"]) == (2, "1.0.0", "DRONE_1", "24:6F:28:AA:BB:CC", ["ota", "mesh"])
    assert link["v"] == bus.CONTRACT_VERSION and isinstance(link["ts_ms"], int) and 0 <= link["uptime_s"] < 5


def test_the_link_topic_is_repeated_and_its_uptime_advances(fake_device):
    rig = make_rig(fake_device)
    rig.up()
    rig.pub.clear("esp32.link")
    rig.run(0.8)  # link_s is 0.3
    links = rig.pub.topic("esp32.link")
    assert len(links) >= 2 and links[-1]["uptime_s"] > links[0]["uptime_s"]


def test_the_service_topic_is_published_with_its_common_fields(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2",))
    rig.up()
    rig.run(0.3)
    service = rig.pub.last("esp32.service")
    assert (service["state"], service["v"]) == ("ok", 1) and "DRONE_1" in service["detail"] and "1 active" in service["detail"]
    seqs = [p["seq"] for p in rig.pub.topic("esp32.service")]
    assert seqs == sorted(set(seqs)) and len(seqs) >= 3  # about 10 Hz in the tests


# 2. topics -----------------------------------------------------------------------------------------------------------------


def test_rx_carries_to_and_the_rssi_in_dbm(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2",))
    rig.up()
    rig.fake.emit_rx("DRONE_2", {"hello": "x"}, to="*", rssi=-61)
    rig.fake.emit_rx("DRONE_2", {"for": "you"}, to="DRONE_1", rssi=-62)
    rig.until(lambda: len(rig.pub.topic("esp32.rx")) == 2)
    broadcast, unicast = rig.pub.topic("esp32.rx")
    assert {k: v for k, v in broadcast.items() if k not in ("v", "ts_ms")} == {
        "from": "DRONE_2", "to": "*", "mac": "24:6F:28:00:00:02", "rssi_dbm": -61, "seq": 1, "data": {"hello": "x"},
    }  # fmt: skip
    assert (unicast["to"], unicast["rssi_dbm"], unicast["seq"], unicast["data"]) == ("DRONE_1", -62, 2, {"for": "you"})


def test_peer_state_is_published_as_received(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2",))
    rig.up()
    state = {"sv": 1, "id": "DRONE_2", "fc": True, "armed": False, "mode": "STABILIZE", "guided": False, "alt_m": 0.4, "bat_pct": 80}
    rig.fake.emit_peer_state("DRONE_2", state, age_ms=44, rssi=-70)
    message = rig.until(lambda: rig.pub.last("esp32.peer_state"))
    assert {k: v for k, v in message.items() if k not in ("v", "ts_ms")} == {
        "from": "DRONE_2", "mac": "24:6F:28:00:00:02", "rssi_dbm": -70, "age_ms": 44, "data": state,
    }  # fmt: skip


def test_status_has_the_counters_and_the_effective_tx_power(fake_device):
    rig = make_rig(fake_device, Mode(status_every_s=0.15))
    rig.fake.uart_drops = 3
    rig.up()
    status = rig.until(lambda: rig.pub.last("esp32.status"))
    assert {k: v for k, v in status.items() if k not in ("v", "ts_ms")} == {
        "tx_ok": 0, "tx_fail": 0, "rx": 0, "uart_drops": 3, "state_stale": 0, "channel": 1, "tx_power_dbm": 7,
    }  # fmt: skip  # 8 dBm asked, the driver applies 7: published as received


def test_peers_units_are_converted_and_the_lost_peer_comes_last(fake_device):
    rig = make_rig(fake_device)
    rig.fake.add_peer("DRONE_2", rssi=-48, age_s=0.3)
    rig.fake.add_peer("DRONE_3", rssi=-77, age_s=9.0, state="lost")
    rig.up()
    peers = rig.until(lambda: (rig.pub.last("esp32.peers") or {}).get("peers"))
    assert [p["id"] for p in peers] == ["DRONE_2", "DRONE_3"]
    first, lost = peers
    assert (first["state"], first["rssi_dbm"], first["mac"]) == ("active", -48, rig.fake.peer_table["DRONE_2"]["mac"])
    assert 0.3 <= first["last_seen_s"] < 1.0 and lost["state"] == "lost" and 9.0 <= lost["last_seen_s"] < 10.0
    assert set(first) == {"id", "mac", "rssi_dbm", "last_seen_s", "state"}


# 3. peers in parts ---------------------------------------------------------------------------------------------------------


def six_peers(fake):
    for n in range(2, 7):
        fake.add_peer(f"DRONE_{n}", age_s=0.1 * n)
    fake.add_peer("DRONE_7", age_s=30.0, state="lost")


def test_a_table_in_three_parts_is_reassembled_in_order(fake_device):
    rig = make_rig(fake_device, Mode(peers_per_line=2))
    six_peers(rig.fake)
    rig.up()
    peers = rig.until(lambda: (rig.pub.last("esp32.peers") or {}).get("peers"))
    assert [p["id"] for p in peers] == ["DRONE_2", "DRONE_3", "DRONE_4", "DRONE_5", "DRONE_6", "DRONE_7"]
    assert [p["state"] for p in peers] == ["active"] * 5 + ["lost"]  # the lost peer is in the last part


def test_a_lost_part_publishes_nothing_and_the_next_tick_asks_again(fake_device, caplog):
    rig = make_rig(fake_device, Mode(peers_per_line=2, peers_drop_part=3))
    six_peers(rig.fake)
    rig.up()
    rig.pub.clear("esp32.peers")
    with caplog.at_level(logging.WARNING, logger="swarm.comm"):
        peers = rig.until(lambda: (rig.pub.last("esp32.peers") or {}).get("peers"))
    assert len(peers) == 6, "only a complete table may be published"
    assert all(len(p["peers"]) == 6 for p in rig.pub.topic("esp32.peers"))
    assert kinds(rig.fake).count("peers") >= 2
    assert any("parts [3] of 3 never arrived" in r.message for r in caplog.records)


def test_a_duplicated_part_drops_the_reply_and_the_next_tick_asks_again(fake_device, caplog):
    rig = make_rig(fake_device, Mode(peers_per_line=2, peers_dup_part=2))
    six_peers(rig.fake)
    rig.up()
    rig.pub.clear("esp32.peers")
    with caplog.at_level(logging.WARNING, logger="swarm.comm"):
        peers = rig.until(lambda: (rig.pub.last("esp32.peers") or {}).get("peers"))
    assert len(peers) == 6 and all(len(p["peers"]) == 6 for p in rig.pub.topic("esp32.peers"))
    assert any("arrived twice" in r.message for r in caplog.records)


def test_a_peer_event_triggers_an_early_request_and_the_table_follows(fake_device):
    slow = dataclasses.replace(FAST, peers_s=5.0)  # no periodic request within the test
    rig = make_rig(fake_device, timings=slow)
    rig.up()
    rig.until(lambda: rig.pub.last("esp32.peers") and rig.pub.last("esp32.peers")["peers"] == [] and kinds(rig.fake).count("peers") >= 1)
    rig.fake.join_peer("DRONE_2")
    peers = rig.until(lambda: (rig.pub.last("esp32.peers") or {}).get("peers"), 2.0, "the peers topic after a joined event")
    assert [p["id"] for p in peers] == ["DRONE_2"]
    rig.fake.lose_peer("DRONE_2")
    rig.until(lambda: rig.pub.last("esp32.peers")["peers"][0]["state"] == "lost", 2.0, "the lost peer")


def test_the_peers_command_returns_the_latest_complete_table(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2", "DRONE_3"))
    rig.up()
    rig.until(lambda: rig.pub.last("esp32.peers") and rig.pub.last("esp32.peers")["peers"])
    reply = rig.command("peers")
    assert reply["ok"] and [p["id"] for p in reply["result"]["peers"]] == ["DRONE_3", "DRONE_2"] or [p["id"] for p in reply["result"]["peers"]] == ["DRONE_2", "DRONE_3"]
    assert set(reply["result"]["peers"][0]) == {"id", "mac", "rssi_dbm", "last_seen_s", "state"}


# 4. send ----------------------------------------------------------------------------------------------------------------------


def test_send_replies_with_the_seq_then_publishes_tx(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2",))
    rig.up()
    reply = rig.command("send", {"to": "DRONE_2", "data": {"hello": "from drone1"}})
    assert reply == {"ok": True, "result": {"seq": 1}}
    tx = rig.pub.last("esp32.tx")
    assert {k: v for k, v in tx.items() if k not in ("v", "ts_ms")} == {"seq": 1, "to": "DRONE_2", "ok": True, "reason": None}
    assert rig.fake.sends == [{"seq": 1, "to": "DRONE_2", "data": {"hello": "from drone1"}}]
    assert rig.order.index(f"reply:{rig.last_id}") < rig.order.index("publish:esp32.tx")  # the seq first, then the delivery result


def test_a_broadcast_is_transmitted_and_an_unknown_unicast_is_no_peer(fake_device):
    rig = make_rig(fake_device)
    rig.up()
    assert rig.command("send", {"to": "*", "data": {"a": 1}})["ok"]
    assert rig.pub.last("esp32.tx")["ok"] is True and rig.pub.last("esp32.tx")["to"] == "*"
    reply = rig.command("send", {"to": "DRONE_9", "data": {"a": 1}})
    assert reply["ok"], "the message was queued: the failure is reported in esp32.tx"
    assert {k: v for k, v in rig.pub.last("esp32.tx").items() if k not in ("v", "ts_ms")} == {"seq": 2, "to": "DRONE_9", "ok": False, "reason": "no_peer"}


@pytest.mark.parametrize("reason", ["tx_fail", "queue_full"])
def test_a_failed_delivery_is_reported_in_tx_and_never_retried(fake_device, reason):
    rig = make_rig(fake_device, Mode(sent_fail=reason), peers=("DRONE_2",))
    rig.up()
    assert rig.command("send", {"to": "DRONE_2", "data": {"a": 1}})["ok"]
    assert (rig.pub.last("esp32.tx")["ok"], rig.pub.last("esp32.tx")["reason"]) == (False, reason)
    rig.run(0.6)  # long enough for any retry timer
    assert kinds(rig.fake).count("send") == 1 and len(rig.fake.sends) == 1


def test_the_firmware_refusing_a_too_big_message_is_a_bad_arg(fake_device):
    rig = make_rig(fake_device, Mode(sent_fail="too_big"), peers=("DRONE_2",))
    rig.up()
    reply = rig.command("send", {"to": "DRONE_2", "data": {"a": 1}})
    assert reply["ok"] is False and reply["code"] == "bad_arg" and "too big" in reply["msg"]


@pytest.mark.parametrize("args,needle", [
    ({"data": {"a": 1}}, "`to`"), ({"to": "", "data": {"a": 1}}, "`to`"), ({"to": "*"}, "object"), ({"to": "*", "data": "text"}, "object"),
    ({"to": "*", "data": {"t": "x" * 173}}, "181 bytes"), ({"to": "*", "data": {"a": {1, 2}}}, "serializable"),
])  # fmt: skip
def test_a_bad_send_is_refused_before_anything_is_written(fake_device, args, needle):
    rig = make_rig(fake_device)
    rig.up()
    reply = rig.command("send", args)
    assert reply["ok"] is False and reply["code"] == "bad_arg" and needle in reply["msg"]
    rig.run(0.2)
    assert "send" not in kinds(rig.fake)


def test_the_180_byte_rule_counts_utf8_bytes_and_the_text_goes_out_unescaped(fake_device):
    rig = make_rig(fake_device)
    rig.up()
    assert rig.command("send", {"to": "*", "data": {"t": "€" * 57}})["ok"]  # 8 + 171 = 179 bytes: fits
    wire = [line for line in rig.fake.raw_lines if b'"cmd":"send"' in line][-1]
    assert ("€" * 57).encode() in wire and b"\\u" not in wire, "ensure_ascii would turn this into 342 bytes of escapes"
    assert rig.fake.sends[-1]["data"] == {"t": "€" * 57}
    too_big = rig.command("send", {"to": "*", "data": {"t": "€" * 58}})
    assert too_big["ok"] is False and too_big["code"] == "bad_arg" and len(rig.fake.sends) == 1


def test_send_without_a_sent_line_is_device_unavailable_and_a_late_one_is_dropped(fake_device):
    rig = make_rig(fake_device, Mode(no_sent=True), peers=("DRONE_2",))
    rig.up()
    reply = rig.command("send", {"to": "DRONE_2", "data": {"a": 1}})
    assert reply["ok"] is False and reply["code"] == "device_unavailable" and "no `sent`" in reply["msg"]
    rid = [c for c in rig.fake.commands if c["cmd"] == "send"][-1]["rid"]
    rig.fake.emit({"evt": "sent", "seq": 1, "ok": True, "reason": None, "rid": rid})
    rig.until(lambda: rig.service.dropped["late_sent"] == 1)
    assert rig.pub.topic("esp32.tx") == []  # nobody waits for it any more


def test_send_while_the_firmware_is_busy_is_device_unavailable_busy(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2",))
    rig.up()
    rig.fake.caps = ["ota"]  # from now on the firmware answers every mesh command `busy` (an OTA, or a dead radio)
    reply = rig.command("send", {"to": "DRONE_2", "data": {"a": 1}})
    assert reply["ok"] is False and reply["code"] == "device_unavailable" and "busy" in reply["msg"]


def test_send_does_not_block_the_loop_while_waiting_for_sent(fake_device):
    rig = make_rig(fake_device, Mode(sent_delay_s=0.25), peers=("DRONE_2",))
    rig.up()
    assert rig.call("send", {"to": "DRONE_2", "data": {"a": 1}}) is bus.DEFERRED
    request_id = rig.last_id
    steps = 0
    while request_id not in rig.server.replies:
        rig.service.step()
        steps += 1
    assert steps > 5 and rig.service.phase == "up"  # the loop kept running (peers, set_state) while the reply was pending
    assert len(rig.fake.states) >= 1 and rig.pub.last("esp32.peers") is not None


def test_send_before_the_link_is_up_and_without_an_id_is_device_unavailable(fake_device):
    rig = make_rig(fake_device)
    reply = rig.command("send", {"to": "*", "data": {"a": 1}})
    assert reply["code"] == "device_unavailable" and "not connected" in reply["msg"]
    rig = make_rig(fake_device, drone_id_on_board="")
    rig.up()
    reply = rig.command("send", {"to": "*", "data": {"a": 1}})
    assert reply["code"] == "device_unavailable" and "no id" in reply["msg"]
    assert "send" not in kinds(rig.fake)


# 5. the state broadcast ----------------------------------------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    now = {"ms": 7_000_000}
    monkeypatch.setattr(bus, "now_ms", lambda: now["ms"])
    return now


def fresh_fc(ms, **status):
    return {
        "fc.status": {"ts_ms": ms, "connected": True, "armed": False, "mode": "STABILIZE", "guided": False, **status},
        "fc.lidar_altitude": {"ts_ms": ms, "altitude_m": 0.5, "valid": True},
        "fc.battery": {"ts_ms": ms, "remaining_pct": 77},
    }


def test_set_state_goes_out_at_state_hz_with_the_state_v1(fake_device, clock):
    rig = make_rig(fake_device, fc_latest=fresh_fc(clock["ms"]))
    rig.up()
    rig.run(1.0)
    assert 7 <= len(rig.fake.states) <= 12  # state_hz 10 for a second
    times = [t for t, _ in rig.fake.states]
    gaps = sorted(b - a for a, b in zip(times, times[1:]))
    assert 0.07 <= gaps[len(gaps) // 2] <= 0.14
    assert rig.fake.last_state() == {"sv": 1, "id": "DRONE_1", "fc": True, "armed": False, "mode": "STABILIZE", "guided": False, "alt_m": 0.5, "bat_pct": 77}


def test_the_state_says_fc_false_when_swarm_fc_is_down_or_its_data_went_stale(fake_device, clock):
    rig = make_rig(fake_device)  # swarm-fc never published anything
    rig.up()
    rig.until(lambda: rig.fake.states)
    assert rig.fake.last_state() == {"sv": 1, "id": "DRONE_1", "fc": False, "armed": None, "mode": None, "guided": None, "alt_m": None, "bat_pct": None}
    rig.fc.latest = fresh_fc(clock["ms"])
    rig.until(lambda: rig.fake.last_state()["fc"] is True)
    clock["ms"] += 2000  # swarm-fc stops: its last messages are now older than their limits
    count = len(rig.fake.states)
    rig.until(lambda: len(rig.fake.states) > count)
    assert rig.fake.last_state()["fc"] is False and rig.fake.last_state()["armed"] is None and rig.fake.last_state()["alt_m"] is None


def test_an_invalid_lidar_reading_is_a_null_alt(fake_device, clock):
    latest = fresh_fc(clock["ms"])
    latest["fc.lidar_altitude"]["valid"] = False
    rig = make_rig(fake_device, fc_latest=latest)
    rig.up()
    rig.until(lambda: rig.fake.states)
    assert rig.fake.last_state()["alt_m"] is None and rig.fake.last_state()["fc"] is True


def test_the_state_is_never_sent_before_the_link_is_up(fake_device):
    rig = make_rig(fake_device, Mode(silent_info_count=3))  # the board ignores the first infos
    rig.run(0.3)
    assert rig.service.phase == "info" and rig.fake.states == []


def test_the_state_is_never_sent_without_an_id_or_with_another_id(fake_device):
    rig = make_rig(fake_device, drone_id_on_board="")
    rig.up()
    rig.run(0.4)
    assert rig.fake.states == [] and rig.service_state() == "degraded" and "no id" in rig.state()[1]
    assert rig.pub.last("esp32.peers") is not None  # the rest of the service still works
    rig = make_rig(fake_device, drone_id_on_board="DRONE_7")
    rig.up()
    rig.run(0.4)
    assert rig.fake.states == [] and rig.service_state() == "degraded"


def test_the_state_is_never_sent_to_a_firmware_without_mesh(fake_device):
    rig = make_rig(fake_device, fw_mesh=False)
    rig.up()
    rig.run(0.5)
    assert set(kinds(rig.fake)) == {"info"}  # no mesh_config, no peers, no set_state


def test_without_a_drone_id_the_boards_id_is_authoritative(fake_device):
    rig = make_rig(fake_device, drone_id=None, drone_id_on_board="DRONE_4")
    rig.up()
    rig.until(lambda: rig.fake.states)
    assert rig.fake.last_state()["id"] == "DRONE_4" and rig.service_state() == "ok"


# 6. resets, silence and the port -----------------------------------------------------------------------------------------------


def test_an_unsolicited_hello_reconfigures_the_mesh(fake_device, caplog):
    mesh = dataclasses.replace(FAST_MESH, channel=6)
    rig = make_rig(fake_device, mesh=mesh, peers=("DRONE_2",))
    rig.up()
    assert rig.fake.mesh_cfg["channel"] == 6
    rig.until(lambda: rig.fake.states)
    with caplog.at_level(logging.WARNING, logger="swarm.comm"):
        rig.fake.reset("panic")
        rig.until(lambda: link_flags(rig)[-1] is False, 3, "the link to be reported down")
        assert rig.fake.mesh_cfg["channel"] == 1  # the firmware forgot the (unstored) configuration
        rig.until(lambda: link_flags(rig)[-1] is True and rig.service.phase == "up", 3, "the link to come back")
    assert rig.fake.mesh_cfg["channel"] == 6, "mesh_config is sent again after the reset"
    assert kinds(rig.fake).count("mesh_config") == 2 and kinds(rig.fake).count("info") == 2
    assert any("reset (reason panic" in r.message for r in caplog.records)
    rig.fake.add_peer("DRONE_2")
    rig.until(lambda: (rig.pub.last("esp32.peers") or {}).get("peers"), 3, "the peer table after the reset")
    rig.fake.states.clear()
    rig.until(lambda: rig.fake.states, 2, "set_state after the reset")
    assert rig.service_state() == "ok"


def test_the_peer_table_is_published_empty_when_the_link_goes_down(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2",))
    rig.up()
    rig.until(lambda: (rig.pub.last("esp32.peers") or {}).get("peers"))
    rig.fake.reset()
    rig.until(lambda: rig.pub.last("esp32.peers")["peers"] == [] or rig.service.phase != "up", 2)
    assert rig.pub.last("esp32.peers")["peers"] == []


def test_a_request_in_flight_fails_cleanly_when_the_esp32_resets(fake_device):
    rig = make_rig(fake_device, Mode(no_sent=True), peers=("DRONE_2",))
    rig.up()
    assert rig.call("send", {"to": "DRONE_2", "data": {"a": 1}}) is bus.DEFERRED
    request_id = rig.last_id
    rig.fake.reset()
    rig.until(lambda: request_id in rig.server.replies)
    assert rig.server.replies[request_id]["code"] == "device_unavailable" and "went down" in rig.server.replies[request_id]["msg"]


def test_a_reset_without_a_hello_is_caught_by_the_uptime_in_status(fake_device, caplog):
    rig = make_rig(fake_device, Mode(status_every_s=0.2, no_hello=True))
    rig.up()
    rig.run(0.9)  # the board has been up for about a second now
    with caplog.at_level(logging.WARNING, logger="swarm.comm"):
        rig.fake.reset()
        rig.until(lambda: kinds(rig.fake).count("mesh_config") == 2, 3, "a second mesh_config after the silent reset")
    assert any("uptime went backwards" in r.message for r in caplog.records)


def test_a_silent_link_is_probed_then_restarted_and_recovers(fake_device, caplog):
    rig = make_rig(fake_device)
    rig.up()
    rig.fake.mode.silent = True  # (a silent simulator does not even record the commands it hears)
    with caplog.at_level(logging.WARNING, logger="swarm.comm"):
        rig.until(lambda: rig.service.phase == "info", 4, "the silent link to be given up")
    assert any("silent for" in r.message and "starting again at `info`" in r.message for r in caplog.records)
    assert link_flags(rig)[-1] is False and rig.service_state() == "degraded" and "no answer" in rig.state()[1]
    rig.fake.mode.silent = False
    rig.until(lambda: rig.service.phase == "up", 3, "the link to recover")
    assert kinds(rig.fake).count("mesh_config") == 2 and rig.service_state() == "ok"


def test_the_service_starts_when_the_esp32_answers_late(fake_device):
    rig = make_rig(fake_device, Mode(silent_info_count=4))  # the first four infos go unanswered (booting)
    rig.up(timeout_s=5)
    assert kinds(rig.fake).count("info") == 5 and rig.service_state() == "ok"


def test_an_esp32_that_stays_silent_is_degraded_and_never_crashes_the_service(fake_device):
    rig = make_rig(fake_device, Mode(silent=True))
    rig.run(0.2)
    assert rig.service_state() == "starting"
    rig.until(lambda: rig.service_state() == "degraded", 3, "degraded")
    assert "no answer" in rig.state()[1] and link_flags(rig)[-1] is False
    reply = rig.command("peers")
    assert reply["ok"] is False and reply["code"] == "device_unavailable"


def test_the_port_disappearing_and_coming_back(fake_device):
    rig = make_rig(fake_device, peers=("DRONE_2",))
    rig.up()
    rig.until(lambda: rig.fake.states)
    rig.open_allowed = False  # the device node is gone: reopening fails
    rig.uarts[0].broken = True
    rig.until(lambda: rig.service.uart is None, 2, "the port to be given up")
    assert link_flags(rig)[-1] is False and rig.service.phase == "closed"
    rig.run(0.5)
    assert rig.service_state() == "error" and "cannot open" in rig.state()[1]
    assert rig.service.backoff_s == FAST.reopen_max_s  # 0.05 -> 0.1 -> 0.2: capped
    assert rig.command("peers")["code"] == "device_unavailable"
    rig.open_allowed = True
    rig.until(lambda: rig.service.phase == "up", 3, "the link after the port came back")
    assert len(rig.uarts) == 2 and rig.service_state() == "ok" and rig.service.backoff_s == FAST.reopen_min_s
    assert kinds(rig.fake).count("mesh_config") == 2


def test_a_port_that_never_opens_is_an_error_state_not_a_crash(fake_device):
    rig = make_rig(fake_device)
    rig.open_allowed = False
    rig.run(0.5)
    state, detail = rig.state()
    assert state == "error" and "cannot open" in detail and rig.fake.commands == []
    assert link_flags(rig)[-1] is False and rig.pub.last("esp32.peers")["peers"] == []


def test_bad_settings_keep_the_port_closed_and_report_error(fake_device):
    rig = make_rig(fake_device, fatal="ESP32_BAUD: 'x' is not an integer")
    rig.run(0.3)
    assert rig.service_state() == "error" and "ESP32_BAUD" in rig.state()[1]
    assert rig.fake.commands == [] and rig.uarts == []
    assert rig.command("send", {"to": "*", "data": {}})["code"] == "device_unavailable"


# 7. degraded cases ----------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kwargs", [{"mesh": False}, {"mesh": True, "mode": Mode()}])
def test_a_firmware_without_mesh_is_degraded_and_the_mesh_commands_are_unavailable(fake_device, kwargs):
    rig = make_rig(fake_device, fw_mesh=kwargs["mesh"], peers=())
    if kwargs["mesh"]:
        rig.fake.caps = ["ota"]  # proto 2 whose radio did not start: no "mesh" capability
    rig.up()
    rig.run(0.3)
    state, detail = rig.state()
    assert state == "degraded" and "firmware without mesh" in detail
    for cmd, args in (("send", {"to": "*", "data": {"a": 1}}), ("peers", {})):
        reply = rig.command(cmd, args)
        assert reply["ok"] is False and reply["code"] == "device_unavailable" and "without mesh" in reply["msg"]
    assert set(kinds(rig.fake)) == {"info"}
    assert rig.pub.last("esp32.link")["connected"] is True and rig.pub.last("esp32.peers")["peers"] == []


def test_proto_1_firmware_reports_its_v1_identity(fake_device):
    rig = make_rig(fake_device, fw_mesh=False)
    rig.up()
    link = rig.pub.last("esp32.link")
    assert (link["proto"], link["caps"]) == (1, ["ota"])  # a v1 `info` has no caps: the contract's default is ["ota"]


def test_an_id_mismatch_is_degraded_with_the_reason_and_the_id_is_never_written(fake_device):
    rig = make_rig(fake_device, drone_id_on_board="DRONE_7")
    rig.up()
    rig.run(0.3)
    state, detail = rig.state()
    assert state == "degraded" and "'DRONE_7'" in detail and "DRONE_1" in detail and "set-id" in detail
    assert "set_id" not in kinds(rig.fake) and rig.fake.id == "DRONE_7"


def test_an_empty_id_is_degraded_and_never_written(fake_device):
    rig = make_rig(fake_device, drone_id_on_board="")
    rig.up()
    rig.run(0.3)
    assert rig.service_state() == "degraded" and "no id" in rig.state()[1]
    assert "set_id" not in kinds(rig.fake) and rig.fake.id == ""


def test_dup_id_is_degraded_for_a_while(fake_device):
    rig = make_rig(fake_device)
    rig.up()
    rig.fake.emit_dup_id("DRONE_1", "24:6F:28:99:99:99")
    rig.until(lambda: rig.service_state() == "degraded", 2)
    assert "dup_id" in rig.state()[1] and "24:6F:28:99:99:99" in rig.state()[1]
    rig.until(lambda: rig.service_state() == "ok", 3, "dup_id to age out (dup_id_hold_s)")


def test_a_rejected_mesh_config_is_degraded_but_the_mesh_still_runs(fake_device):
    rig = make_rig(fake_device, Mode(reject_mesh_config="channel"))
    rig.up()
    rig.until(lambda: rig.fake.states)
    state, detail = rig.state()
    assert state == "degraded" and "mesh_config rejected: bad_arg (field channel)" in detail
    assert rig.service.effective is None and "peers" in kinds(rig.fake)


def test_invalid_mesh_settings_are_not_sent_and_are_reported(fake_device):
    fake = fake_device(Mode(), mesh=True, drone_id="DRONE_1")
    bad = settings_mod.load({"SWARM_ENV_FILE": "/nonexistent", "ESP32_ENV_FILE": "/nonexistent", "ESP32_PORT": fake.port, "DRONE_ID": "DRONE_1",
                             "ESP32_MESH_PEER_TIMEOUT_MS": "1500", "ESP32_MESH_ANNOUNCE_MS": "1000"})  # fmt: skip
    rig = Rig(fake, settings=bad)
    rig.up()
    rig.run(0.3)
    assert "mesh_config" not in kinds(fake) and "peers" in kinds(fake)
    assert rig.service_state() == "degraded" and "2 x announce_ms" in rig.state()[1]


# 8. lines the service does not expect --------------------------------------------------------------------------------------------


def test_a_stray_peer_state_before_the_link_is_known_is_dropped(fake_device):
    rig = make_rig(fake_device, Mode(silent_info_count=2), peers=("DRONE_2",))
    rig.fake.emit_peer_state("DRONE_2", {"sv": 1})  # the line a firmware had already started writing (Track F note)
    rig.fake.emit_rx("DRONE_2", {"a": 1})
    rig.run(0.2)
    assert rig.service.phase == "info" and rig.service.dropped["early"] == 2
    assert rig.pub.topic("esp32.peer_state") == [] and rig.pub.topic("esp32.rx") == []
    rig.up()
    rig.fake.emit_peer_state("DRONE_2", {"sv": 1})
    rig.until(lambda: rig.pub.topic("esp32.peer_state"))  # and a real one is published once the link is up


def test_unknown_lines_are_ignored_and_logged_once(fake_device, caplog):
    rig = make_rig(fake_device, timings=dataclasses.replace(FAST, log_interval_s=30))
    rig.up()
    with caplog.at_level(logging.INFO, logger="swarm.comm"):
        for _ in range(5):
            rig.fake.emit({"evt": "ota_ready", "baud": 115200, "chunk": 1024})  # OTA lines when nobody asked for an OTA
        rig.fake.emit({"evt": "future_event", "x": 1})
        rig.until(lambda: rig.service.dropped["unknown"] == 6)
    unexpected = [r for r in caplog.records if "unexpected line" in r.message]
    assert len(unexpected) == 2 and "ota_ready" in unexpected[0].message and "future_event" in unexpected[1].message  # once per kind
    assert rig.service.phase == "up" and rig.service_state() == "ok"


def test_malformed_event_lines_are_dropped_not_fatal(fake_device):
    rig = make_rig(fake_device)
    rig.up()
    rig.fake.emit({"evt": "rx", "from": "DRONE_2", "data": "not an object", "seq": 1})
    rig.fake.emit({"evt": "peer_state", "from": "DRONE_2", "data": {}})  # no age_ms
    rig.fake.emit({"evt": "status", "tx_ok": "many"})
    rig.fake.emit({"evt": "sent", "seq": "x", "ok": True, "rid": 99})
    rig.until(lambda: rig.service.dropped["malformed"] >= 2)
    rig.run(0.2)
    assert rig.pub.topic("esp32.rx") == [] and rig.pub.topic("esp32.peer_state") == []
    assert rig.service.phase == "up" and rig.service_state() == "ok"


def test_the_stop_replies_to_requests_in_flight(fake_device):
    rig = make_rig(fake_device, Mode(no_sent=True), peers=("DRONE_2",))
    rig.up()
    assert rig.call("send", {"to": "DRONE_2", "data": {"a": 1}}) is bus.DEFERRED
    request_id = rig.last_id
    rig.service.shutdown()
    assert rig.server.replies[request_id]["code"] == "device_unavailable" and rig.service.uart is None
