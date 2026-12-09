"""The real `CommandServer` + `FcService` loop in a thread, on the real clock, over the fake MAVLink FC (D4 §4.7 and §4.9).

* timing: about 200 commands from a `CommandClient` over ipc while the setpoint stream runs; every reply under 200 ms;
* API compatibility: Track E's `swarm.api` `Drone(...).fc.control()`, unmodified, against the real service.
"""

import logging
import statistics
import threading
import time

import pytest
from fake_fc_stream import GUIDED_MODE, STABILIZE_MODE, Rig, SimFC, make_settings, tof_payload
from fake_services import run_dir  # noqa: F401

from swarm import bus
from swarm.api import Applied, Drone, LeaseHeld, LeaseRequired, NotArmed, NotGuided
from swarm.fc.commands import Commands


class RealClock:
    """The fake FC's `clock.t` on the real monotonic clock."""

    @property
    def t(self):
        return time.monotonic()

    def __call__(self):
        return time.monotonic()


class Live:
    """swarm-fc as `main()` builds it (publisher, command server, service), looped in a thread; the FC is a `SimFC`."""

    def __init__(self, mode=GUIDED_MODE, armed=True, alt=0.5, obstacles=False):
        clock = RealClock()
        self.sim = SimFC(clock)
        self.sim.custom_mode, self.sim.armed, self.sim.system_status = mode, armed, 4 if armed else 3
        if alt is not None:
            self.sim.give_position(alt)
        self.publisher = bus.Publisher("fc")
        self.rig = Rig(clock, self.sim, make_settings(), logging.getLogger("test.fc.live"))
        self.rig.service._publish = self.publisher.publish
        self.service = self.rig.service
        self.commands = Commands(self.service)
        self.server = bus.CommandServer("fc", self.commands.handlers(), service="swarm-fc", version="test",
                                        snapshot=self.publisher.snapshot, log=logging.getLogger("test.fc.live"))
        self.commands.attach(self.server)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="live-fc", daemon=True)
        self.errors = []
        self.feeder = threading.Thread(target=self._feed, name="live-tof", daemon=True) if obstacles else None   # track D: N5

    def _loop(self):
        try:
            while not self.stop.is_set():
                self.sim.tick()
                self.service.step(0.0)
                self.server.poll(2)
        except Exception as exc:  # noqa: BLE001 - a crash must fail the test, not hang it
            self.errors.append(exc)

    def _feed(self):
        while not self.stop.is_set():                           # swarm-tof's tof.obstacles at 10 Hz
            self.rig.tof.push(tof_payload(self.rig.clock))
            time.sleep(0.1)

    def __enter__(self):
        self.thread.start()
        if self.feeder is not None:
            self.feeder.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (self.service.connected and self.service.altitude_m() is not None):
            time.sleep(0.02)
        assert self.service.connected, "the live service never saw the FC"
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(3)
        if self.feeder is not None:
            self.feeder.join(3)
        self.service.close()
        self.server.close()
        self.publisher.close()
        assert self.errors == []


def wait_for(predicate, timeout_s=3.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached in time")


def test_every_reply_is_under_200_ms_with_the_stream_running(run_dir, capsys):  # noqa: F811
    with Live() as live:
        client = bus.CommandClient("fc", "timing", timeout_s=1.0)
        lease = client.call("acquire", {"client": "timing", "ttl_s": 2.0})["lease"]
        times = []
        for n in range(200):
            cmd, args = [("set_velocity", {"forward": 0.3, "right": 0.0, "up": 0.0, "yaw_rate": 5.0}),
                         ("set_velocity", {"forward": 0.1, "right": 0.1, "up": 0.0}),
                         ("renew", {}), ("set_altitude", {"alt_m": 0.8})][n % 4]
            started = time.perf_counter()
            client.call(cmd, args, lease=lease)
            times.append(time.perf_counter() - started)
            time.sleep(0.02)
        client.call("release", lease=lease)
        client.close()
        median, worst = statistics.median(times) * 1000, max(times) * 1000
        sent = live.service.sent["SET_POSITION_TARGET_LOCAL_NED"]
    with capsys.disabled():
        print(f"\nTIMING: {len(times)} commands, median {median:.2f} ms, max {worst:.2f} ms, {sent} setpoints streamed meanwhile")
    assert len(times) == 200 and worst < 200 and sent >= 20


def test_every_reply_is_still_under_200_ms_with_obstacles_flowing_and_the_stream_keeps_its_rate(run_dir):  # noqa: F811
    with Live(obstacles=True) as live:
        client = bus.CommandClient("fc", "timing", timeout_s=1.0)
        lease = client.call("acquire", {"client": "timing", "ttl_s": 2.0})["lease"]
        times = []
        started_at, setpoints_at = time.monotonic(), live.service.sent["SET_POSITION_TARGET_LOCAL_NED"]
        for n in range(100):
            started = time.perf_counter()
            client.call("set_velocity", {"forward": 0.3, "right": 0.0, "up": 0.0, "yaw_rate": 5.0}, lease=lease)
            times.append(time.perf_counter() - started)
            time.sleep(0.02)
        elapsed = time.monotonic() - started_at
        stream_hz = (live.service.sent["SET_POSITION_TARGET_LOCAL_NED"] - setpoints_at) / elapsed
        client.call("release", lease=lease)
        client.close()
        obstacle_hz = live.service.sent["OBSTACLE_DISTANCE"] / (time.monotonic() - started_at + 0.5)
    assert max(times) * 1000 < 200 and 7 <= stream_hz <= 12 and obstacle_hz >= 5


def make_drone(client="api_test"):
    return Drone(client=client, snapshot_timeout_s=0.5)


def test_swarm_api_control_against_the_real_service(run_dir):  # noqa: F811
    with Live() as live:
        wait_for(lambda: live.service.status_body()["connected"])
        first, second = make_drone("first"), make_drone("second")
        try:
            with first.fc.control(ttl_s=0.5) as ctl:
                assert ctl.active
                wait_for(lambda: (first.fc.status is not None and first.fc.status.lease is not None))
                with pytest.raises(LeaseHeld) as held:                       # a second program
                    with second.fc.control():
                        pytest.fail("must not enter")
                assert held.value.details["held_by"] == "first"
                ok = ctl.set_velocity(forward=2.0, right=0.0, up=0.0, yaw_rate=0.0)
                assert ok == Applied({"forward": 0.5, "right": 0.0, "up": 0.0, "yaw_rate": 0.0}, True)
                assert ctl.set_altitude(1.0).applied == {"alt_m": 1.0, "climb_mps": 0.3}
                wait_for(lambda: live.service.sent["SET_POSITION_TARGET_LOCAL_NED"] >= 3)
                live.sim.custom_mode = STABILIZE_MODE                         # the pilot leaves GUIDED
                live.sim.next_beat = time.monotonic()
                wait_for(lambda: live.service.mode == "STABILIZE")
                with pytest.raises(NotGuided):
                    ctl.set_velocity(0.1, 0.0, 0.0)
                assert ctl.active and not ctl.lost                            # the lease survived
                live.sim.custom_mode, live.sim.armed = GUIDED_MODE, False
                live.sim.next_beat = time.monotonic()
                wait_for(lambda: live.service.mode == "GUIDED" and not live.service.armed)
                with pytest.raises(NotArmed):
                    ctl.set_velocity(0.1, 0.0, 0.0)
                ctl.hold()
            assert live.service.lease.status() is None                       # released on exit
            wait_for(lambda: first.fc.status is not None and first.fc.status.lease is None)
            with second.fc.control():                                         # free again
                pass
            with pytest.raises(LeaseRequired):
                ctl.hold()
        finally:
            first.close()
            second.close()
        assert 211 not in [c for c, *_ in live.sim.commands]
