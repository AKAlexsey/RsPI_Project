"""swarm.api `drone.fc.control()` against the fake fc (contract §4.2): the lease, the gates, the clamps and the lost lease."""

import logging
import threading
import time

import pytest

from fake_services import FakeFc, run_dir  # noqa: F401
from swarm import bus
from swarm.api import Applied, Drone, LeaseHeld, LeaseRequired, NotArmed, NotGuided


@pytest.fixture
def make_drone():
    drones = []

    def make(**kwargs):
        kwargs.setdefault("snapshot_timeout_s", 0.2)
        drone = Drone(client=kwargs.pop("client", "pytest"), **kwargs)
        drones.append(drone)
        return drone

    yield make
    for drone in drones:
        drone.close()


def wait_for(predicate, timeout_s=3.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached in time")


def renew_threads():
    return [t for t in threading.enumerate() if t.name == "swarm-api-renew"]


# 1. the lease --------------------------------------------------------------------------------------------------------


def test_acquire_renew_and_release_on_a_normal_exit(run_dir, make_drone):
    with FakeFc() as fc:
        drone = make_drone()
        with drone.fc.control(ttl_s=0.3) as ctl:
            assert ctl.active and not ctl.lost and ctl.ttl_s == 0.3
            assert fc.lease_token and fc.lease_client == "pytest"
            wait_for(lambda: len(fc.commands("renew")) >= 3)  # renewed every ttl/3 = 0.1 s
            assert all(r["lease"] == fc.lease_token for r in fc.commands("renew"))
            assert len(renew_threads()) == 1
        assert fc.lease_token is None and len(fc.commands("release")) == 1
        assert fc.holds == 1  # the service holds after a release in GUIDED
        assert not ctl.active and not ctl.lost
        assert renew_threads() == []
        renews = len(fc.commands("renew"))
        time.sleep(0.25)
        assert len(fc.commands("renew")) == renews  # no renew after the exit


def test_the_lease_is_released_when_the_body_raises(run_dir, make_drone):
    with FakeFc() as fc:
        drone = make_drone()
        with pytest.raises(ZeroDivisionError):
            with drone.fc.control():
                1 / 0  # noqa: B018
        assert fc.lease_token is None and len(fc.commands("release")) == 1
        assert renew_threads() == []


def test_the_lease_is_released_on_ctrl_c(run_dir, make_drone):
    with FakeFc() as fc:
        drone = make_drone()
        with pytest.raises(KeyboardInterrupt):
            with drone.fc.control():
                raise KeyboardInterrupt
        assert fc.lease_token is None and len(fc.commands("release")) == 1


def test_lease_held_by_another_client_propagates_and_starts_no_thread(run_dir, make_drone):
    with FakeFc() as fc:
        other = make_drone(client="other_program")
        mine = make_drone(client="mine")
        with other.fc.control():
            with pytest.raises(LeaseHeld) as caught:
                with mine.fc.control():
                    pytest.fail("must not enter")
            assert caught.value.details["held_by"] == "other_program"
            assert len(renew_threads()) == 1  # only the other program's
        assert fc.lease_token is None
        with mine.fc.control():  # free again
            assert fc.lease_client == "mine"


def test_a_control_can_be_entered_only_once(run_dir, make_drone):
    with FakeFc():
        ctl = make_drone().fc.control()
        with ctl:
            with pytest.raises(RuntimeError):
                ctl.__enter__()
        with pytest.raises(RuntimeError):
            ctl.__enter__()
        with pytest.raises(LeaseRequired, match="released"):
            ctl.hold()


def test_closing_the_drone_releases_an_open_lease(run_dir):
    with FakeFc() as fc:
        drone = Drone(client="pytest", snapshot_timeout_s=0.2)
        ctl = drone.fc.control(ttl_s=0.5)
        ctl.__enter__()
        assert fc.lease_token
        drone.close()
        assert fc.lease_token is None and renew_threads() == []
        assert len(fc.commands("release")) == 1


# 2. movement ---------------------------------------------------------------------------------------------------------


def test_set_velocity_in_guided_and_armed_is_applied_and_clamped(run_dir, make_drone):
    with FakeFc() as fc:
        with make_drone().fc.control() as ctl:
            ok = ctl.set_velocity(forward=0.3, right=0, up=0, yaw_rate=10)
            assert ok == Applied({"forward": 0.3, "right": 0.0, "up": 0.0, "yaw_rate": 10.0}, False)
            fast = ctl.set_velocity(forward=2.0, right=0.0, up=1.0, yaw_rate=200)
            assert fast.clamped is True
            assert fast.applied["forward"] == pytest.approx(0.5) and fast.applied["up"] == 0.3 and fast.applied["yaw_rate"] == 45.0
            sent = fc.commands("set_velocity")
            assert sent[0]["args"] == {"forward": 0.3, "right": 0.0, "up": 0.0, "yaw_rate": 10.0} and sent[0]["lease"] == fc.lease_token
            assert len(sent) == 2  # never repeated by the API


def test_setpoints_are_never_repeated_by_the_api(run_dir, make_drone):
    with FakeFc() as fc:
        with make_drone().fc.control(ttl_s=0.3) as ctl:
            ctl.set_velocity(0.2, 0, 0)
            time.sleep(0.8)  # the renew thread runs, the setpoint is not re-sent
            assert len(fc.commands("set_velocity")) == 1
            assert len(fc.commands("renew")) >= 3


def test_set_altitude_hold_and_gripper(run_dir, make_drone):
    with FakeFc() as fc:
        with make_drone().fc.control() as ctl:
            assert ctl.set_altitude(1.0) == Applied({"alt_m": 1.0}, False)
            high = ctl.set_altitude(3.0, climb_mps=1.0)
            assert high.clamped and high.applied == {"alt_m": 1.5, "climb_mps": 0.3}
            assert ctl.hold() is None
            assert ctl.gripper("open") == "open"
            assert [r["cmd"] for r in fc.received if r["cmd"] in ("set_altitude", "hold", "gripper")] == ["set_altitude", "set_altitude", "hold", "gripper"]
            assert fc.commands("set_altitude")[1]["args"] == {"alt_m": 3.0, "climb_mps": 1.0}


def test_up_above_the_altitude_limit_is_cut_to_zero(run_dir, make_drone):
    with FakeFc(alt_m=1.5):
        with make_drone().fc.control() as ctl:
            result = ctl.set_velocity(0, 0, 0.2)
            assert result.clamped and result.applied["up"] == 0.0


def test_outside_guided_movement_raises_not_guided_but_hold_is_accepted(run_dir, make_drone):
    with FakeFc(mode="LOITER") as fc:
        with make_drone().fc.control() as ctl:
            with pytest.raises(NotGuided, match="LOITER"):
                ctl.set_velocity(0.1, 0, 0)
            with pytest.raises(NotGuided):
                ctl.set_altitude(1.0)
            ctl.hold()  # any mode
            assert ctl.gripper("close") == "close"  # any mode
            assert ctl.active  # not_guided doesn't cost the lease (contract §4.2 rule 3)
            fc.mode = "GUIDED"
            assert ctl.set_velocity(0.1, 0, 0).clamped is False  # the program can wait and resume


def test_disarmed_movement_raises_not_armed(run_dir, make_drone):
    with FakeFc(armed=False):
        with make_drone().fc.control() as ctl:
            with pytest.raises(NotArmed):
                ctl.set_velocity(0.1, 0, 0)


def test_a_disconnected_fc_raises_fc_unavailable(run_dir, make_drone):
    with FakeFc(connected=False):
        with make_drone().fc.control() as ctl:
            with pytest.raises(bus.FcUnavailable):
                ctl.set_velocity(0.1, 0, 0)


def test_bad_arguments_are_refused_before_anything_is_sent(run_dir, make_drone):
    with FakeFc() as fc:
        with make_drone().fc.control() as ctl:
            for bad in (float("nan"), float("inf")):
                with pytest.raises(bus.BadArg):
                    ctl.set_velocity(bad, 0, 0)
            with pytest.raises(bus.BadArg):
                ctl.set_altitude(float("nan"))
            with pytest.raises(bus.BadArg):
                ctl.gripper("wiggle")
            assert fc.commands("set_velocity") == [] and fc.commands("gripper") == []


def test_the_gripper_waits_up_to_three_seconds(run_dir, make_drone):
    with FakeFc() as fc:
        fc.gripper_delay_s = 1.4  # longer than the default 1 s timeout, shorter than the gripper's 3 s
        drone = make_drone()
        with drone.fc.control(ttl_s=0.6) as ctl:
            started = time.monotonic()
            assert ctl.gripper("open") == "open"
            assert 1.3 < time.monotonic() - started < 2.5
            assert ctl.active  # the renew thread kept the lease alive during the wait (its own socket)
            with pytest.raises(bus.CommandTimeout):
                drone.command("fc", "gripper", {"action": "close"}, lease=fc.lease_token)  # a plain call: the 1 s default


# 3. a lost lease -----------------------------------------------------------------------------------------------------


def test_when_the_lease_runs_out_the_control_is_lost_and_nothing_more_is_sent(run_dir, make_drone, caplog):
    caplog.set_level(logging.WARNING, logger="swarm.api.fc")
    with FakeFc() as fc:
        fc.renew_blocked = True  # the renews don't reach the service: the lease ends after its ttl
        with make_drone().fc.control(ttl_s=0.2) as ctl:
            wait_for(lambda: ctl.lost)
            assert ctl.lost and not ctl.active and "renew failed" in ctl.lost_reason
            sent_before = len(fc.received)
            with pytest.raises(LeaseRequired, match="lost"):
                ctl.set_velocity(0.1, 0, 0)
            with pytest.raises(LeaseRequired):
                ctl.hold()
            with pytest.raises(LeaseRequired):
                ctl.set_altitude(1.0)
            with pytest.raises(LeaseRequired):
                ctl.gripper("open")
            assert len(fc.received) == sent_before  # nothing was sent
            assert fc.holds >= 1  # the service held when the lease ran out
            wait_for(lambda: renew_threads() == [])  # the renew thread stopped: a lost lease is never silently renewed
        assert sum("lease lost" in r.getMessage() for r in caplog.records) == 1


def test_a_lease_that_the_service_dropped_marks_the_control_lost_on_the_next_command(run_dir, make_drone):
    with FakeFc() as fc:
        with make_drone().fc.control(ttl_s=2.0) as ctl:  # renew every 0.67 s: the command comes first
            fc.expire_lease()
            wait_for(lambda: fc.lease_token is None)
            with pytest.raises(LeaseRequired):
                ctl.set_velocity(0.1, 0, 0)
            assert ctl.lost and "lease_required" in ctl.lost_reason
            sent = len(fc.received)
            with pytest.raises(LeaseRequired):
                ctl.set_velocity(0.1, 0, 0)
            assert len(fc.received) == sent


def test_an_fc_service_that_stops_makes_the_control_lost_and_exit_is_quick(run_dir, make_drone):
    fc = FakeFc().start()
    try:
        drone = make_drone(command_timeout_s=0.3)
        started = time.monotonic()
        with drone.fc.control(ttl_s=0.3) as ctl:
            fc.stop()  # the service dies
            wait_for(lambda: ctl.lost)
            with pytest.raises(LeaseRequired):
                ctl.hold()
        assert time.monotonic() - started < 4  # the best-effort release gave up quickly, no hang
    finally:
        fc.stop()


def test_there_is_no_arm_disarm_or_mode_call():
    from swarm.api import fc as fc_module

    public = {n for n in dir(fc_module.Control) if not n.startswith("_")}
    assert public == {"lost", "lost_reason", "active", "release", "set_velocity", "set_altitude", "hold", "gripper"}
    assert not {n for n in dir(fc_module.FcNamespace) if any(w in n for w in ("arm", "mode", "takeoff", "land"))}
