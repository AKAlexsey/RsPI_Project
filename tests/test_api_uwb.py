"""track E: U5 - `drone.esp32.ranges`, `on_range`, `uwb` (uwb_ranging.md §7; plan U5 §3): typed values, the staleness rule, the namespace
against the fake bus service, and one end-to-end run FakeEsp32 (pty, `present`) -> the real `swarm-comm` process -> `Drone()`."""

import logging
import threading
import time

import pytest
from fake_esp32 import Mode, fake_device  # noqa: F401
from fake_services import (
    ClockMs, FakeEsp32, esp32_link_payload, esp32_ranges_payload, esp32_status_payload, run_dir, uwb_entry, uwb_status_object,  # noqa: F401
)
from test_comm_bus import Process, comm, wait_for  # noqa: F401

from swarm import bus
from swarm.api import Drone, types


@pytest.fixture
def clock(monkeypatch):
    clock = ClockMs()
    monkeypatch.setattr(bus, "now_ms", clock)
    return clock


@pytest.fixture
def make_drone():
    drones = []

    def make(**kwargs):
        kwargs.setdefault("snapshot_timeout_s", 0.1)
        drone = Drone(client="pytest", **kwargs)
        drones.append(drone)
        return drone

    yield make
    for drone in drones:
        drone.close()


def settle(publish, ready, timeout_s=3.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        publish()
        grace = min(time.monotonic() + 0.25, deadline)
        while True:
            if ready():
                return
            if time.monotonic() >= grace:
                break
            time.sleep(0.005)
    raise AssertionError("condition not reached in time")


# ---- the typed values ---------------------------------------------------------------------------------------------------


def test_ranges_parse_into_entries_with_the_message_stale_after(clock):
    value = types.parse("esp32.ranges", esp32_ranges_payload(uwb_entry("DRONE_2", 2.5, 90, 40), uwb_entry("DRONE_3", 4.0, 70, 10), stale_after_ms=600))
    assert [(r.peer, r.distance_m, r.quality, r.reported_age_ms) for r in value.ranges] == [("DRONE_2", 2.5, 90, 40), ("DRONE_3", 4.0, 70, 10)]
    assert value.stale_after_ms == 600 and value.ranges[0].stale_after_ms == 600


def test_an_empty_ranges_message_is_valid(clock):
    assert types.parse("esp32.ranges", esp32_ranges_payload(stale_after_ms=600) | {"ranges": []}).ranges == ()


def test_bad_entries_are_skipped_and_a_bad_message_raises(clock):
    payload = esp32_ranges_payload(uwb_entry("DRONE_2"), stale_after_ms=600) | {"ranges": [uwb_entry("DRONE_2"), {"peer": "X"}, 5, {**uwb_entry(), "distance_m": "far"}]}
    assert [r.peer for r in types.parse("esp32.ranges", payload).ranges] == ["DRONE_2"]
    for bad in ({"stale_after_ms": "x"}, {"stale_after_ms": 0}, {"ranges": "no"}, {"ranges": None}):
        with pytest.raises(types.ParseError):
            types.parse("esp32.ranges", {**esp32_ranges_payload(stale_after_ms=600), **bad})


def test_the_range_age_is_the_firmware_age_plus_the_age_of_the_message(clock):
    value = types.parse("esp32.ranges", esp32_ranges_payload(uwb_entry(age_ms=100), stale_after_ms=600))
    entry = value.ranges[0]
    assert entry.age_ms == 100 and entry.age_s == 0.1 and not entry.stale
    clock.advance(0.25)
    assert entry.age_ms == 350 and entry.age_s == 0.35 and not entry.stale


def test_a_range_is_stale_when_its_total_age_passes_1000_ms(clock):
    entry = types.parse("esp32.ranges", esp32_ranges_payload(uwb_entry(age_ms=900), stale_after_ms=3000)).ranges[0]  # a long stale_after_ms: only rule 1
    clock.advance(0.09)
    assert entry.age_ms == 990 and not entry.stale
    clock.advance(0.02)
    assert entry.age_ms == 1010 and entry.stale  # the firmware's own 1 s validity window


def test_a_range_is_stale_when_the_message_is_older_than_stale_after_ms(clock):
    entry = types.parse("esp32.ranges", esp32_ranges_payload(uwb_entry(age_ms=0), stale_after_ms=600)).ranges[0]
    clock.advance(0.59)
    assert not entry.stale
    clock.advance(0.02)
    assert entry.age_ms == 610 and entry.stale  # total age is far below 1000 ms: only rule 2


def test_the_ranges_message_is_stale_by_its_own_stale_after_ms(clock):
    value = types.parse("esp32.ranges", esp32_ranges_payload(stale_after_ms=600))
    clock.advance(0.5)
    assert not value.stale
    clock.advance(0.2)
    assert value.stale and value.age_s == pytest.approx(0.7)


def test_the_uwb_status_comes_from_the_status_and_keeps_unknown_fields_in_raw(clock):
    status = types.parse("esp32.status", esp32_status_payload(uwb=uwb_status_object("ready", future_field=7)))
    uwb = types.UwbStatus.from_status(status)
    assert (uwb.state, uwb.dev_id, uwb.participants, uwb.ok, uwb.fail, uwb.outlier, uwb.sched_age_ms) == ("ready", "0xDECA0302", 3, 120, 2, 1, 300)
    assert uwb.raw["future_field"] == 7 and uwb.ts_ms == status.ts_ms
    clock.advance(14)
    assert not uwb.stale
    clock.advance(2)
    assert uwb.stale and uwb.age_s == pytest.approx(16)  # the staleness of esp32.status (15 s)


@pytest.mark.parametrize("uwb", [None, "ready", 5, {}, {"state": 3}, {"dev_id": "x"}])
def test_no_usable_uwb_object_gives_none(clock, uwb):
    payload = esp32_status_payload() if uwb is None else esp32_status_payload(uwb=uwb)
    assert types.UwbStatus.from_status(types.parse("esp32.status", payload)) is None


def test_missing_fields_of_the_uwb_object_are_none_and_a_null_dev_id_is_fine(clock):
    uwb = types.UwbStatus.from_status(types.parse("esp32.status", esp32_status_payload(uwb={"state": "absent", "dev_id": None})))
    assert (uwb.state, uwb.dev_id, uwb.participants, uwb.sched_age_ms) == ("absent", None, None, None)


# ---- the namespace against the fake bus service ---------------------------------------------------------------------------


def test_ranges_is_a_dict_of_the_newest_message_and_a_peer_can_disappear(run_dir, make_drone):
    with FakeEsp32() as esp32:
        drone = make_drone()
        assert drone.esp32.ranges == {} and drone.esp32.uwb is None
        esp32.publish_all()
        settle(esp32.publish_all, lambda: drone.esp32.ranges)
        assert set(drone.esp32.ranges) == {"DRONE_2", "DRONE_3"}
        assert isinstance(drone.esp32.ranges["DRONE_2"], types.Range) and drone.esp32.ranges["DRONE_3"].distance_m == 4.0
        newer = esp32_ranges_payload(uwb_entry("DRONE_3", 5.5), stale_after_ms=600)
        settle(lambda: esp32.publish("esp32.ranges", {**newer, "ts_ms": bus.now_ms()}), lambda: set(drone.esp32.ranges) == {"DRONE_3"})
        assert drone.esp32.ranges["DRONE_3"].distance_m == 5.5 and "DRONE_2" not in drone.esp32.ranges  # gone with the message that lacked it
        settle(lambda: esp32.publish("esp32.ranges", esp32_ranges_payload(stale_after_ms=600) | {"ranges": []}), lambda: drone.esp32.ranges == {})


def test_the_uwb_status_is_none_without_uwb_and_set_with_it(run_dir, make_drone):
    with FakeEsp32(uwb=False) as plain:
        drone = make_drone()
        settle(plain.publish_all, lambda: drone.esp32.status is not None)
        assert drone.esp32.uwb is None and "uwb" not in drone.esp32.link.caps
    with FakeEsp32(uwb=True) as with_uwb:
        drone = make_drone()
        settle(with_uwb.publish_all, lambda: drone.esp32.uwb is not None)
        assert drone.esp32.uwb.state == "ranging" and drone.esp32.uwb.participants == 3 and "uwb" in drone.esp32.link.caps


def test_on_range_fires_once_per_entry_of_every_message_and_a_raising_callback_is_contained(run_dir, make_drone, caplog):
    got, raised = [], []

    def good(entry):
        got.append((entry.peer, entry.distance_m))

    def bad(entry):
        raised.append(entry.peer)
        raise RuntimeError("boom")

    with FakeEsp32() as esp32:
        drone = make_drone()
        assert drone.esp32.on_range(good) is good
        drone.esp32.on_range(bad)
        caplog.set_level(logging.ERROR, logger="swarm.api")
        payload = esp32_ranges_payload(uwb_entry("DRONE_2", 1.0), uwb_entry("DRONE_3", 2.0), stale_after_ms=600)
        settle(lambda: esp32.publish("esp32.ranges", {**payload, "ts_ms": bus.now_ms()}), lambda: len(got) >= 2)
        time.sleep(0.2)
        assert got[:2] == [("DRONE_2", 1.0), ("DRONE_3", 2.0)] and len(got) % 2 == 0  # every message gives both entries, in order
        assert raised[:2] == ["DRONE_2", "DRONE_3"]  # the raise on the first entry did not skip the second
        assert drone.esp32.ranges  # the subscriber thread is still alive and ingesting


def test_the_no_hardware_import_has_no_new_dependency():
    import swarm.api.esp32 as module

    assert hasattr(module.Esp32Namespace, "ranges") and hasattr(module.Esp32Namespace, "on_range") and hasattr(module.Esp32Namespace, "uwb")
    assert "RPi" not in vars(module) and "pigpio" not in vars(module)


# ---- end to end: the simulated firmware -> the real swarm-comm -> Drone() ----------------------------------------------------


def test_present_firmware_through_the_real_service_to_the_api(fake_device, comm, make_drone):
    fake = fake_device(Mode(status_every_s=0.3), mesh=True, drone_id="DRONE_1", peers=("DRONE_2", "DRONE_3"), uwb="present", uwb_peers=("DRONE_2", "DRONE_3"))
    process = comm(fake, env={"ESP32_UWB_ANT_DELAY": "16100", "ESP32_UWB_REPORT_HZ": "4"})
    wait_for(lambda: process.proc.poll() is None and service_up(), 30, "swarm-comm")
    drone = make_drone()
    seen = []
    drone.esp32.on_range(seen.append)
    wait_for(lambda: len(drone.esp32.ranges) == 2, 20, "ranges through the bus", diagnose=lambda: process.log())
    ranges = drone.esp32.ranges
    assert {p: r.distance_m for p, r in ranges.items()} == {"DRONE_2": 1.5, "DRONE_3": 2.0} and all(r.quality == 90 for r in ranges.values())
    assert fake.uwb_cfg["ant_delay"] == 16100 and fake.uwb_cfg["report_hz"] == 4  # the settings reached the firmware
    assert ranges["DRONE_2"].stale_after_ms == 750 and not ranges["DRONE_2"].stale
    wait_for(lambda: drone.esp32.uwb is not None and drone.esp32.uwb.state == "ranging", 20, "status.uwb")
    wait_for(lambda: seen, 20, "on_range to fire")
    assert "uwb" in drone.esp32.link.caps and {r.peer for r in seen} <= {"DRONE_2", "DRONE_3"}
    wait_for(lambda: drone.service("esp32") and drone.service("esp32").state == "ok", 10, "esp32.service ok")
    assert process.stop() == 0, process.log()


def test_old_firmware_through_the_real_service_changes_nothing_for_the_api(fake_device, comm, make_drone):
    fake = fake_device(Mode(status_every_s=0.3), mesh=True, drone_id="DRONE_1", peers=("DRONE_2",))
    process = comm(fake)
    wait_for(service_up, 30, "swarm-comm")
    drone = make_drone()
    wait_for(lambda: drone.esp32.status is not None, 20, "esp32.status")
    time.sleep(0.5)
    assert drone.esp32.uwb is None and drone.esp32.ranges == {} and "uwb" not in drone.esp32.link.caps
    assert "uwb_config" not in [c["cmd"] for c in fake.commands] and "uwb" not in drone.esp32.status.raw
    wait_for(lambda: drone.service("esp32") and drone.service("esp32").state == "ok", 20, "esp32.service ok")
    assert process.stop() == 0, process.log()


def service_up():
    try:
        with bus.CommandClient("esp32", "probe", timeout_s=0.3) as client:
            client.call("ping")
        return True
    except bus.CommandError:
        return False
