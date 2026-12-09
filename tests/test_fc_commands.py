"""The swarm-fc command handlers (D4 Pass C) on the fake FC: lease, movement gates, error order, gripper, status, journal.

The handlers are called directly (`Commands` needs no socket); `Rig` runs the service on a fake clock.
"""

import logging

import pytest
from fake_fc_stream import GUIDED_MODE, STABILIZE_MODE, FakeClock, Rig, SimFC, make_settings

from swarm import bus
from swarm.fc.commands import Commands

VEL = {"forward": 0.2, "right": 0.0, "up": 0.0, "yaw_rate": 0.0}
MOVEMENT = [("set_velocity", VEL), ("set_altitude", {"alt_m": 1.0}), ("hold", {}), ("gripper", {"action": "open"})]


class Harness:
    def __init__(self, mode=GUIDED_MODE, armed=True, alt=0.5, **env):
        clock = FakeClock()
        self.sim = SimFC(clock)
        self.sim.custom_mode, self.sim.armed, self.sim.system_status = mode, armed, 4 if armed else 3
        if alt is not None:
            self.sim.give_position(alt)
        self.rig = Rig(clock, self.sim, make_settings(**env))
        self.service = self.rig.service
        self.commands = Commands(self.service)
        self.handlers = self.commands.handlers()
        self.replies, self.errors = [], []
        self.service.gripper.attach(lambda req, result: self.replies.append((req.cmd, result)),
                                    lambda req, code, msg, **d: self.errors.append((req.cmd, code, msg)))
        self.rig.run(2)
        self.token = None
        self.n = 0

    def run(self, seconds):
        self.rig.run(seconds)

    def call(self, cmd, args=None, lease="auto"):
        self.n += 1
        token = self.token if lease == "auto" else lease
        return self.handlers[cmd](bus.Request(id=f"r{self.n}", client="test", cmd=cmd, args=args or {}, lease=token))

    def acquire(self, ttl_s=2.0, client="test"):
        self.token = self.call("acquire", {"client": client, "ttl_s": ttl_s}, lease=None)["lease"]
        return self.token

    def set_fc(self, mode=None, armed=None, alive=None):
        if mode is not None:
            self.sim.custom_mode = mode
        if armed is not None:
            self.sim.armed = armed
        if alive is not None:
            self.sim.alive = alive
        self.sim.next_beat = self.rig.clock.t
        self.run(0.2)

    def setpoints(self):
        return len(self.sim.setpoints)


def code_of(exc_info):
    return exc_info.value.code


# ---- lease commands ---------------------------------------------------------------------------------------------------------------------


def test_acquire_renew_release_reply_shapes():
    h = Harness()
    got = h.call("acquire", {"client": "prog", "ttl_s": 1.5}, lease=None)
    assert set(got) == {"lease", "ttl_s"} and got["ttl_s"] == 1.5
    h.token = got["lease"]
    assert h.call("renew") == {"expires_in_s": 1.5}
    assert h.call("release") == {}
    with pytest.raises(bus.LeaseRequired):
        h.call("renew")


def test_a_second_client_gets_lease_held_with_the_holder():
    h = Harness()
    h.acquire(client="first")
    with pytest.raises(bus.LeaseHeld) as caught:
        h.call("acquire", {"client": "second"}, lease=None)
    assert caught.value.details == {"held_by": "first"}


def test_lease_commands_work_while_the_fc_is_disconnected():
    h = Harness()
    h.set_fc(alive=False)
    h.run(4)
    assert not h.service.connected
    h.acquire()
    assert h.call("renew")["expires_in_s"] == 2.0
    assert h.call("release") == {}


def test_acquire_without_ttl_uses_the_default_and_a_bad_ttl_is_bad_arg():
    h = Harness(FC_LEASE_TTL_DEFAULT_S="0.7")
    assert h.call("acquire", {"client": "x"}, lease=None)["ttl_s"] == 0.7
    h.service.lease.release(h.service.lease._token)
    with pytest.raises(bus.BadArg):
        h.call("acquire", {"client": "x", "ttl_s": 9}, lease=None)


# ---- movement: the happy path and the replies -------------------------------------------------------------------------------------------


def test_set_velocity_in_guided_and_armed_is_applied_clamped_and_streamed():
    h = Harness()
    h.acquire()
    got = h.call("set_velocity", {"forward": 2.0, "right": 0.0, "up": 0.0, "yaw_rate": 90.0})
    assert got == {"applied": {"forward": 0.5, "right": 0.0, "up": 0.0, "yaw_rate": 45.0}, "clamped": True}
    before = h.setpoints()
    h.run(0.3)
    assert h.setpoints() > before
    assert h.sim.setpoints[-1]["vel"][0] == pytest.approx(0.5)


def test_set_velocity_up_is_cut_to_zero_without_an_altitude_estimate():
    h = Harness(alt=None)
    h.acquire()
    got = h.call("set_velocity", {"forward": 0, "right": 0, "up": 0.2})
    assert got["applied"]["up"] == 0.0 and got["clamped"] is True


def test_set_altitude_is_applied_and_clamped():
    h = Harness()
    h.acquire()
    assert h.call("set_altitude", {"alt_m": 1.0, "climb_mps": 0.2}) == {"applied": {"alt_m": 1.0, "climb_mps": 0.2}, "clamped": False}
    got = h.call("set_altitude", {"alt_m": 5.0})
    assert got == {"applied": {"alt_m": 1.5, "climb_mps": 0.3}, "clamped": True}


def test_hold_sends_one_zero_setpoint_and_stops_the_stream():
    h = Harness()
    h.acquire()
    h.call("set_velocity", VEL)
    h.run(0.3)
    assert h.call("hold") == {}
    n = h.setpoints()
    assert n >= 1 and h.sim.setpoints[-1]["vel"] == (0.0, 0.0, 0.0)
    h.run(1.0)
    assert h.setpoints() == n                                        # the hold itself went out on the call, then silence
    assert h.sim.setpoints[-1]["vel"] == (0.0, 0.0, 0.0)


def test_hold_outside_guided_is_a_noop_that_replies():
    h = Harness(mode=STABILIZE_MODE, armed=False)
    h.acquire()
    assert h.call("hold") == {}
    h.run(0.5)
    assert h.setpoints() == 0


# ---- §4.4: leaving GUIDED, disarm, FC loss ------------------------------------------------------------------------------------------------


def test_leaving_guided_gives_not_guided_and_the_lease_survives():
    h = Harness()
    h.acquire()
    h.call("set_velocity", VEL)
    h.run(0.3)
    h.set_fc(mode=STABILIZE_MODE)
    n = h.setpoints()
    h.run(1.0)
    assert h.setpoints() == n                                      # sending stopped at once
    with pytest.raises(bus.NotGuided) as caught:
        h.call("set_velocity", VEL)
    assert "FC mode is STABILIZE" in caught.value.msg
    assert h.call("renew") == {"expires_in_s": 2.0}                 # the lease is alive
    h.run(0.3)
    assert h.rig.pub.last("fc.status")["lease"]["client"] == "test"


def test_disarm_gives_not_armed():
    h = Harness()
    h.acquire()
    h.set_fc(armed=False)
    with pytest.raises(bus.NotArmed):
        h.call("set_velocity", VEL)
    with pytest.raises(bus.NotArmed):
        h.call("set_altitude", {"alt_m": 1.0})
    assert h.call("renew")


def test_fc_heartbeat_loss_gives_fc_unavailable_and_sends_nothing():
    h = Harness()
    h.acquire()
    h.call("set_velocity", VEL)
    h.run(0.3)
    h.set_fc(alive=False)
    h.run(4)
    assert not h.service.connected
    h.acquire()                                                      # the lease ran out meanwhile; lease commands work without an FC
    n = h.setpoints()
    for cmd, args in MOVEMENT[:3]:
        with pytest.raises(bus.FcUnavailable):
            h.call(cmd, args)
    h.run(1)
    assert h.setpoints() == n


# ---- §4.2: the token on every command -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cmd,args", MOVEMENT)
def test_every_movement_command_needs_the_token(cmd, args):
    h = Harness()
    with pytest.raises(bus.LeaseRequired):                          # no lease held at all
        h.call(cmd, args, lease=None)
    h.acquire(client="owner")
    with pytest.raises(bus.LeaseHeld) as caught:                    # a lease is held, ours is missing or wrong
        h.call(cmd, args, lease=None)
    assert caught.value.details["held_by"] == "owner"
    with pytest.raises(bus.LeaseHeld):
        h.call(cmd, args, lease="wrong")
    h.run(0.1)
    assert h.setpoints() == 0 and 211 not in [c for c, *_ in h.sim.commands]


def test_an_expired_lease_gives_lease_required():
    h = Harness()
    h.acquire(ttl_s=0.3)
    h.run(0.5)
    with pytest.raises(bus.LeaseRequired):
        h.call("set_velocity", VEL)


# ---- §4.5 ---------------------------------------------------------------------------------------------------------------------------------


def test_set_altitude_without_an_altitude_estimate_is_rejected():
    h = Harness(alt=None)
    h.acquire()
    with pytest.raises(bus.Rejected) as caught:
        h.call("set_altitude", {"alt_m": 1.0})
    assert caught.value.msg == "no altitude estimate"


# ---- §4.8: the order of the error codes ------------------------------------------------------------------------------------------------------


def test_bad_arg_beats_the_lease():
    h = Harness()                                                   # no lease at all
    with pytest.raises(bus.BadArg):
        h.call("set_velocity", {"forward": "x"}, lease=None)
    with pytest.raises(bus.BadArg):
        h.call("set_altitude", {"alt_m": -1}, lease=None)
    with pytest.raises(bus.BadArg):
        h.call("gripper", {"action": "wave"}, lease=None)


def test_the_lease_beats_fc_unavailable():
    h = Harness()
    h.set_fc(alive=False)
    h.run(4)
    with pytest.raises(bus.LeaseRequired):
        h.call("set_velocity", VEL, lease=None)
    with pytest.raises(bus.LeaseRequired):
        h.call("hold", lease=None)


def test_fc_unavailable_beats_not_guided():
    h = Harness(mode=STABILIZE_MODE, armed=False)
    h.set_fc(alive=False)
    h.run(4)
    h.acquire()
    with pytest.raises(bus.FcUnavailable):
        h.call("set_velocity", VEL)


def test_not_guided_beats_not_armed():
    h = Harness(mode=STABILIZE_MODE, armed=False)
    h.acquire()
    with pytest.raises(bus.NotGuided):
        h.call("set_velocity", VEL)


def test_not_armed_beats_no_altitude():
    h = Harness(armed=False, alt=None)
    h.acquire()
    with pytest.raises(bus.NotArmed):
        h.call("set_altitude", {"alt_m": 1.0})


# ---- §4.6: the gripper -------------------------------------------------------------------------------------------------------------------


def gripper_commands(h):
    return [(p1, p2) for c, p1, p2 in h.sim.commands if c == 211]


def test_gripper_accepted_replies_with_the_action():
    h = Harness(mode=STABILIZE_MODE, armed=False)                    # any mode
    h.acquire()
    assert h.call("gripper", {"action": "close"}) is bus.DEFERRED
    assert h.replies == []                                           # not before the ACK
    h.run(0.1)
    assert h.replies == [("gripper", {"action": "close"})] and h.errors == []
    assert gripper_commands(h) == [(1.0, 1.0)]
    h.call("gripper", {"action": "open"})
    h.run(0.1)
    assert gripper_commands(h)[-1] == (1.0, 0.0)


def test_gripper_denied_is_rejected_with_the_result_name():
    h = Harness()
    h.sim.ack_result[211] = 2
    h.acquire()
    h.call("gripper", {"action": "open"})
    h.run(0.1)
    assert h.errors == [("gripper", "rejected", "DENIED")] and h.replies == []


def test_gripper_in_progress_keeps_waiting_then_accepts():
    h = Harness()
    h.sim.ack_script[211] = [5, 0]
    h.acquire()
    h.call("gripper", {"action": "open"})
    h.run(0.1)
    assert h.replies == [("gripper", {"action": "open"})]


def test_gripper_in_progress_alone_times_out():
    h = Harness()
    h.sim.ack_script[211] = [5]
    h.acquire(ttl_s=2.0)
    h.call("gripper", {"action": "open"})
    h.run(1.9)
    assert h.errors == [] and h.service.gripper.pending
    h.run(0.3)
    assert h.errors == [("gripper", "rejected", "no ack")]


def test_gripper_without_an_ack_says_no_ack_after_the_timeout():
    h = Harness(FC_GRIPPER_ACK_TIMEOUT_S="1.0")
    h.sim.ack_script[211] = []
    h.acquire()
    h.call("gripper", {"action": "open"})
    h.run(0.9)
    assert h.errors == []
    h.run(0.3)
    assert h.errors == [("gripper", "rejected", "no ack")] and not h.service.gripper.pending


def test_a_second_gripper_command_while_waiting_is_busy_and_other_commands_are_answered():
    h = Harness()
    h.sim.ack_script[211] = []
    h.acquire()
    h.call("gripper", {"action": "open"})
    with pytest.raises(bus.Rejected) as caught:
        h.call("gripper", {"action": "close"})
    assert caught.value.msg == "gripper busy"
    assert h.call("renew")["expires_in_s"] == 2.0                    # not blocked
    assert h.call("set_velocity", VEL)["clamped"] is False
    assert h.call("hold") == {}
    assert len(gripper_commands(h)) == 1                             # the busy one was never sent


def test_gripper_while_the_fc_is_lost_is_fc_unavailable_and_a_waiting_one_is_answered_with_it():
    h = Harness(FC_HEARTBEAT_TIMEOUT_S="1.0")
    h.sim.ack_script[211] = []
    h.acquire()
    h.call("gripper", {"action": "open"})
    h.set_fc(alive=False)
    h.run(1.5)
    assert h.errors == [("gripper", "fc_unavailable", "FC lost while waiting for the gripper")]
    with pytest.raises(bus.FcUnavailable):
        h.call("gripper", {"action": "open"})


def test_a_send_failure_on_the_gripper_is_fc_unavailable():
    h = Harness()
    h.acquire()
    h.service.link.send_gripper = lambda action: (_ for _ in ()).throw(OSError("boom"))
    with pytest.raises(bus.FcUnavailable):
        h.call("gripper", {"action": "open"})
    assert not h.service.gripper.pending


def test_a_late_or_unasked_gripper_ack_is_ignored():
    h = Harness()
    h.service.gripper.on_ack(0)
    assert h.replies == [] and h.errors == []


# ---- status, counters, journal ---------------------------------------------------------------------------------------------------------------


def test_status_carries_the_lease_and_the_limits_and_publishes_a_change_at_once():
    h = Harness()
    assert h.rig.pub.last("fc.status")["lease"] is None
    h.acquire(client="prog", ttl_s=1.0)
    h.rig.pub.clear()
    h.run(0.05)
    status = h.rig.pub.last("fc.status")                              # well before the 2 Hz period
    assert status["lease"]["client"] == "prog" and 0 < status["lease"]["expires_in_s"] <= 1.0
    assert status["limits"] == {"max_speed_mps": 0.5, "max_climb_mps": 0.3, "max_alt_m": 1.5, "max_yaw_rate_dps": 45.0}
    h.rig.pub.clear()
    h.run(1.2)                                                        # nobody renews: it expires
    assert h.rig.pub.last("fc.status")["lease"] is None


def test_fc_service_has_the_sent_counters_with_all_six_keys():
    h = Harness()
    assert set(h.rig.pub.last("fc.service")["sent"]) == {"HEARTBEAT", "COMMAND_LONG/511", "COMMAND_LONG/512", "COMMAND_LONG/211",
                                                         "SET_POSITION_TARGET_LOCAL_NED", "OBSTACLE_DISTANCE"}
    assert h.rig.pub.last("fc.service")["sent"]["SET_POSITION_TARGET_LOCAL_NED"] == 0
    h.acquire()
    h.call("set_velocity", VEL)
    h.call("gripper", {"action": "open"})
    h.run(1.5)
    sent = h.rig.pub.last("fc.service")["sent"]
    assert sent["COMMAND_LONG/211"] == 1 and sent["SET_POSITION_TARGET_LOCAL_NED"] >= 2 and sent["HEARTBEAT"] >= 2
    assert sent["COMMAND_LONG/511"] == 7 and sent["COMMAND_LONG/512"] == 1


def test_one_journal_line_per_lease_change_and_a_rate_limited_clamp_line(caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    h = Harness()
    h.acquire(ttl_s=0.5)
    for _ in range(20):
        h.call("set_velocity", {"forward": 2.0, "right": 0, "up": 0})
        h.run(0.1)
    h.run(1.0)                                                        # expires
    h.acquire()
    h.call("release")
    h.run(0.1)
    texts = [r.getMessage() for r in caplog.records]
    assert sum("lease acquired by test" in t for t in texts) == 2
    assert sum("lease expired" in t for t in texts) == 1 and sum("lease released" in t for t in texts) == 1
    clamp = [t for t in texts if "clamped" in t]
    assert 1 <= len(clamp) <= 2 and "1 clamped" in clamp[0]            # 20 clamps in ~2 s: one line, then the 5 s gap
    assert not any("set_velocity" in t and "applied" in t for t in texts)        # no per-setpoint line


def test_a_lease_expiry_in_guided_holds_once():
    h = Harness()
    h.acquire(ttl_s=0.3)
    h.call("set_velocity", VEL)
    h.run(0.25)
    h.run(1.0)
    zero = [sp for sp in h.sim.setpoints if sp["vel"] == (0.0, 0.0, 0.0)]
    assert len(zero) == 1
