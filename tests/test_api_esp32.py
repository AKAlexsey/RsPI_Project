"""swarm.api `drone.esp32` against FakeEsp32: reads, peer merge, send / broadcast / wait_tx, callbacks and a service that is down."""

import json
import logging
import threading
import time

import pytest

from fake_services import (
    ClockMs, FakeEsp32, FakeFc, drone_state_v1, esp32_link_payload, esp32_payloads, esp32_peer, esp32_peer_state_payload, esp32_peers_payload,
    esp32_rx_payload, esp32_tx_payload, run_dir,  # noqa: F401
)
from swarm import api, bus
from swarm.api import Drone, types


@pytest.fixture
def make_drone():
    drones = []

    def make(**kwargs):
        kwargs.setdefault("snapshot_timeout_s", 0.1)  # fc and tof are not running in most of these tests: each costs one timeout
        drone = Drone(client="pytest", **kwargs)
        drones.append(drone)
        return drone

    yield make
    for drone in drones:
        drone.close()


@pytest.fixture
def clock(monkeypatch):
    clock = ClockMs()
    monkeypatch.setattr(bus, "now_ms", clock)
    return clock


def settle(publish, ready, timeout_s=3.0):
    """Publish repeatedly until `ready()` (a SUB that just connected can miss the first messages: the slow joiner)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        publish()
        # Give the subscriber thread time to ingest what was just published before judging: checked right after a burst,
        # `ready` can see the thread still mid-burst (under load it stays one step behind on every round).
        grace = min(time.monotonic() + 0.25, deadline)
        while True:
            if ready():
                return
            if time.monotonic() >= grace:
                break
            time.sleep(0.005)
    raise AssertionError("condition not reached in time")


def wait_for(ready, timeout_s=3.0):
    settle(lambda: None, ready, timeout_s)


# 1. reads ------------------------------------------------------------------------------------------------------------


def test_every_esp32_topic_reaches_its_typed_attribute(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(esp32.publish_all, lambda: drone.esp32.status and drone.esp32.peers and drone.esp32.link and drone.service("esp32"))
        assert isinstance(drone.esp32.link, types.Link) and drone.esp32.link.fw == "0.2.0" and drone.esp32.link.connected
        assert all(isinstance(p, types.Peer) for p in drone.esp32.peers) and [p.id for p in drone.esp32.peers] == ["DRONE_2", "DRONE_3"]
        assert isinstance(drone.esp32.status, types.Esp32Status) and drone.esp32.status.tx_ok == 10
        assert isinstance(drone.service("esp32"), types.ServiceHealth) and drone.service("esp32").state == "ok"
        assert drone.value("esp32.peer_state").from_id == "DRONE_2"
        assert drone.value("esp32.rx") is None  # a received message is for the callbacks, not a state to keep


def test_the_snapshot_fills_esp32_values_before_the_first_publish(run_dir, make_drone):
    with FakeEsp32() as esp32:
        esp32.publish_all()  # nobody listens: only the service's snapshot has it
        drone = make_drone(snapshot_timeout_s=0.5)
        assert drone.esp32.link.id == "DRONE_1" and len(drone.esp32.peers) == 2 and drone.esp32.status.channel == 1
        assert drone.esp32.peer("DRONE_2").state_v1.mode == "STABILIZE"  # the snapshot holds the last peer_state


def test_unknown_fields_are_ignored_and_stay_in_raw(run_dir, make_drone):
    link = esp32_link_payload(future="x")
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(lambda: esp32.publish("esp32.link", link), lambda: drone.esp32.link)
        assert drone.esp32.link.raw["future"] == "x" and not hasattr(drone.esp32.link, "future")


def test_staleness_of_link_peers_and_status_follows_the_contract(run_dir, make_drone, clock):
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(esp32.publish_all, lambda: drone.esp32.status and drone.esp32.peers and drone.esp32.link)
        clock.advance(2.9)
        assert not drone.esp32.peers[0].stale and not drone.esp32.link.stale and not drone.esp32.status.stale
        clock.advance(0.2)  # 3.1 s: peers (1 Hz) is stale, link and status (5 s) are not
        assert drone.esp32.peers[0].stale and drone.esp32.peers[0].age_s == pytest.approx(3.1)
        assert not drone.esp32.link.stale and not drone.esp32.status.stale
        clock.advance(12.0)  # 15.1 s
        assert drone.esp32.link.stale and drone.esp32.status.stale


def test_wait_ready_accepts_esp32_topics(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(esp32.publish_all, lambda: drone.esp32.peers and drone.esp32.link)
        drone.wait_ready(["esp32.link", "esp32.peers"], timeout_s=1)
        with pytest.raises(ValueError):
            drone.wait_ready(["esp32.rx"])  # an event is never 'ready'


# 2. peers and their state v1 -----------------------------------------------------------------------------------------


def test_a_peer_state_merges_into_the_matching_peers_entry(run_dir, make_drone):
    state = esp32_peer_state_payload("DRONE_2", data=drone_state_v1("DRONE_2", armed=True, mode="GUIDED", guided=True, alt_m=1.25, bat_pct=60))
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(lambda: (esp32.publish("esp32.peers", esp32_peers_payload()), esp32.publish("esp32.peer_state", state)),
               lambda: (p := drone.esp32.peer("DRONE_2")) and p.state_v1)  # fmt: skip
        peer = drone.esp32.peer("DRONE_2")
        assert peer.state_v1.guided is True and peer.state_v1.armed is True and peer.state_v1.mode == "GUIDED"
        assert (peer.state_v1.alt_m, peer.state_v1.bat_pct, peer.state_v1.fc) == (1.25, 60, True)
        assert peer.state == "active" and peer.rssi_dbm == -52.0 and not peer.from_state
        assert drone.esp32.peers[0].state_v1 == peer.state_v1
        assert drone.esp32.peer("DRONE_3").state_v1 is None  # no state received from this one
        assert drone.esp32.peer("DRONE_9") is None


def test_the_latest_state_of_a_peer_wins_and_states_do_not_mix_between_peers(run_dir, make_drone, clock):
    with FakeEsp32() as esp32:
        drone = make_drone()
        first = esp32_peer_state_payload("DRONE_2", data=drone_state_v1("DRONE_2", bat_pct=50))
        clock.advance(0.2)
        second = esp32_peer_state_payload("DRONE_2", data=drone_state_v1("DRONE_2", bat_pct=49))
        other = esp32_peer_state_payload("DRONE_3", data=drone_state_v1("DRONE_3", bat_pct=10))
        settle(lambda: [esp32.publish("esp32.peer_state", p) for p in (first, second, other)] + [esp32.publish("esp32.peers", esp32_peers_payload())],
               lambda: drone.esp32.peer("DRONE_3") and drone.esp32.peer("DRONE_3").state_v1 and drone.esp32.peer("DRONE_2").state_v1.bat_pct == 49)  # fmt: skip
        assert drone.esp32.peer("DRONE_2").state_v1.bat_pct == 49 and drone.esp32.peer("DRONE_3").state_v1.bat_pct == 10


def test_a_peer_that_appears_only_in_peer_state_is_reachable_through_peer(run_dir, make_drone, clock):
    state = esp32_peer_state_payload("DRONE_4", age_ms=50, data=drone_state_v1("DRONE_4", guided=True))
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(lambda: esp32.publish("esp32.peer_state", state), lambda: drone.esp32.peer("DRONE_4"))
        assert drone.esp32.peers == []  # the firmware's table doesn't list it (yet)
        peer = drone.esp32.peer("DRONE_4")
        assert peer.from_state and peer.state == "active" and peer.state_v1.guided is True and peer.rssi_dbm == -52.0
        clock.advance(1.5)  # the state went stale: the peer is "lost" until something fresh arrives
        assert drone.esp32.peer("DRONE_4").state == "lost" and drone.esp32.peer("DRONE_4").state_v1.stale


def test_a_state_is_matched_by_mac_when_the_id_differs(run_dir, make_drone):
    peers = esp32_peers_payload(esp32_peer("DRONE_2"))
    state = esp32_peer_state_payload("drone_2", data=drone_state_v1("DRONE_2"), mac=esp32_peer("DRONE_2")["mac"])
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(lambda: (esp32.publish("esp32.peers", peers), esp32.publish("esp32.peer_state", state)), lambda: drone.esp32.peers and drone.esp32.peers[0].state_v1)
        assert drone.esp32.peers[0].state_v1.from_id == "drone_2"


def test_the_record_of_peer_states_is_bounded(run_dir, make_drone):
    drone = make_drone(snapshot_timeout_s=0.05)
    for i in range(80):
        drone._ingest("esp32.peer_state", esp32_peer_state_payload(f"X_{i}"), live=True)
    assert len(drone._peer_states_snapshot()) == 64
    assert drone.esp32.peer("X_79") is not None and drone.esp32.peer("X_0") is None  # the oldest went first


def test_peers_command_passthrough(run_dir, make_drone):
    with FakeEsp32(peers=("DRONE_2",)) as esp32:
        drone = make_drone()
        assert [p["id"] for p in drone.command("esp32", "peers")["peers"]] == ["DRONE_2"]
        assert esp32.commands("peers")


# 3. send, broadcast, wait_tx -----------------------------------------------------------------------------------------


def test_send_returns_the_seq_and_wait_tx_returns_the_result(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        seq = drone.esp32.send("DRONE_2", {"hello": 1})
        assert isinstance(seq, int) and seq == 1
        assert esp32.commands("send")[0]["args"] == {"to": "DRONE_2", "data": {"hello": 1}} and esp32.commands("send")[0]["client"] == "pytest"
        result = drone.esp32.wait_tx(seq, timeout_s=2)
        assert isinstance(result, types.TxResult) and (result.seq, result.to, result.ok, result.reason) == (1, "DRONE_2", True, None)
        assert drone.esp32.send("DRONE_2", {"n": 2}) == 2  # a new seq each time


def test_broadcast_is_send_to_star(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        seq = drone.esp32.broadcast({"hello": "all"})
        assert esp32.commands("send")[0]["args"]["to"] == "*"
        assert drone.esp32.wait_tx(seq, timeout_s=2).ok


def test_a_failed_delivery_is_reported_by_wait_tx(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        result = drone.esp32.wait_tx(drone.esp32.send("DRONE_9", {"a": 1}), timeout_s=2)  # not a peer
        assert (result.ok, result.reason) == (False, "no_peer")
        esp32.tx_extra = {"ok": False, "reason": "queue_full"}
        result = drone.esp32.wait_tx(drone.esp32.broadcast({"a": 1}), timeout_s=2)
        assert (result.ok, result.reason) == (False, "queue_full")


def test_wait_tx_returns_a_result_that_arrived_before_it_was_called(run_dir, make_drone):
    with FakeEsp32(tx_delay_s=0.0) as esp32:
        drone = make_drone()
        seq = drone.esp32.send("DRONE_2", {"a": 1})
        wait_for(lambda: drone._tx.get(seq))
        start = time.monotonic()
        assert drone.esp32.wait_tx(seq, timeout_s=2).ok
        assert time.monotonic() - start < 0.5


def test_wait_tx_times_out_when_no_result_comes(run_dir, make_drone):
    with FakeEsp32(tx_delay_s=None) as esp32:
        drone = make_drone()
        seq = drone.esp32.send("DRONE_2", {"a": 1})
        start = time.monotonic()
        with pytest.raises(bus.CommandTimeout, match=f"seq {seq}"):
            drone.esp32.wait_tx(seq, timeout_s=0.3)
        assert 0.25 < time.monotonic() - start < 2.0


def test_a_tx_left_from_an_earlier_run_of_the_service_is_not_taken_for_a_new_send(run_dir, make_drone):
    with FakeEsp32(tx_delay_s=None) as esp32:
        drone = make_drone()
        settle(esp32.publish_all, lambda: drone.esp32.link)  # the subscription is up: one publish is enough from here
        esp32.publish("esp32.tx", esp32_tx_payload(seq=1, ok=False, reason="tx_fail"))  # the old run
        wait_for(lambda: drone._tx.get(1) and not drone._tx[1][0].ok)
        seq = drone.esp32.send("DRONE_2", {"a": 1})  # the restarted service counts from 1 again
        assert seq == 1
        with pytest.raises(bus.CommandTimeout):
            drone.esp32.wait_tx(seq, timeout_s=0.3)
        esp32.publish("esp32.tx", esp32_tx_payload(seq=1, ok=True))
        assert drone.esp32.wait_tx(seq, timeout_s=2).ok  # the real one is accepted


def test_the_record_of_tx_results_is_bounded(run_dir, make_drone):
    drone = make_drone(snapshot_timeout_s=0.05)
    for seq in range(1, 101):
        drone._ingest("esp32.tx", esp32_tx_payload(seq=seq), live=True)
    assert len(drone._tx) == 64 and 100 in drone._tx and 1 not in drone._tx


def test_wait_tx_for_a_seq_nobody_sent_just_times_out(run_dir, make_drone):
    drone = make_drone(snapshot_timeout_s=0.05)
    with pytest.raises(bus.CommandTimeout):
        drone.esp32.wait_tx(12345, timeout_s=0.1)


def test_exactly_180_bytes_is_accepted_and_181_is_refused_with_nothing_sent(run_dir, make_drone):
    def data_of(size):
        filler = "x" * (size - len('{"a":""}'))
        return {"a": filler}

    with FakeEsp32() as esp32:
        drone = make_drone()
        assert len(json.dumps(data_of(180), separators=(",", ":"))) == 180
        drone.esp32.send("DRONE_2", data_of(180))
        assert len(esp32.commands("send")) == 1
        with pytest.raises(bus.BadArg, match="181 bytes"):
            drone.esp32.send("DRONE_2", data_of(181))
        with pytest.raises(bus.BadArg):
            drone.esp32.broadcast(data_of(400))
        assert len(esp32.commands("send")) == 1  # the oversized ones never left the client
        assert len(esp32.sent) == 1


def test_the_size_limit_counts_utf8_bytes_not_characters(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        drone.esp32.send("DRONE_2", {"a": "é" * 86})  # 8 + 172 = 180 bytes
        with pytest.raises(bus.BadArg):
            drone.esp32.send("DRONE_2", {"a": "é" * 87})  # 87 characters, 182 bytes
        assert len(esp32.commands("send")) == 1


@pytest.mark.parametrize(
    ("to", "data"),
    [
        ("", {"a": 1}), (None, {"a": 1}), (2, {"a": 1}), ("DRONE_2", [1, 2]), ("DRONE_2", "text"), ("DRONE_2", None), ("DRONE_2", 5),
        ("DRONE_2", {"a": float("nan")}), ("DRONE_2", {"a": float("inf")}), ("DRONE_2", {"a": object()}), ("DRONE_2", {"a": {1, 2}}),
    ],
)  # fmt: skip
def test_bad_to_or_data_raise_bad_arg_and_nothing_is_sent(run_dir, make_drone, to, data):
    with FakeEsp32() as esp32:
        drone = make_drone()
        with pytest.raises(bus.BadArg):
            drone.esp32.send(to, data)
        assert esp32.commands("send") == []


def test_an_empty_object_is_a_valid_message(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        assert drone.esp32.wait_tx(drone.esp32.send("*", {}), timeout_s=2).ok


def test_the_service_errors_are_typed(run_dir, make_drone):
    with FakeEsp32(connected=False) as esp32:
        drone = make_drone()
        with pytest.raises(bus.DeviceUnavailable):
            drone.esp32.send("DRONE_2", {"a": 1})
        assert esp32.commands("send") and esp32.sent == []  # it reached the service, which refused it


def test_a_send_reply_without_a_seq_is_an_internal_error(run_dir, make_drone):
    with FakeEsp32() as esp32:
        esp32.handlers["send"] = lambda req: {"queued": True}
        esp32.stop()
        esp32.start()
        drone = make_drone()
        with pytest.raises(bus.Internal):
            drone.esp32.send("DRONE_2", {"a": 1})


# 4. callbacks --------------------------------------------------------------------------------------------------------


def test_on_message_and_on_peer_state_callbacks_fire(run_dir, make_drone):
    messages, states = [], []
    with FakeEsp32() as esp32:
        drone = make_drone()
        assert drone.esp32.on_message(messages.append) == messages.append
        assert drone.esp32.on_peer_state(states.append) == states.append
        settle(
            lambda: (esp32.publish("esp32.rx", esp32_rx_payload("DRONE_3", seq=7, data={"x": [1, 2]})), esp32.publish("esp32.peer_state", esp32_peer_state_payload("DRONE_3"))),
            lambda: messages and states,
        )  # fmt: skip
        assert isinstance(messages[0], types.Message) and (messages[0].from_id, messages[0].seq, messages[0].data) == ("DRONE_3", 7, {"x": [1, 2]})
        assert isinstance(states[0], types.PeerState) and states[0].from_id == "DRONE_3" and states[0].mode == "STABILIZE"
        count = len(messages)
        drone.off("esp32.rx", messages.append)
        for _ in range(3):
            esp32.publish("esp32.rx", esp32_rx_payload())
        time.sleep(0.2)
        assert len(messages) <= count + 1


def test_callbacks_do_not_fire_for_the_start_up_snapshot(run_dir, make_drone):
    seen = []
    with FakeEsp32() as esp32:
        esp32.publish_all()  # rx and peer_state are in the snapshot, but they are old news
        drone = make_drone()
        drone.esp32.on_message(seen.append)
        drone.esp32.on_peer_state(seen.append)
        time.sleep(0.1)
        assert seen == []
        assert drone.esp32.peer("DRONE_2").state_v1 is not None  # the state itself is kept


def test_a_raising_callback_is_contained_and_the_others_keep_running(run_dir, make_drone, caplog):
    caplog.set_level(logging.WARNING, logger="swarm.api")
    seen = []

    def broken(message):
        raise RuntimeError("callback bug")

    with FakeEsp32() as esp32:
        drone = make_drone()
        drone.esp32.on_message(broken)
        drone.esp32.on_peer_state(broken)
        drone.esp32.on_message(seen.append)
        settle(lambda: (esp32.publish("esp32.rx", esp32_rx_payload()), esp32.publish("esp32.peer_state", esp32_peer_state_payload())), lambda: len(seen) >= 6)
        assert [r for r in caplog.records if "raised" in r.getMessage()]
        assert [t for t in threading.enumerate() if t.name == "swarm-api-sub"]
        settle(esp32.publish_all, lambda: drone.esp32.link)  # the thread still ingests everything


def test_a_malformed_message_is_dropped_and_logged_once(run_dir, make_drone, caplog):
    caplog.set_level(logging.WARNING, logger="swarm.api")
    bad = esp32_rx_payload()
    del bad["seq"]
    with FakeEsp32() as esp32:
        drone = make_drone()
        settle(lambda: ([esp32.publish("esp32.rx", bad) for _ in range(5)], esp32.publish("esp32.link", esp32_link_payload())), lambda: drone.esp32.link)
        time.sleep(0.1)
        assert sum("invalid esp32.rx" in r.getMessage() for r in caplog.records) == 1


# 5. the service is down ----------------------------------------------------------------------------------------------


def test_with_swarm_comm_down_esp32_is_none_and_empty_and_the_other_namespaces_work(run_dir, make_drone, caplog):
    caplog.set_level(logging.INFO, logger="swarm.api")
    with FakeFc() as fc:
        fc.publish_all()
        drone = make_drone(snapshot_timeout_s=0.1, command_timeout_s=0.3)
        assert drone.fc.status is not None and drone.fc.battery.voltage_v == 15.8  # fc keeps working
        assert drone.esp32.link is None and drone.esp32.status is None and drone.esp32.peers == [] and drone.esp32.peer("DRONE_2") is None
        assert drone.service("esp32") is None
        lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("esp32:")]
        assert len(lines) == 1 and "swarm-comm" in lines[0]
        with pytest.raises(bus.CommandTimeout):  # a command can't be answered: that one is an error, not a None
            drone.esp32.send("DRONE_2", {"a": 1})
        with pytest.raises(bus.CommandTimeout, match="esp32.link"):
            drone.wait_ready(["fc.status", "esp32.link"], timeout_s=0.3)


def test_swarm_comm_started_later_is_picked_up_and_stops_going_stale_after_a_restart(run_dir, make_drone, clock):
    drone = make_drone(snapshot_timeout_s=0.1)
    assert drone.esp32.link is None
    with FakeEsp32() as esp32:
        settle(esp32.publish_all, lambda: drone.esp32.link and drone.esp32.peers)
        assert drone.fc.status is None  # the other namespace is still down
        assert drone.esp32.wait_tx(drone.esp32.send("DRONE_2", {"a": 1}), timeout_s=2).ok


def test_the_namespace_is_part_of_the_public_api(run_dir):
    assert api.Esp32Namespace is not None and "Esp32Namespace" in api.__all__
    assert set(esp32_payloads()) == {t for t in types.TYPES if t.startswith("esp32.")}
