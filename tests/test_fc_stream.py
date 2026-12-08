"""The setpoint stream (D4 Pass B): gate, rate, timeout hold, lease events, ceiling, altitude controller, counters.

The service runs on the fake FC (tests/fake_fc_stream.py), which records every SET_POSITION_TARGET_LOCAL_NED with the mode and armed
flag of the last HEARTBEAT it emitted, and flies the velocity it receives.
"""

import math

import pytest
from fake_fc_stream import GUIDED_MODE, STABILIZE_MODE, FakeClock, Rig, SimFC, make_settings

from swarm.fc import altitude, safety
from swarm.fc import link as fc_link
from swarm.fc.setpoint import FcState, Stream

LIMITS = safety.Limits(0.5, 0.3, 1.5, 45.0)


def guided_rig(alt=None, armed=True, **env):
    clock = FakeClock()
    sim = SimFC(clock)
    sim.custom_mode, sim.armed, sim.system_status = GUIDED_MODE, armed, 4
    if alt is not None:
        sim.give_position(alt)
    rig = Rig(clock, sim, make_settings(**env))
    rig.run(2)
    assert rig.service.connected and rig.service.mode == "GUIDED"
    return rig


def vel(forward=0.0, right=0.0, up=0.0, yaw_rate=0.0):
    return safety.velocity({"forward": forward, "right": right, "up": up, "yaw_rate": yaw_rate}, LIMITS, 1.0)[0]


def refreshing(rig, seconds, *, velocity=None, altitude_target=None, every=0.1):
    """Refresh the targets every `every` s (the way a client program does) while the simulated time runs."""
    for _ in range(round(seconds / every)):
        if velocity is not None:
            rig.service.stream.set_velocity(velocity, rig.clock.t)
        if altitude_target is not None:
            rig.service.stream.set_altitude(altitude_target, rig.clock.t)
        rig.run(every)


def is_zero(setpoint):
    return setpoint["vel"] == (0.0, 0.0, 0.0) and setpoint["yaw_rate"] == 0.0


# ---- the wire format ---------------------------------------------------------------------------------------------------------


def test_the_setpoint_message_is_body_offset_velocity_plus_yaw_rate():
    rig = guided_rig()
    refreshing(rig, 0.3, velocity=vel(0.3, -0.2, -0.1, 30.0))
    sp = rig.sim.setpoints[-1]
    assert sp["target"] == (rig.settings.sysid, 1) and sp["frame"] == 9 and sp["mask"] == 0x05C7
    assert sp["vel"] == pytest.approx((0.3, -0.2, 0.1))                    # vz = -up
    assert sp["yaw_rate"] == pytest.approx(math.radians(30.0)) and sp["yaw"] == 0.0
    assert sp["pos"] == (0.0, 0.0, 0.0) and sp["acc"] == (0.0, 0.0, 0.0)


def test_the_type_mask_ignores_position_acceleration_and_yaw_only():
    ignored = {1, 2, 4, 64, 128, 256, 1024}
    assert fc_link.SETPOINT_TYPE_MASK == sum(ignored) == 1479
    assert not fc_link.SETPOINT_TYPE_MASK & (8 | 16 | 32 | 2048 | 512)      # vx vy vz, yaw rate and force_set stay clear


def test_link_send_gripper_arguments():
    sim = SimFC(FakeClock())
    rig = Rig(sim.clock, sim)
    rig.run(1)
    rig.service.link.send_gripper("open")
    rig.service.link.send_gripper("close")
    assert rig.conn.sent[-2:] == [("command_long_send", (1, 1, 211, 0, 1.0, 0.0, 0, 0, 0, 0, 0)),
                                  ("command_long_send", (1, 1, 211, 0, 1.0, 1.0, 0, 0, 0, 0, 0))]
    with pytest.raises(ValueError):
        rig.service.link.send_gripper("squeeze")
    assert rig.service.sent["COMMAND_LONG/211"] == 2


# ---- rate, timeout, lease ----------------------------------------------------------------------------------------------------


def test_about_ten_setpoints_per_second_while_refreshed():
    rig = guided_rig()
    refreshing(rig, 0.3, velocity=vel(0.2))
    before = len(rig.sim.setpoints)
    refreshing(rig, 1.0, velocity=vel(0.2))
    assert 9 <= len(rig.sim.setpoints) - before <= 11
    assert all(sp["vel"][0] == pytest.approx(0.2) for sp in rig.sim.setpoints)


def test_the_rate_follows_the_setting():
    rig = guided_rig(FC_SETPOINT_RATE_HZ="20")
    before = len(rig.sim.setpoints)
    refreshing(rig, 1.0, velocity=vel(0.2), every=0.05)
    assert 19 <= len(rig.sim.setpoints) - before <= 21


def test_without_a_refresh_exactly_one_hold_then_silence():
    rig = guided_rig()
    rig.service.stream.set_velocity(vel(0.2), rig.clock.t)
    rig.run(0.45)
    moving = len(rig.sim.setpoints)
    assert 4 <= moving <= 5 and not any(is_zero(sp) for sp in rig.sim.setpoints)
    rig.run(0.2)                                                           # past setpoint_timeout_s (0.5 s)
    assert len(rig.sim.setpoints) == moving + 1 and is_zero(rig.sim.setpoints[-1])
    rig.run(3.0)
    assert len(rig.sim.setpoints) == moving + 1                            # silence


def test_lease_expiry_sends_one_hold():
    rig = guided_rig()
    lease = rig.service.lease
    lease.acquire("t", 0.4)
    refreshing(rig, 0.3, velocity=vel(0.2))
    assert not any(is_zero(sp) for sp in rig.sim.setpoints)
    rig.run(0.3)                                                           # the lease (not renewed) ends at 0.4 s
    assert lease.status() is None
    moving = [sp for sp in rig.sim.setpoints if not is_zero(sp)]
    zeros = [sp for sp in rig.sim.setpoints if is_zero(sp)]
    assert len(zeros) == 1 and rig.sim.setpoints[-1] is zeros[0]
    count = len(rig.sim.setpoints)
    rig.run(3.0)
    assert len(rig.sim.setpoints) == count and moving


def test_release_sends_one_hold_and_stops_the_stream_at_once():
    rig = guided_rig()
    token = rig.service.lease.acquire("t")["lease"]
    refreshing(rig, 0.25, velocity=vel(0.2))
    rig.service.lease.release(token)
    rig.run(0.05)
    assert is_zero(rig.sim.setpoints[-1]) and sum(is_zero(sp) for sp in rig.sim.setpoints) == 1
    count = len(rig.sim.setpoints)
    rig.run(2.0)                                                           # the velocity target would still have been fresh
    assert len(rig.sim.setpoints) == count


def test_a_lease_ending_after_the_timeout_hold_adds_nothing():
    rig = guided_rig()
    rig.service.lease.acquire("t", 1.0)
    rig.service.stream.set_velocity(vel(0.2), rig.clock.t)
    rig.run(1.5)                                                           # timeout hold at 0.5 s, lease expiry at 1.0 s
    assert sum(is_zero(sp) for sp in rig.sim.setpoints) == 1


def test_hold_sends_one_zero_setpoint_and_clears_both_targets():
    rig = guided_rig(alt=0.5)
    refreshing(rig, 0.3, velocity=vel(0.2), altitude_target={"alt_m": 1.0, "climb_mps": 0.3})
    rig.service.stream.hold(rig.clock.t)
    assert is_zero(rig.sim.setpoints[-1])
    count = len(rig.sim.setpoints)
    rig.run(2.0)
    assert len(rig.sim.setpoints) == count


# ---- the gate ----------------------------------------------------------------------------------------------------------------


def hb_now(rig):
    rig.sim.next_beat = rig.clock.t


def test_leaving_guided_stops_the_stream_without_a_hold():
    rig = guided_rig()
    token = rig.service.lease.acquire("t", 2.0)["lease"]
    refreshing(rig, 0.5, velocity=vel(0.2))
    rig.sim.custom_mode = STABILIZE_MODE
    hb_now(rig)
    t_hb = rig.clock.t
    count = len(rig.sim.setpoints)
    refreshing(rig, 1.0, velocity=vel(0.2))                                # a client that keeps talking changes nothing
    late = [sp for sp in rig.sim.setpoints[count:] if sp["t"] > t_hb + 0.1]
    assert late == [] and not any(is_zero(sp) for sp in rig.sim.setpoints)
    assert rig.service.mode == "STABILIZE" and rig.service.lease.status() is not None   # rule 3: the lease survives
    rig.service.lease.renew(token)
    rig.sim.custom_mode = GUIDED_MODE                                      # back in GUIDED: nothing resumes by itself
    hb_now(rig)
    count = len(rig.sim.setpoints)
    rig.run(2.0)
    assert len(rig.sim.setpoints) == count


def test_disarm_stops_the_stream():
    rig = guided_rig()
    refreshing(rig, 0.5, velocity=vel(0.2))
    rig.sim.armed = False
    hb_now(rig)
    t_hb = rig.clock.t
    refreshing(rig, 1.0, velocity=vel(0.2))
    assert not [sp for sp in rig.sim.setpoints if sp["t"] > t_hb + 0.1] and not any(is_zero(sp) for sp in rig.sim.setpoints)
    assert not rig.service.armed


def test_a_disarmed_fc_in_guided_gets_nothing():
    rig = guided_rig(armed=False)
    refreshing(rig, 1.0, velocity=vel(0.2))
    rig.service.stream.hold(rig.clock.t)
    assert rig.sim.setpoints == []


def test_guided_nogps_is_not_guided():
    rig = guided_rig()
    rig.sim.custom_mode = 20                                               # GUIDED_NOGPS
    hb_now(rig)
    rig.run(0.1)
    assert rig.service.mode == "GUIDED_NOGPS"
    count = len(rig.sim.setpoints)
    refreshing(rig, 1.0, velocity=vel(0.2))
    assert len(rig.sim.setpoints) == count


def test_fc_heartbeat_loss_stops_the_stream():
    rig = guided_rig()
    refreshing(rig, 0.5, velocity=vel(0.2))
    rig.sim.alive = False
    t_loss = rig.clock.t
    refreshing(rig, 6.0, velocity=vel(0.2))
    assert not rig.service.connected
    assert not [sp for sp in rig.sim.setpoints if sp["t"] > t_loss + rig.settings.heartbeat_timeout_s + 0.2]
    assert not any(is_zero(sp) for sp in rig.sim.setpoints)


# ---- altitude and the ceiling ------------------------------------------------------------------------------------------------


def test_altitude_controller_is_a_clamped_proportional_term():
    assert altitude.climb_rate(1.0, 0.5, 0.8, 0.3) == pytest.approx(0.3)           # 0.4 cut to the climb limit
    assert altitude.climb_rate(1.0, 0.9, 0.8, 0.3) == pytest.approx(0.08)
    assert altitude.climb_rate(0.5, 1.5, 0.8, 0.3) == pytest.approx(-0.3)
    assert altitude.climb_rate(1.0, 1.0, 0.8, 0.3) == 0.0


def test_the_altitude_target_is_reached_without_overshoot():
    rig = guided_rig(alt=0.5)
    peak = 0.0
    for _ in range(150):
        rig.service.stream.set_altitude(safety.altitude({"alt_m": 1.0, "climb_mps": 0.3}, LIMITS)[0], rig.clock.t)
        rig.run(0.1)
        peak = max(peak, rig.sim.alt_m)
    assert rig.sim.alt_m == pytest.approx(1.0, abs=0.05) and peak <= 1.0 + 1e-6
    assert max(sp["vel"][2] for sp in rig.sim.setpoints) <= 0                  # never a descent command on the way up


def test_a_target_above_max_alt_is_cut_and_never_exceeded():
    rig = guided_rig(alt=1.0)
    applied, clamped = safety.altitude({"alt_m": 3.0, "climb_mps": 0.3}, LIMITS)
    assert clamped and applied["alt_m"] == 1.5
    peak = 0.0
    for _ in range(300):
        rig.service.stream.set_altitude(applied, rig.clock.t)
        rig.run(0.1)
        peak = max(peak, rig.sim.alt_m)
    assert 1.4 < peak <= 1.5 + 1e-6


def test_the_ceiling_is_enforced_on_every_tick_of_a_repeated_climb():
    rig = guided_rig(alt=1.2)
    peak = 0.0
    for _ in range(100):
        rig.service.stream.set_velocity(vel(up=0.3), rig.clock.t)              # the same climb, again and again
        rig.run(0.1)
        peak = max(peak, rig.sim.alt_m)
    assert 1.5 <= peak <= 1.5 + 0.3 * 0.2                                      # stale position of at most one telemetry period
    assert rig.sim.setpoints[-1]["vel"][2] == 0.0 and rig.sim.setpoints[-1]["vel"][0] == 0.0
    assert rig.sim.alt_m == pytest.approx(peak)                               # it stopped climbing


def test_descending_is_allowed_at_the_ceiling():
    rig = guided_rig(alt=1.5)
    refreshing(rig, 0.5, velocity=vel(up=-0.2))
    assert rig.sim.setpoints[-1]["vel"][2] == pytest.approx(0.2)


def test_without_a_valid_altitude_a_climb_is_cut_to_zero_but_the_rest_flies():
    rig = guided_rig()                                                         # EKF flags say no position
    assert rig.service.altitude_m() is None
    refreshing(rig, 0.5, velocity=vel(0.2, 0.0, 0.2, 10.0))
    last = rig.sim.setpoints[-1]
    assert last["vel"] == pytest.approx((0.2, 0.0, 0.0)) and last["yaw_rate"] == pytest.approx(math.radians(10.0))
    refreshing(rig, 0.5, velocity=vel(0.0, 0.0, -0.2))                         # a descent is not cut
    assert rig.sim.setpoints[-1]["vel"][2] == pytest.approx(0.2)


def test_an_altitude_target_without_a_valid_altitude_is_dropped_with_one_zero_setpoint():
    rig = guided_rig()
    rig.service.stream.set_altitude({"alt_m": 1.0, "climb_mps": 0.3}, rig.clock.t)
    rig.run(0.3)
    assert len(rig.sim.setpoints) == 1 and is_zero(rig.sim.setpoints[0])
    rig.run(2.0)
    assert len(rig.sim.setpoints) == 1


def test_an_altitude_target_survives_a_velocity_with_up_zero_and_is_cancelled_by_a_nonzero_up():
    rig = guided_rig(alt=0.5)
    stream = rig.service.stream
    target = {"alt_m": 1.2, "climb_mps": 0.3}
    for _ in range(3):
        stream.set_altitude(target, rig.clock.t)
        stream.set_velocity(vel(forward=0.2, up=0.0), rig.clock.t)             # what swarm.api sends: `up` is always there
        rig.run(0.1)
    assert rig.sim.setpoints[-1]["vel"][0] == pytest.approx(0.2) and rig.sim.setpoints[-1]["vel"][2] < 0     # still climbing
    stream.set_velocity(vel(forward=0.2, up=-0.1), rig.clock.t)                # up != 0 cancels the altitude target
    rig.run(0.3)
    assert rig.sim.setpoints[-1]["vel"][2] == pytest.approx(0.1)
    stream.set_velocity(vel(forward=0.2, up=0.0), rig.clock.t)
    rig.run(0.3)
    assert rig.sim.setpoints[-1]["vel"][2] == 0.0                              # the altitude target is gone for good


def test_each_target_times_out_on_its_own():
    rig = guided_rig(alt=0.5)
    stream = rig.service.stream
    stream.set_altitude({"alt_m": 1.2, "climb_mps": 0.3}, rig.clock.t)
    for _ in range(8):                                                         # only the velocity is refreshed
        stream.set_velocity(vel(forward=0.2), rig.clock.t)
        rig.run(0.1)
    assert rig.sim.setpoints[-1]["vel"][0] == pytest.approx(0.2) and rig.sim.setpoints[-1]["vel"][2] == 0.0   # altitude target expired
    assert not any(is_zero(sp) for sp in rig.sim.setpoints)


# ---- the loop wake-up and the counters ---------------------------------------------------------------------------------------------


def test_next_due_follows_the_stream():
    sent = []
    stream = Stream(lambda *a: sent.append(a), timeout_s=0.5, rate_hz=10.0, kp=0.8, max_alt_m=1.5)
    state = FcState(True, "GUIDED", True, 1.0)
    assert stream.next_due(0.0) is None
    stream.tick(0.0, state)
    assert stream.next_due(0.0) is None and sent == []
    stream.set_velocity(vel(0.2), 10.0)
    assert stream.next_due(10.0) == 10.0
    stream.tick(10.0, state)
    assert stream.next_due(10.0) == pytest.approx(10.1)
    stream.tick(10.1, state)
    assert stream.next_due(10.1) == pytest.approx(10.2)
    stream.tick(10.7, FcState(True, "STABILIZE", True, 1.0))
    assert stream.next_due(10.7) is None and len(sent) == 2


def test_the_service_wakes_for_the_stream():
    rig = guided_rig()
    assert rig.service.wait_s() > 0.0
    rig.service.stream.set_velocity(vel(0.2), rig.clock.t)
    assert rig.service.wait_s() == 0.0


def test_counters_count_every_send_and_survive_a_reconnect():
    rig = guided_rig()
    refreshing(rig, 1.0, velocity=vel(0.2))
    sent = rig.service.sent
    assert sent["SET_POSITION_TARGET_LOCAL_NED"] == len(rig.sim.setpoints) >= 9
    assert sent["COMMAND_LONG/511"] > 0 and sent["COMMAND_LONG/512"] == 1 and sent["COMMAND_LONG/211"] == 0
    beats = sent["HEARTBEAT"]
    assert beats >= 2
    rig.conn.fail_recv = ConnectionRefusedError("refused")
    rig.run(4.0)
    assert len(rig.opened) == 2 and rig.service.link.counters is sent
    assert sent["HEARTBEAT"] > beats and sent["COMMAND_LONG/512"] == 2        # the new link counted on the same Counter
    assert sent["HEARTBEAT"] == sum(1 for name, _ in rig.sent() if name == "heartbeat_send")
