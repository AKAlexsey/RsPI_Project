"""D5: the control mode file (`swarm.fc.control_mode`) and how swarm-fc follows it while running, without a restart.

Time is fake (`Rig.run`); the mode file is a real temp file written the way swarm-control writes it (tmp + rename).
"""

import logging
import os
import stat

import pytest
from fake_fc_stream import FakeClock, Rig, SimFC, make_settings, write_mode
from test_fc_never_send import assert_only_allowed, scenario_stream_running

from swarm.fc import control_mode

GUIDED = 4


# ---- read_mode ------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,expected", [
    ("pilot\n", "pilot"), ("follower\n", "follower"), ("pilot", "pilot"), ("  follower \n\n", "follower"), ("\tpilot\r\n", "pilot"),
])
def test_a_valid_file_gives_its_mode_and_no_problem(tmp_path, text, expected):
    path = tmp_path / "mode"
    path.write_text(text)
    assert control_mode.read_mode(path) == (expected, None)


@pytest.mark.parametrize("text", ["", "\n", "Pilot\n", "auto\n", "pilot follower\n", "pilot\nfollower\n", "x" * 500])
def test_an_empty_or_invalid_file_gives_pilot_and_a_problem(tmp_path, text):
    path = tmp_path / "mode"
    path.write_text(text)
    mode, problem = control_mode.read_mode(path)
    assert mode == "pilot" and problem and str(path) in problem and "expected one of pilot, follower" in problem
    assert len(problem) < 200                                       # a long garbage line is cut


def test_a_missing_file_gives_pilot_and_a_problem(tmp_path):
    assert control_mode.read_mode(tmp_path / "nothing") == ("pilot", f"{tmp_path / 'nothing'} is missing")


def test_an_unreadable_file_gives_pilot_and_a_problem(tmp_path):
    path = tmp_path / "mode"
    path.write_text("follower\n")
    path.chmod(0)
    if os.access(path, os.R_OK):
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        pytest.skip("running as a user that can read a mode 0 file")
    mode, problem = control_mode.read_mode(path)
    assert mode == "pilot" and "not readable" in problem


def test_a_directory_or_binary_file_gives_pilot_and_a_problem(tmp_path):
    assert control_mode.read_mode(tmp_path)[0] == "pilot" and control_mode.read_mode(tmp_path)[1]
    binary = tmp_path / "bin"
    binary.write_bytes(b"\xff\xfe\x00pilot")
    mode, problem = control_mode.read_mode(binary)
    assert mode == "pilot" and problem


# ---- the watcher ------------------------------------------------------------------------------------------------------------------------


class Ticker:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_the_watcher_reads_at_start_and_reports_a_change_within_one_check_period(tmp_path):
    clock = Ticker()
    path = write_mode(tmp_path / "mode", "pilot")
    watcher = control_mode.ModeWatcher(path, clock)
    assert (watcher.mode, watcher.problem) == ("pilot", None)
    write_mode(path, "follower")
    clock.t += 0.5
    assert watcher.poll(clock.t) is None and watcher.mode == "pilot"          # not yet: at most one look per second
    clock.t += 0.5
    assert watcher.poll(clock.t) == "follower" and watcher.mode == "follower"
    clock.t += 1.0
    assert watcher.poll(clock.t) is None                                       # unchanged: no repeat


def test_the_watcher_looks_at_most_once_per_period_and_reads_only_on_a_change(tmp_path, monkeypatch):
    clock = Ticker()
    path = write_mode(tmp_path / "mode", "pilot")
    watcher = control_mode.ModeWatcher(path, clock)
    stats, reads = [], []
    real_stat, real_read = watcher._stat, control_mode.read_mode
    monkeypatch.setattr(watcher, "_stat", lambda: stats.append(1) or real_stat())
    monkeypatch.setattr(control_mode, "read_mode", lambda p: reads.append(1) or real_read(p))
    for _ in range(500):                                                       # 5 s of 10 ms steps
        clock.t += 0.01
        watcher.poll(clock.t)
    assert 4 <= len(stats) <= 5 and reads == []                                     # ~1 per second, and no read: nothing changed
    write_mode(path, "follower")
    clock.t += 1.0
    watcher.poll(clock.t)
    assert len(reads) == 1


def test_the_watcher_goes_to_pilot_with_a_problem_when_the_file_breaks_and_back_when_it_is_fixed(tmp_path):
    clock = Ticker()
    path = write_mode(tmp_path / "mode", "follower")
    watcher = control_mode.ModeWatcher(path, clock)
    assert watcher.mode == "follower"
    write_mode(path, "bogus")
    clock.t += 1
    assert watcher.poll(clock.t) == "pilot" and watcher.problem
    os.remove(path)
    clock.t += 1
    assert watcher.poll(clock.t) is None and watcher.mode == "pilot" and "missing" in watcher.problem   # still pilot: no change reported
    write_mode(path, "follower")
    clock.t += 1
    assert watcher.poll(clock.t) == "follower" and watcher.problem is None


def test_a_rewrite_with_the_same_value_is_not_a_change(tmp_path):
    clock = Ticker()
    path = write_mode(tmp_path / "mode", "pilot")
    watcher = control_mode.ModeWatcher(path, clock)
    write_mode(path, "pilot")
    clock.t += 1
    assert watcher.poll(clock.t) is None


def test_the_watcher_uses_its_own_clock_when_poll_gets_no_time(tmp_path):
    clock = Ticker()
    path = write_mode(tmp_path / "mode", "pilot")
    watcher = control_mode.ModeWatcher(path, clock)
    write_mode(path, "follower")
    clock.t += 2
    assert watcher.poll() == "follower"


# ---- the service ----------------------------------------------------------------------------------------------------------------------------


def mode_rig(tmp_path, mode="pilot", log=None):
    clock = FakeClock()
    path = write_mode(tmp_path / "fc_control.mode", mode) if mode is not None else str(tmp_path / "fc_control.mode")
    rig = Rig(clock, SimFC(clock), make_settings(FC_CONTROL_MODE_FILE=path), log=log)
    return rig, path


def test_a_switch_is_published_at_once_and_logged_once(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    rig, path = mode_rig(tmp_path, log=logging.getLogger("test.fc"))
    rig.run(3)
    assert rig.pub.last("fc.status")["control_mode"] == "pilot"
    before = rig.pub.count("fc.status")
    write_mode(path, "follower")
    rig.run(1.05)                                                              # one check period (+ the 10 ms step grain)
    assert rig.pub.last("fc.status")["control_mode"] == "follower"
    first_follower = next(i for i, p in enumerate(rig.pub.of("fc.status")) if p["control_mode"] == "follower")
    assert first_follower >= before
    rig.run(5)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("control mode ")]
    assert lines == ["control mode pilot -> follower"]
    write_mode(path, "pilot")
    rig.run(1.05)
    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("control mode ")][-1] == "control mode follower -> pilot"
    assert rig.pub.last("fc.status")["control_mode"] == "pilot"


def test_the_status_is_published_at_once_not_at_the_next_periodic_report(tmp_path):
    rig, path = mode_rig(tmp_path)
    rig.run(3)
    rig.service._next_status = rig.clock.t + 100                              # the periodic report is far away
    write_mode(path, "follower")
    rig.run(1.05)
    assert rig.pub.last("fc.status")["control_mode"] == "follower"


def test_the_file_is_looked_at_about_once_per_second(tmp_path, monkeypatch):
    rig, _ = mode_rig(tmp_path)
    calls = []
    real = rig.service.modes._stat
    monkeypatch.setattr(rig.service.modes, "_stat", lambda: calls.append(1) or real())
    rig.run(10)
    assert 9 <= len(calls) <= 11


def test_a_switch_leaves_the_lease_and_a_running_stream_untouched(tmp_path):
    rig, path = mode_rig(tmp_path)
    stream = rig.service.stream
    rig.sim.custom_mode, rig.sim.armed, rig.sim.system_status = GUIDED, True, 4
    rig.sim.give_position(0.5)
    rig.sim.next_beat = rig.clock.t
    rig.run(2)
    lease = rig.service.acquire_lease("tester", 2.0)["lease"]

    def fly(seconds):
        t0, n0 = rig.clock.t, len(rig.sim.setpoints)
        for _ in range(round(seconds / 0.1)):
            stream.set_velocity({"forward": 0.2, "right": 0.0, "up": 0.0, "yaw_rate": 0.0}, rig.clock.t)
            rig.service.lease.renew(lease)                                     # the renew is still OK after the switch
            rig.run(0.1)
        return (len(rig.sim.setpoints) - n0) / (rig.clock.t - t0)

    rate_before = fly(3)
    assert rate_before == pytest.approx(10, rel=0.2)                            # the stream really runs (FC_SETPOINT_RATE_HZ=10)
    for mode in ("follower", "pilot", "follower"):
        write_mode(path, mode)
        rate_during = fly(2)
        assert rate_during == pytest.approx(rate_before, rel=0.1), mode
        assert rig.service.lease.status()["client"] == "tester"
        assert rig.pub.last("fc.status")["lease"]["client"] == "tester"
    assert rig.pub.last("fc.status")["control_mode"] == "follower"
    assert rig.service.stream.next_due(rig.clock.t) is not None                # the stream is still running
    assert not rig.service.lease.poll()                                        # no lease event: nothing expired, nothing released
    assert rig.opened and len(rig.opened) == 1                                  # the MAVLink link was never reopened
    assert_only_allowed(rig)


def test_the_stream_scenario_with_switches_every_second_is_unchanged(tmp_path):
    rig, path = mode_rig(tmp_path)
    plain_clock = FakeClock()
    plain = Rig(plain_clock, SimFC(plain_clock), make_settings())
    scenario_stream_running(plain)
    flipping = {"n": 0}
    real_run = rig.run

    def run(seconds):
        for _ in range(max(1, round(seconds))):
            flipping["n"] += 1
            write_mode(path, "follower" if flipping["n"] % 2 else "pilot")
            real_run(seconds / max(1, round(seconds)))
    rig.run = run
    scenario_stream_running(rig)
    assert len(rig.sim.setpoints) == len(plain.sim.setpoints)
    assert rig.sim.commands == plain.sim.commands


def test_a_missing_file_gives_pilot_one_warning_and_a_note_in_the_detail(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    rig, path = mode_rig(tmp_path, mode=None, log=logging.getLogger("test.fc"))
    rig.sim.alive = True
    rig.run(20)
    assert rig.pub.last("fc.status")["control_mode"] == "pilot"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "control mode file" in r.getMessage()]
    assert len(warnings) == 1 and "is missing" in warnings[0].getMessage()      # rate-limited: one in 20 s
    service = rig.pub.last("fc.service")
    assert service["state"] == "ok" and "control mode file" in service["detail"] and "using pilot" in service["detail"]
    rig.run(15)                                                                 # past the limit: one more, not one per step
    assert len([r for r in caplog.records if "control mode file" in r.getMessage() and r.levelno == logging.WARNING]) == 2


def test_an_invalid_file_gives_pilot_and_the_note_and_fixing_it_clears_both(tmp_path):
    rig, path = mode_rig(tmp_path, mode="follower!")
    rig.run(3)
    assert rig.pub.last("fc.status")["control_mode"] == "pilot"
    assert "follower!" in rig.pub.last("fc.service")["detail"]
    write_mode(path, "follower")
    rig.run(2)
    assert rig.pub.last("fc.status")["control_mode"] == "follower"
    assert "control mode file" not in rig.pub.last("fc.service")["detail"]


def test_a_follower_file_that_disappears_falls_back_to_pilot_and_publishes_it(tmp_path):
    rig, path = mode_rig(tmp_path, mode="follower")
    rig.run(3)
    assert rig.pub.last("fc.status")["control_mode"] == "follower"
    os.remove(path)
    rig.run(1.5)
    assert rig.pub.last("fc.status")["control_mode"] == "pilot"
    assert "is missing" in rig.pub.last("fc.service")["detail"]


def test_the_fc_state_is_not_failed_by_a_bad_mode_file(tmp_path):
    rig, _ = mode_rig(tmp_path, mode=None)
    rig.run(5)
    assert rig.service.connected and rig.service.health()[0] == "ok"
