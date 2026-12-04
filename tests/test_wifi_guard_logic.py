"""Wi-Fi guard decision logic (spec 8.3): a fake clock, no hardware, every rule of the table."""

import pytest

from swarm.wifi_guard import logic
from swarm.wifi_guard.logic import (
    ACTION_BLOCK, ACTION_NONE, ACTION_UNBLOCK, BLOCKED, ENFORCE, JUMPER_FITTED, JUMPER_NOT_FITTED, JUMPER_UNKNOWN, MONITOR, OFF,
    RFKILL_UNKNOWN, UNBLOCKED, WIFI_OFF, WIFI_ON, Config, GuardLogic, Heartbeat,
)

DELAY, TIMEOUT = 10.0, 3.0


class Sim:
    """Drives GuardLogic like the daemon: one `tick` per call at an explicit time, with the newest heartbeat held between ticks."""

    def __init__(self, mode=ENFORCE, rfkill=UNBLOCKED, jumper=JUMPER_NOT_FITTED):
        self.logic = GuardLogic(Config(disarm_delay_s=DELAY, heartbeat_timeout_s=TIMEOUT))
        self.mode, self.rfkill, self.jumper = mode, rfkill, jumper
        self.heartbeat = None

    def tick(self, now, armed=None, rfkill=None, jumper=None, mode=None):
        """`armed` True/False = a heartbeat arrived at `now`; None = none arrived (the last one stays)."""
        if armed is not None:
            self.heartbeat = Heartbeat(at=now, armed=armed)
        if mode is not None:
            self.mode = mode
        if rfkill is not None:
            self.rfkill = rfkill
        if jumper is not None:
            self.jumper = jumper
        decision = self.logic.decide(self.mode, now, self.heartbeat, self.jumper, self.rfkill)
        # What the daemon would do: the action changes the radio.
        if decision.action == ACTION_BLOCK:
            self.rfkill = BLOCKED
        elif decision.action == ACTION_UNBLOCK:
            self.rfkill = UNBLOCKED
        return decision


# ---- enforce ----
def test_enforce_no_heartbeat_keeps_wifi_on():
    sim = Sim()
    for now in (0, 1, 60):
        d = sim.tick(now)
        assert (d.wifi, d.action, d.reason, d.changed) == (WIFI_ON, ACTION_NONE, logic.REASON_NO_HEARTBEAT, False)


def test_enforce_no_heartbeat_unblocks_a_blocked_radio_once():
    sim = Sim(rfkill=BLOCKED)
    assert sim.tick(0).action == ACTION_UNBLOCK
    assert sim.tick(1).action == ACTION_NONE


def test_enforce_armed_blocks_immediately_then_stays_quiet():
    sim = Sim()
    d = sim.tick(0, armed=True)
    assert (d.wifi, d.action, d.reason, d.changed) == (WIFI_OFF, ACTION_BLOCK, logic.REASON_ARMED, True)
    d = sim.tick(1, armed=True)
    assert (d.wifi, d.action, d.changed) == (WIFI_OFF, ACTION_NONE, False)


def test_enforce_disarmed_waits_for_the_delay_then_unblocks():
    sim = Sim()
    sim.tick(0, armed=True)
    d = sim.tick(1, armed=False)  # disarmed streak starts here
    assert (d.wifi, d.action, d.reason) == (WIFI_OFF, ACTION_NONE, logic.REASON_DISARM_WAIT)
    for now in range(2, 11):
        assert sim.tick(now, armed=False).wifi == WIFI_OFF  # 9 s of disarm at t=10
    d = sim.tick(11, armed=False)  # exactly DELAY seconds
    assert (d.wifi, d.action, d.reason, d.changed) == (WIFI_ON, ACTION_UNBLOCK, logic.REASON_DISARMED, True)


def test_enforce_disarm_delay_edge():
    sim = Sim()
    sim.tick(0, armed=True)
    sim.tick(1, armed=False)
    assert sim.tick(10.99, armed=False).wifi == WIFI_OFF
    assert sim.tick(11.0, armed=False).wifi == WIFI_ON


def test_enforce_arming_flicker_never_toggles_the_radio():
    sim = Sim()
    actions = [sim.tick(0, armed=True).action]
    actions += [sim.tick(t, armed=False).action for t in (1, 2, 3, 4)]  # disarmed for 4 s
    actions += [sim.tick(5, armed=True).action]  # armed again inside the delay
    actions += [sim.tick(t, armed=True).action for t in (6, 7)]
    assert actions == [ACTION_BLOCK] + [ACTION_NONE] * 7
    # the streak restarted: it needs a full DELAY from the new disarm
    sim.tick(8, armed=False)
    assert sim.tick(17.9, armed=False).wifi == WIFI_OFF
    assert sim.tick(18.0, armed=False).action == ACTION_UNBLOCK


def test_enforce_disarmed_while_wifi_was_never_blocked_stays_on():
    sim = Sim()
    for now in (0, 1, 5, 20):
        d = sim.tick(now, armed=False)
        assert (d.wifi, d.action, d.changed) == (WIFI_ON, ACTION_NONE, False)


def test_enforce_heartbeat_timeout_edge():
    sim = Sim()
    assert sim.tick(0, armed=True).wifi == WIFI_OFF
    assert sim.tick(TIMEOUT).wifi == WIFI_OFF  # exactly the timeout: still fresh
    d = sim.tick(TIMEOUT + 0.01)  # more than the timeout without a heartbeat
    assert (d.wifi, d.action, d.reason, d.changed) == (WIFI_ON, ACTION_UNBLOCK, logic.REASON_HEARTBEAT_LOST, True)


def test_enforce_heartbeat_returns_armed_after_a_gap_blocks_again():
    sim = Sim()
    sim.tick(0, armed=True)
    sim.tick(10)  # lost: unblocked
    d = sim.tick(11, armed=True)
    assert (d.wifi, d.action) == (WIFI_OFF, ACTION_BLOCK)


def test_enforce_heartbeat_gap_resets_the_disarm_streak():
    sim = Sim()
    sim.tick(0, armed=True)
    sim.tick(1, armed=False)
    sim.tick(2, armed=False)
    sim.tick(10)  # stale: Wi-Fi on, streak gone
    sim.tick(11, armed=True)  # armed again: off
    sim.tick(12, armed=False)  # new streak starts at 12
    assert sim.tick(21.9, armed=False).wifi == WIFI_OFF
    assert sim.tick(22.0, armed=False).wifi == WIFI_ON


def test_enforce_jumper_fitted_forces_wifi_on_even_when_armed_and_warns_once():
    sim = Sim(jumper=JUMPER_FITTED)
    d = sim.tick(0, armed=True)
    assert (d.wifi, d.action, d.reason) == (WIFI_ON, ACTION_NONE, logic.REASON_JUMPER)
    assert d.notice and d.notice[0] == "warning"
    assert sim.tick(1, armed=True).notice is None  # change-only


def test_enforce_jumper_fitted_unblocks_a_blocked_radio():
    sim = Sim(rfkill=BLOCKED, jumper=JUMPER_FITTED)
    assert sim.tick(0, armed=True).action == ACTION_UNBLOCK


def test_enforce_jumper_removed_while_armed_blocks_again():
    sim = Sim(jumper=JUMPER_FITTED)
    sim.tick(0, armed=True)
    sim.tick(1, armed=True)
    d = sim.tick(2, armed=True, jumper=JUMPER_NOT_FITTED)
    assert (d.wifi, d.action, d.reason) == (WIFI_OFF, ACTION_BLOCK, logic.REASON_ARMED)
    # fitted again while armed: warned again (a new occurrence)
    d = sim.tick(3, armed=True, jumper=JUMPER_FITTED)
    assert d.notice and d.notice[0] == "warning" and d.wifi == WIFI_ON


def test_enforce_jumper_fitted_while_disarmed_has_no_warning():
    sim = Sim(jumper=JUMPER_FITTED)
    assert sim.tick(0, armed=False).notice is None


def test_enforce_jumper_unknown_is_treated_as_fitted_with_an_error():
    sim = Sim(rfkill=BLOCKED, jumper=JUMPER_UNKNOWN)
    d = sim.tick(0, armed=True)
    assert (d.wifi, d.action, d.reason) == (WIFI_ON, ACTION_UNBLOCK, logic.REASON_JUMPER_UNKNOWN)
    assert d.notice and d.notice[0] == "error"
    assert sim.tick(1, armed=True).notice is None
    # the GPIO works again: the armed state takes over
    assert sim.tick(2, armed=True, jumper=JUMPER_NOT_FITTED).wifi == WIFI_OFF
    # and breaks again: the error is reported again
    assert sim.tick(3, armed=True, jumper=JUMPER_UNKNOWN).notice[0] == "error"


def test_enforce_jumper_does_not_restart_the_disarm_streak():
    sim = Sim()
    sim.tick(0, armed=True)
    sim.tick(1, armed=False)  # streak at 1
    sim.tick(2, armed=False, jumper=JUMPER_FITTED)
    d = sim.tick(11, armed=False, jumper=JUMPER_NOT_FITTED)  # fitted until 11, then removed: 10 s of disarm counted
    assert d.wifi == WIFI_ON


def test_enforce_reblocks_when_someone_unblocks_the_radio_while_armed():
    sim = Sim()
    sim.tick(0, armed=True)
    d = sim.tick(1, armed=True, rfkill=UNBLOCKED)
    assert d.action == ACTION_BLOCK


def test_enforce_unreadable_rfkill_acts_once_per_change_not_every_tick():
    sim = Sim(rfkill=RFKILL_UNKNOWN)
    assert sim.tick(0).action == ACTION_UNBLOCK  # first tick: make sure it is on
    sim.rfkill = RFKILL_UNKNOWN
    assert sim.tick(1).action == ACTION_NONE
    sim.rfkill = RFKILL_UNKNOWN
    assert sim.tick(2, armed=True).action == ACTION_BLOCK
    sim.rfkill = RFKILL_UNKNOWN
    assert sim.tick(3, armed=True).action == ACTION_NONE


# ---- monitor ----
@pytest.mark.parametrize("rfkill", [UNBLOCKED, BLOCKED, RFKILL_UNKNOWN])
def test_monitor_never_acts(rfkill):
    sim = Sim(mode=MONITOR, rfkill=rfkill)
    for now, armed in ((0, True), (1, True), (2, False), (13, False), (14, None), (20, None)):
        assert sim.tick(now, armed=armed).action == ACTION_NONE


def test_monitor_reports_the_would_be_transition_only_when_it_changes():
    sim = Sim(mode=MONITOR)
    changes = []
    for now, armed in ((0, False), (1, True), (2, True), (3, True), (4, False), (14, False), (15, False), (16, None), (30, None)):
        d = sim.tick(now, armed=armed)
        if d.changed:
            changes.append((now, d.wifi, d.reason))
    assert changes == [(1, WIFI_OFF, logic.REASON_ARMED), (14, WIFI_ON, logic.REASON_DISARMED)]


def test_monitor_would_be_follows_the_same_rules_as_enforce():
    sim = Sim(mode=MONITOR)
    assert sim.tick(0, armed=True).wifi == WIFI_OFF
    assert sim.tick(1, armed=True, jumper=JUMPER_FITTED).wifi == WIFI_ON
    assert sim.tick(2, armed=True, jumper=JUMPER_NOT_FITTED).wifi == WIFI_OFF
    assert sim.tick(6).wifi == WIFI_ON  # heartbeat lost


# ---- off ----
def test_off_never_blocks_even_when_armed():
    sim = Sim(mode=OFF)
    for now in range(5):
        d = sim.tick(now, armed=True)
        assert (d.wifi, d.action) == (WIFI_ON, ACTION_NONE)


def test_off_unblocks_a_blocked_radio_once_per_occurrence():
    sim = Sim(mode=OFF, rfkill=BLOCKED)
    assert sim.tick(0).action == ACTION_UNBLOCK
    assert sim.tick(1, rfkill=BLOCKED).action == ACTION_NONE  # still blocked: not retried every tick
    assert sim.tick(2, rfkill=UNBLOCKED).action == ACTION_NONE
    assert sim.tick(3, rfkill=BLOCKED).action == ACTION_UNBLOCK  # a new occurrence


def test_off_with_unreadable_rfkill_does_nothing():
    assert Sim(mode=OFF, rfkill=RFKILL_UNKNOWN).tick(0).action == ACTION_NONE


# ---- mode changes (spec 8.3: leaving enforce unblocks) ----
@pytest.mark.parametrize("new_mode", [MONITOR, OFF])
def test_leaving_enforce_while_armed_unblocks(new_mode):
    sim = Sim()
    assert sim.tick(0, armed=True).action == ACTION_BLOCK
    d = sim.tick(1, armed=True, mode=new_mode)
    assert d.action == ACTION_UNBLOCK
    assert d.reason == logic.REASON_MODE_LEFT_ENFORCE
    assert sim.tick(2, armed=True).action == ACTION_NONE


@pytest.mark.parametrize("state", [BLOCKED, RFKILL_UNKNOWN])
def test_leaving_enforce_unblocks_even_when_the_state_is_not_readable(state):
    sim = Sim()
    sim.tick(0, armed=True)
    assert sim.tick(1, armed=True, mode=OFF, rfkill=state).action == ACTION_UNBLOCK


def test_leaving_enforce_with_an_unblocked_radio_needs_no_action():
    sim = Sim()
    sim.tick(0)
    assert sim.tick(1, mode=MONITOR).action == ACTION_NONE


def test_monitor_after_leaving_enforce_reports_the_would_be_block():
    sim = Sim()
    sim.tick(0, armed=True)
    d = sim.tick(1, armed=True, mode=MONITOR)
    assert d.action == ACTION_UNBLOCK
    assert d.wifi == WIFI_OFF and d.changed  # monitor starts from "on" and would block now


def test_entering_enforce_while_armed_blocks_at_once():
    sim = Sim(mode=MONITOR)
    sim.tick(0, armed=True)
    d = sim.tick(1, armed=True, mode=ENFORCE)
    assert (d.wifi, d.action) == (WIFI_OFF, ACTION_BLOCK)


# ---- input checks ----
@pytest.mark.parametrize("kwargs", [{"mode": "panic"}, {"jumper": "maybe"}, {"rfkill_state": "dunno"}])
def test_invalid_inputs_raise(kwargs):
    args = {"mode": ENFORCE, "now": 0.0, "heartbeat": None, "jumper": JUMPER_NOT_FITTED, "rfkill_state": UNBLOCKED, **kwargs}
    with pytest.raises(ValueError):
        GuardLogic().decide(**args)


def test_default_config_values():
    assert Config() == Config(disarm_delay_s=10.0, heartbeat_timeout_s=3.0)
