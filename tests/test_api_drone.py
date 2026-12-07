"""swarm.api.Drone against fake services: reads, start-up, restart, callbacks, tof.points, imports and clean shutdown."""

import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fake_services import ClockMs, FakeEsp32, FakeFc, FakeTof, fc_payloads, run_dir, tof_frame_payload, tof_payloads  # noqa: F401
from swarm import api, bus
from swarm.api import Drone, types
from swarm.tof import geometry

APP = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture
def make_drone():
    drones = []

    def make(**kwargs):
        kwargs.setdefault("snapshot_timeout_s", 0.2)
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


def subscriber_threads():
    return [t for t in threading.enumerate() if t.name.startswith("swarm-api")]


# 1. reads ------------------------------------------------------------------------------------------------------------


def test_every_topic_of_fc_and_tof_reaches_its_typed_attribute(run_dir, make_drone):
    with FakeFc() as fc, FakeTof() as tof:
        drone = make_drone()
        settle(lambda: (fc.publish_all(), tof.publish_all()), lambda: drone.fc.gps and drone.tof.frames and drone.fc.events and drone.service("tof"))
        assert isinstance(drone.fc.status, types.FcStatus) and drone.fc.status.mode == "GUIDED"
        assert isinstance(drone.fc.attitude, types.Attitude) and drone.fc.attitude.yaw == 90.0
        assert isinstance(drone.fc.position, types.Position) and drone.fc.position.alt_m == 0.5
        assert isinstance(drone.fc.lidar_altitude, types.LidarAltitude) and drone.fc.lidar_altitude.valid
        assert isinstance(drone.fc.flow, types.Flow) and drone.fc.flow.quality == 180
        assert isinstance(drone.fc.battery, types.Battery) and drone.fc.battery.remaining_pct == 77.0
        assert isinstance(drone.fc.gps, types.Gps) and drone.fc.gps.fix_type == 0
        assert drone.fc.events[-1].text == "EKF3 IMU0 is using GPS"
        assert isinstance(drone.service("fc"), types.ServiceHealth) and drone.service("fc").state == "ok"
        assert isinstance(drone.tof.obstacles, types.Obstacles) and drone.tof.obstacles.sectors[0].min_m == 1.0
        assert drone.tof.obstacles.up_min_m == 2.0
        assert len(drone.tof.health.sensors) == 5
        assert drone.service("tof").state == "ok"
        assert set(drone.tof.frames) == {0}


def test_events_are_a_bounded_copy_newest_last(run_dir, make_drone):
    with FakeFc() as fc:
        drone = make_drone()

        def publish_events():
            for i in range(60):
                payload = fc_payloads()["fc.event"]
                payload["text"] = f"event {i}"
                fc.publish("fc.event", payload)

        settle(publish_events, lambda: drone.fc.events and drone.fc.events[-1].text == "event 59")
        events = drone.fc.events
        assert isinstance(events, tuple) and len(events) == 50 and events[-1].text == "event 59"


def test_the_snapshot_event_seeds_fc_events_marked_and_aged_by_its_ts(run_dir, make_drone, clock):
    with FakeFc() as fc:
        payload = fc_payloads()["fc.event"]
        fc.publish("fc.event", payload)
        clock.advance(2.5)
        drone = make_drone()
        (seed,) = drone.fc.events
        assert seed.from_snapshot is True and seed.text == payload["text"] and seed.ts_ms == payload["ts_ms"]
        assert seed.age_s == pytest.approx(2.5) and not seed.stale


def test_no_fc_event_in_the_snapshot_means_no_seed(run_dir, make_drone):
    with FakeFc() as fc:
        fc.publish("fc.status", fc_payloads()["fc.status"])
        drone = make_drone()
        assert drone.fc.status is not None and drone.fc.events == ()


def test_a_live_copy_of_the_seed_is_not_added_twice_and_live_events_follow_it(run_dir, make_drone):
    with FakeFc() as fc:
        seed_payload = fc_payloads()["fc.event"]
        fc.publish("fc.event", seed_payload)
        drone = make_drone()
        live = {**fc_payloads()["fc.event"], "text": "live one", "ts_ms": seed_payload["ts_ms"] + 5}

        def publish():
            fc.publish("fc.event", seed_payload)  # the same ts_ms and text as the seed
            fc.publish("fc.event", live)

        settle(publish, lambda: len(drone.fc.events) >= 2 and drone.fc.events[-1].text == "live one")
        time.sleep(0.2)  # let any further copies arrive
        events = drone.fc.events
        assert [(e.text, e.from_snapshot) for e in events[:2]] == [(seed_payload["text"], True), ("live one", False)]
        assert [e.text for e in events].count(seed_payload["text"]) == 1


def test_callbacks_stay_live_only_the_seed_is_never_delivered(run_dir, make_drone):
    with FakeFc() as fc:
        fc.publish("fc.event", fc_payloads()["fc.event"])
        drone = make_drone()
        got = []
        drone.on("fc.event", got.append)
        live = {**fc_payloads()["fc.event"], "text": "live one"}
        settle(lambda: fc.publish("fc.event", live), lambda: got)
        assert {e.text for e in got} == {"live one"} and all(not e.from_snapshot for e in got)


def test_the_bounded_deque_still_holds_with_a_seed(run_dir, make_drone):
    with FakeFc() as fc:
        fc.publish("fc.event", fc_payloads()["fc.event"])
        drone = make_drone()

        def publish_events():
            for i in range(60):
                fc.publish("fc.event", {**fc_payloads()["fc.event"], "text": f"event {i}"})

        settle(publish_events, lambda: drone.fc.events and drone.fc.events[-1].text == "event 59")
        events = drone.fc.events
        assert len(events) == 50 and events[-1].text == "event 59" and not any(e.from_snapshot for e in events)  # the seed was pushed out


def test_unknown_fields_are_ignored_by_the_drone(run_dir, make_drone):
    with FakeTof() as tof:
        drone = make_drone()
        settle(tof.publish_all, lambda: drone.tof.obstacles)  # the fake's obstacles carry extra_future_field
        assert drone.tof.obstacles.raw["extra_future_field"] == 1


def test_a_bad_payload_is_dropped_and_logged_once_per_topic(run_dir, make_drone, caplog):
    caplog.set_level(logging.WARNING, logger="swarm.api")
    with FakeFc() as fc:
        drone = make_drone()
        bad = fc_payloads()["fc.status"]
        del bad["mode"]

        def publish():
            for _ in range(5):
                fc.publish("fc.status", bad)
            fc.publish("fc.attitude", fc_payloads()["fc.attitude"])
            fc.publisher._socket.send_multipart([b"only-one-frame"])  # not two frames: undecodable

        settle(publish, lambda: drone.fc.attitude)
        time.sleep(0.1)
        assert drone.fc.status is None  # dropped, never half-parsed
        messages = [r.getMessage() for r in caplog.records]
        assert sum("invalid fc.status" in m for m in messages) == 1
        assert sum("undecodable" in m for m in messages) == 1
        assert subscriber_threads()  # the thread lives on


def test_age_and_stale_change_with_time(run_dir, make_drone, clock):
    with FakeFc() as fc, FakeTof() as tof:
        drone = make_drone()
        settle(lambda: (fc.publish_all(), tof.publish_all()), lambda: drone.fc.attitude and drone.tof.obstacles)
        assert drone.fc.attitude.age_s == 0.0 and not drone.fc.attitude.stale
        clock.advance(0.6)
        assert drone.tof.obstacles.stale and not drone.fc.attitude.stale  # 0.5 s against 1 s
        clock.advance(1.0)
        assert drone.fc.attitude.stale and drone.fc.attitude.age_s == pytest.approx(1.6)
        assert not drone.fc.battery.stale  # 3 s


def test_wait_ready_needs_fresh_values(run_dir, make_drone, clock):
    with FakeTof() as tof:
        drone = make_drone()
        settle(tof.publish_all, lambda: drone.tof.obstacles)
        drone.wait_ready(["tof.obstacles", "tof.health"], timeout_s=1)
        clock.advance(1.0)  # obstacles is stale now
        with pytest.raises(bus.CommandTimeout, match="tof.obstacles"):
            drone.wait_ready(["tof.obstacles", "tof.health"], timeout_s=0.3)
    with pytest.raises(ValueError):
        make_drone().wait_ready(["fc.nonsense"])
    with pytest.raises(ValueError):
        make_drone().wait_ready(["fc.event"])  # an event is never 'ready'


# 2. start-up ---------------------------------------------------------------------------------------------------------


def test_the_snapshot_fills_values_before_the_first_publish(run_dir, make_drone):
    with FakeFc() as fc, FakeTof() as tof:
        fc.publish_all()
        tof.publish_all()  # published while nobody listens: only the services' snapshot has it
        drone = make_drone()
        assert drone.fc.status.mode == "GUIDED" and drone.fc.battery.voltage_v == 15.8
        assert drone.tof.obstacles.sectors and len(drone.tof.health.sensors) == 5
        assert [(e.text, e.from_snapshot) for e in drone.fc.events] == [("EKF3 IMU0 is using GPS", True)]  # seeded, marked
        assert drone.tof.frames == {}  # frames are not in the snapshot (contract §6)


def test_a_namespace_that_is_down_gives_none_and_one_log_line(run_dir, make_drone, caplog):
    caplog.set_level(logging.INFO, logger="swarm.api")
    with FakeFc() as fc, FakeEsp32() as esp32:
        fc.publish_all()
        esp32.publish_all()
        drone = make_drone(snapshot_timeout_s=0.1)
        assert drone.fc.status is not None and drone.esp32.link is not None  # fc and esp32 are up
        assert drone.tof.obstacles is None and drone.tof.health is None and drone.tof.points == {} and drone.tof.frames == {}
        assert drone.service("tof") is None
        lines = [r.getMessage() for r in caplog.records if "snapshot" in r.getMessage()]
        assert len(lines) == 1 and lines[0].startswith("tof:")
        with pytest.raises(bus.CommandTimeout, match="tof.obstacles"):
            drone.wait_ready(["fc.status", "tof.obstacles"], timeout_s=0.3)


def test_with_nothing_running_everything_is_none_and_nothing_raises(run_dir, make_drone):
    drone = make_drone(snapshot_timeout_s=0.1)
    assert drone.fc.status is None and drone.fc.attitude is None and drone.fc.events == () and drone.tof.obstacles is None
    assert drone.esp32.link is None and drone.esp32.peers == [] and drone.esp32.peer("DRONE_2") is None and drone.esp32.status is None
    with pytest.raises(bus.CommandTimeout):
        drone.wait_ready(["fc.status"], timeout_s=0.2)


def test_a_service_started_later_is_picked_up(run_dir, make_drone):
    drone = make_drone(snapshot_timeout_s=0.1)
    assert drone.tof.obstacles is None
    with FakeTof() as tof:
        settle(tof.publish_all, lambda: drone.tof.obstacles and drone.tof.health)
        drone.wait_ready(["tof.obstacles", "tof.health"], timeout_s=1)
        assert drone.fc.status is None  # the other namespace is still down


# 3. restart ----------------------------------------------------------------------------------------------------------


def test_values_go_stale_when_a_service_stops_and_recover_when_it_returns(run_dir, make_drone, clock):
    tof = FakeTof().start()
    try:
        drone = make_drone()
        settle(tof.publish_all, lambda: drone.tof.obstacles)
        assert not drone.tof.obstacles.stale
    finally:
        tof.stop()
    clock.advance(0.8)
    assert drone.tof.obstacles.stale  # nobody publishes: stale, but still the last value
    assert drone.tof.obstacles.sectors
    thread = next(t for t in subscriber_threads())
    tof.start()  # the service restarts (a new socket on the same path)
    try:
        settle(tof.publish_all, lambda: not drone.tof.obstacles.stale)
        assert drone.tof.obstacles.age_s == 0.0
        assert thread.is_alive() and subscriber_threads() == [thread]
    finally:
        tof.stop()


# 4. callbacks --------------------------------------------------------------------------------------------------------


def test_on_frame_is_called_for_every_frame(run_dir, make_drone):
    frames = []
    with FakeTof() as tof:
        drone = make_drone()
        returned = drone.tof.on_frame(frames.append)
        assert returned == frames.append
        settle(lambda: tof.publish("tof.frame", tof_frame_payload(sensor=2)), lambda: len(frames) >= 3)
        assert all(isinstance(f, types.TofFrame) and f.sensor == 2 for f in frames)
        count = len(frames)
        drone.off("tof.frame", frames.append)
        for _ in range(3):
            tof.publish("tof.frame", tof_frame_payload(sensor=2))
        time.sleep(0.2)
        assert len(frames) <= count + 1  # at most one that was already being delivered


def test_a_raising_callback_is_logged_once_and_the_others_keep_running(run_dir, make_drone, caplog):
    caplog.set_level(logging.WARNING, logger="swarm.api")
    seen = []

    def broken(frame):
        raise RuntimeError("callback bug")

    with FakeTof() as tof:
        drone = make_drone()
        drone.tof.on_frame(broken)
        drone.tof.on_frame(seen.append)
        settle(lambda: tof.publish("tof.frame", tof_frame_payload()), lambda: len(seen) >= 8)
        records = [r for r in caplog.records if "callback bug" in (r.exc_text or "") or "raised" in r.getMessage()]
        assert len(records) == 1  # rate limited: 8+ failures, one log
        assert subscriber_threads()
        settle(tof.publish_all, lambda: drone.tof.obstacles)  # the thread still ingests everything


def test_close_from_a_callback_is_refused(run_dir, make_drone):
    errors = []

    def callback(frame):
        try:
            drone.close()
        except RuntimeError as exc:
            errors.append(exc)

    with FakeTof() as tof:
        drone = make_drone()
        drone.tof.on_frame(callback)
        settle(lambda: tof.publish("tof.frame", tof_frame_payload()), lambda: errors)


# 5. tof.points -------------------------------------------------------------------------------------------------------


def test_points_use_the_frames_pose_and_the_service_geometry(run_dir, make_drone):
    front = tof_frame_payload(sensor=0, yaw_deg=0, pitch_deg=0, distance_mm=1000, pos_m=(0.05, 0.0, 0.0))
    top = tof_frame_payload(sensor=4, yaw_deg=0, pitch_deg=90, distance_mm=500, pos_m=(0.0, 0.0, 0.03))
    with FakeTof() as tof:
        drone = make_drone()
        settle(lambda: (tof.publish("tof.frame", front), tof.publish("tof.frame", top)), lambda: len(drone.tof.points) == 2)
        points = drone.tof.points
        assert sorted(points) == [0, 4]
        assert len(points[0]) == 16
        assert all(0.9 < p[0] - 0.05 <= 1.0 + 1e-9 for p in points[0])  # about 1 m ahead of the sensor
        assert all(p[2] > 0.0 for p in points[4])  # the top sensor sees things above the reference point
        # the same numbers the service computes from its config for the same pose
        model = geometry.ZoneModel((0.05, 0.0, 0.0), 0.0, 0.0, 0.0, 4, (60.0, 60.0))
        assert points[0] == model.points([1000] * 16, [5] * 16, 0.02, 4.0)


def test_invalid_zones_give_no_points_and_a_stale_or_poseless_sensor_is_left_out(run_dir, make_drone, clock):
    nothing = tof_frame_payload(sensor=1, status=255)
    poseless = tof_frame_payload(sensor=2)
    del poseless["pose"]
    live = tof_frame_payload(sensor=3)
    with FakeTof() as tof:
        drone = make_drone()
        settle(lambda: [tof.publish("tof.frame", p) for p in (nothing, poseless, live)], lambda: len(drone.tof.frames) == 3)
        assert sorted(drone.tof.points) == [1, 3] and drone.tof.points[1] == []
        clock.advance(1.5)  # every frame is stale now
        assert drone.tof.points == {}
        assert sorted(drone.tof.frames) == [1, 2, 3]


# 6. imports and shutdown ---------------------------------------------------------------------------------------------


def test_importing_swarm_api_loads_no_hardware_module():
    code = (
        "import sys, swarm.api\n"
        "bad = [m for m in ('serial', 'smbus2', 'pymavlink', 'vl53l5cx_ctypes', 'gpiod', 'numpy') if m in sys.modules]\n"
        "print('LOADED', bad)\n"
        "sys.exit(1 if bad else 0)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], env={"PYTHONPATH": str(APP), "PATH": "/usr/bin"}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_close_stops_the_thread_and_leaves_none_behind(run_dir):
    before = set(threading.enumerate())
    with FakeFc() as fc, FakeTof() as tof:
        fc.publish_all()
        tof.publish_all()
        with Drone(client="pytest", snapshot_timeout_s=0.2) as drone:
            assert len(subscriber_threads()) == 1
            drone.fc.status  # noqa: B018
        assert subscriber_threads() == []
        drone.close()  # twice is fine
        with pytest.raises(RuntimeError):
            drone.command("fc", "ping")
    leftover = [t for t in threading.enumerate() if t not in before and not t.name.startswith("fake-")]
    assert leftover == []


def test_the_public_names_are_exported():
    for name in ("Drone", "NotGuided", "NotArmed", "LeaseHeld", "LeaseRequired", "CommandTimeout", "CommandError", "BadArg", "Value", "Applied"):
        assert hasattr(api, name) and name in api.__all__
    assert api.NotGuided is bus.NotGuided and api.CommandTimeout is bus.CommandTimeout


def test_unknown_namespaces_and_topics_are_refused(run_dir, make_drone):
    drone = make_drone(snapshot_timeout_s=0.1)
    with pytest.raises(ValueError):
        drone.service("comm")
    with pytest.raises(ValueError):
        drone.command("comm", "ping")
    with pytest.raises(ValueError):
        drone.on("fc.nonsense", print)


def test_poll_subscribers(run_dir):
    with bus.Publisher("fc") as pub_a, bus.Publisher("tof") as pub_b, bus.Subscriber("fc") as sub_a, bus.Subscriber("tof") as sub_b:
        assert bus.poll_subscribers([sub_a, sub_b], 20) == []
        deadline = time.monotonic() + 3
        ready = []
        while time.monotonic() < deadline and not ready:
            pub_b.publish("tof.x", {"a": 1})
            ready = bus.poll_subscribers([sub_a, sub_b], 50)
        assert ready == [sub_b]
        assert sub_b.recv(100)[0] == "tof.x"
        assert bus.poll_subscribers([], 10) == []
        del pub_a
