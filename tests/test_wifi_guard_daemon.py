"""The guard loop, the three adapters and the state file, against fakes (no MAVLink, GPIO, rfkill or systemd)."""

import json
import logging
import subprocess
import threading
from types import SimpleNamespace

import pytest

from swarm.wifi_guard import daemon, logic, mavsource, settings
from swarm.wifi_guard.jumper import Jumper
from swarm.wifi_guard.logic import BLOCKED, ENFORCE, MONITOR, OFF, RFKILL_UNKNOWN, UNBLOCKED, Config
from swarm.wifi_guard.mavsource import MavlinkSource
from swarm.wifi_guard.rfkill import Rfkill, RfkillError
from swarm.wifi_guard.state import StateWriter

CONFIG = Config(disarm_delay_s=10.0, heartbeat_timeout_s=3.0)


class FakeSource:
    def __init__(self):
        self.queue = []  # per poll: True / False (armed heartbeat) or None
        self.beats = 0
        self.closed = False
        self.last_error = ""

    def beat(self):
        self.beats += 1

    def poll(self):
        return self.queue.pop(0) if self.queue else None

    def close(self):
        self.closed = True


class FakeJumper:
    def __init__(self, value=logic.JUMPER_NOT_FITTED):
        self.value = value
        self.last_error = ""
        self.closed = False

    def read(self):
        return self.value

    def close(self):
        self.closed = True


class FakeRfkill:
    def __init__(self, state=UNBLOCKED, fail=False):
        self.radio = state
        self.calls = []
        self.fail = fail

    def state(self):
        return self.radio

    def block(self):
        self._do("block", BLOCKED)

    def unblock(self):
        self._do("unblock", UNBLOCKED)

    def _do(self, name, result):
        self.calls.append(name)
        if self.fail:
            raise RfkillError(f"rfkill {name} failed")
        self.radio = result


class FakeWriter:
    def __init__(self):
        self.writes = []

    def write(self, data, now):
        self.writes.append(data)


class Rig:
    def __init__(self, mode, state=UNBLOCKED, jumper=logic.JUMPER_NOT_FITTED, fail=False):
        self.now = 0.0
        self.source, self.jumper, self.rfkill, self.writer = FakeSource(), FakeJumper(jumper), FakeRfkill(state, fail), FakeWriter()
        self.guard = daemon.Guard(mode, CONFIG, self.source, self.jumper, self.rfkill, self.writer, clock=lambda: self.now,
                                  wall=lambda: 1000.0 + self.now, stamp=lambda: f"T+{self.now:g}")

    def tick(self, now, *heartbeats):
        """Advance the clock to `now` and run one tick; `heartbeats` are the armed flags the router delivered meanwhile."""
        self.now = now
        self.source.queue = list(heartbeats)
        return self.guard.tick()


# ---- the loop: enforce ----
def test_enforce_blocks_and_unblocks_at_the_right_ticks():
    rig = Rig(ENFORCE)
    rig.tick(0.0)
    rig.tick(0.5, True)  # armed heartbeat
    rig.tick(1.0)
    assert rig.rfkill.calls == ["block"]
    for t in (1.5, 2.0, 2.5, 3.0):
        rig.tick(t)  # still fresh at 3.5 - 0.5 = 3.0 s; no repeat of the block
    assert rig.rfkill.calls == ["block"]
    # heartbeat lost: more than 3 s after the last one (t=0.5) -> unblock at the first tick past 3.5 s
    rig.tick(3.5)
    assert rig.rfkill.calls == ["block"]
    rig.tick(4.0)
    assert rig.rfkill.calls == ["block", "unblock"]


def test_enforce_disarm_delay_counts_from_the_first_disarmed_tick():
    rig = Rig(ENFORCE)
    rig.tick(0.0, True)
    rig.tick(0.5, False)  # the streak starts here
    t = 0.5
    while t < 10.0:
        t += 0.5
        rig.tick(t, False)  # a disarmed heartbeat on every tick, up to 9.5 s of streak at t=10.0
    assert rig.rfkill.calls == ["block"]
    rig.tick(10.5, False)  # 10.0 s of streak
    assert rig.rfkill.calls == ["block", "unblock"]


def test_enforce_unblocks_after_exactly_the_delay():
    rig = Rig(ENFORCE)
    rig.tick(0.0, True)
    rig.tick(1.0, False)
    rig.tick(10.9, False)
    assert rig.rfkill.calls == ["block"]
    rig.tick(11.0, False)
    assert rig.rfkill.calls == ["block", "unblock"]


def test_enforce_without_fc_never_blocks():
    rig = Rig(ENFORCE)
    for i in range(40):
        rig.tick(i * 0.5)
    assert rig.rfkill.calls == []


def test_enforce_jumper_keeps_wifi_on_while_armed():
    rig = Rig(ENFORCE, jumper=logic.JUMPER_FITTED)
    for i in range(6):
        rig.tick(i * 0.5, True)
    assert rig.rfkill.calls == []


def test_start_unblocks_a_blocked_radio_and_stop_unblocks_in_enforce():
    rig = Rig(ENFORCE, state=BLOCKED)
    rig.tick(0.0)
    assert rig.rfkill.calls == ["unblock"]
    rig.tick(0.5, True)
    rig.tick(1.0, True)
    assert rig.rfkill.calls == ["unblock", "block"]
    rig.guard.shutdown()
    assert rig.rfkill.calls == ["unblock", "block", "unblock"]
    assert rig.source.closed and rig.jumper.closed


def test_a_failing_rfkill_is_retried_and_logged_once(caplog):
    rig = Rig(ENFORCE, fail=True)
    with caplog.at_level(logging.INFO, logger=daemon.NAME):
        rig.tick(0.0, True)
        rig.tick(0.5, True)
        rig.tick(1.0, True)
    assert rig.rfkill.calls == ["block", "block", "block"]  # retried every tick while the radio is wrong
    assert [r.message for r in caplog.records if "failed" in r.message].count("rfkill: rfkill block failed") == 1
    rig.rfkill.fail = False
    rig.tick(1.5, True)
    assert rig.rfkill.radio == BLOCKED


def test_shutdown_survives_a_failing_unblock(caplog):
    rig = Rig(ENFORCE, fail=True)
    with caplog.at_level(logging.INFO, logger=daemon.NAME):
        rig.guard.shutdown()
    assert rig.source.closed and rig.jumper.closed
    assert any("cannot unblock" in r.message for r in caplog.records)


# ---- the loop: monitor and off ----
def test_monitor_never_calls_rfkill_not_even_at_start_or_stop():
    rig = Rig(MONITOR, state=BLOCKED)
    for t, armed in ((0.0, None), (0.5, True), (1.0, True), (1.5, False), (12.0, False), (20.0, None)):
        rig.tick(t, *([] if armed is None else [armed]))
    rig.guard.shutdown()
    assert rig.rfkill.calls == []


def test_monitor_logs_the_would_be_transition_once(caplog):
    rig = Rig(MONITOR)
    with caplog.at_level(logging.INFO, logger=daemon.NAME):
        rig.tick(0.0, True)
        rig.tick(0.5, True)
        rig.tick(1.0, True)
        rig.tick(1.5, False)
        rig.tick(11.5, False)
        rig.tick(12.0, False)
    assert [r.message for r in caplog.records] == ["would block wifi: armed", "would unblock wifi: disarmed long enough"]


def test_off_mode_only_unblocks_a_blocked_radio():
    rig = Rig(OFF, state=BLOCKED)
    rig.tick(0.0, True)
    rig.tick(0.5, True)
    assert rig.rfkill.calls == ["unblock"]
    rig.guard.shutdown()
    assert rig.rfkill.calls == ["unblock"]


# ---- heartbeat, logging, state ----
def test_the_gcs_heartbeat_is_sent_once_per_second():
    rig = Rig(MONITOR)
    for i in range(9):  # ticks at 0, 0.5 ... 4.0
        rig.tick(i * 0.5)
    assert rig.source.beats == 5  # t = 0, 1, 2, 3, 4


def test_enforce_logs_changes_only(caplog):
    rig = Rig(ENFORCE)
    with caplog.at_level(logging.INFO, logger=daemon.NAME):
        for i in range(10):
            rig.tick(i * 0.5, True)  # armed for 10 ticks
    assert sorted(r.message for r in caplog.records) == ["rfkill block wifi (armed)", "wifi wanted off: armed"]


def test_jumper_warnings_are_logged_once(caplog):
    rig = Rig(ENFORCE, jumper=logic.JUMPER_FITTED)
    with caplog.at_level(logging.INFO, logger=daemon.NAME):
        for i in range(6):
            rig.tick(i * 0.5, True)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "jumper fitted while armed" in warnings[0].message


def test_adapter_errors_are_logged_once_per_message(caplog):
    rig = Rig(ENFORCE, jumper=logic.JUMPER_UNKNOWN)
    rig.jumper.last_error = "GPIO26 on gpiochip0: boom"
    rig.source.last_error = "OSError: router down"
    with caplog.at_level(logging.ERROR, logger=daemon.NAME):
        for i in range(5):
            rig.tick(i * 0.5)
    messages = [r.message for r in caplog.records]
    assert messages.count("jumper: GPIO26 on gpiochip0: boom") == 1
    assert messages.count("mavlink: OSError: router down") == 1
    assert sum("unreadable" in m for m in messages) == 1


def test_state_document():
    rig = Rig(ENFORCE)
    rig.tick(0.0)
    assert rig.writer.writes[-1]["armed"] is None and rig.writer.writes[-1]["heartbeat_age_s"] is None
    rig.tick(1.0, True)
    state = rig.writer.writes[-1]
    assert state["mode"] == "enforce" and state["armed"] is True and state["heartbeat_age_s"] == 0.0
    assert state["jumper"] == "not_fitted" and state["wifi"] == BLOCKED and state["wifi_wanted"] == "off"
    assert state["last_transition"] == {"wifi": "off", "reason": "armed", "at": "T+1", "applied": True, "action": "block"}
    assert state["updated"] == 1001.0
    rig.tick(2.0)
    assert rig.writer.writes[-1]["heartbeat_age_s"] == 1.0
    assert rig.writer.writes[-1]["last_transition"]["at"] == "T+1"  # unchanged until the next transition


def test_run_loop_survives_a_failing_tick_and_always_shuts_down(caplog):
    class Flaky:
        def __init__(self, stop):
            self.stop, self.ticks, self.down = stop, 0, False

        def tick(self):
            self.ticks += 1
            if self.ticks == 4:
                self.stop.set()
            raise RuntimeError("boom")

        def shutdown(self):
            self.down = True

    stop = threading.Event()
    guard = Flaky(stop)
    with caplog.at_level(logging.INFO):
        daemon.run_loop(guard, stop, 0.0, logging.getLogger("t"))
    assert guard.ticks == 4 and guard.down
    assert sum("tick failed" in r.message for r in caplog.records) == 1  # one traceback for the whole outage


# ---- read_mode ----
def test_read_mode(tmp_path, caplog):
    f = tmp_path / "mode"
    for text, want in (("enforce\n", "enforce"), (" monitor ", "monitor"), ("off", "off")):
        f.write_text(text)
        assert daemon.read_mode(str(f), logging.getLogger("t")) == want
    for text in ("", "ENFORCE", "on", "enforce monitor"):
        f.write_text(text)
        assert daemon.read_mode(str(f), logging.getLogger("t")) == "off"  # never block on a bad file
    assert daemon.read_mode(str(tmp_path / "missing"), logging.getLogger("t")) == "off"


# ---- MavlinkSource ----
def hb(mav_type=2, autopilot=3, base_mode=0):
    return SimpleNamespace(type=mav_type, autopilot=autopilot, base_mode=base_mode)


class FakeConn:
    def __init__(self, messages=(), fail=None):
        self.messages, self.fail, self.closed, self.sent = list(messages), fail, False, 0

    def recv_match(self, type=None, blocking=True):
        assert type == "HEARTBEAT" and blocking is False
        if self.fail:
            raise self.fail
        return self.messages.pop(0) if self.messages else None

    def close(self):
        self.closed = True


def test_source_reports_the_armed_flag_of_the_newest_autopilot_heartbeat():
    conn = FakeConn([hb(base_mode=0), hb(base_mode=128 | 1), hb(base_mode=1)])
    src = MavlinkSource("h", 1, connect=lambda: conn)
    assert src.poll() is False  # the newest wins
    assert src.poll() is None
    conn.messages.append(hb(base_mode=128 | 81))
    assert src.poll() is True


@pytest.mark.parametrize("message", [hb(mav_type=6, base_mode=128), hb(autopilot=8, base_mode=128)])
def test_source_ignores_gcs_and_non_autopilot_heartbeats(message):
    src = MavlinkSource("h", 1, connect=lambda: FakeConn([message]))
    assert src.poll() is None


def test_source_never_raises_and_reconnects():
    conns = [FakeConn(fail=OSError("down")), FakeConn([hb(base_mode=128)])]
    src = MavlinkSource("h", 1, connect=lambda: conns.pop(0))
    assert src.poll() is None
    assert "down" in src.last_error
    assert src.poll() is True  # a fresh connection on the next poll


def test_source_survives_a_connect_error_and_a_send_error():
    def refuse():
        raise OSError("no socket")

    src = MavlinkSource("h", 1, connect=refuse)
    src.beat()
    assert src.poll() is None
    assert "no socket" in src.last_error

    sent = []
    conn = FakeConn()
    src = MavlinkSource("h", 1, connect=lambda: conn, send_heartbeat=lambda c: sent.append(c))
    src.beat()
    assert sent == [conn]
    src = MavlinkSource("h", 1, connect=lambda: conn, send_heartbeat=lambda c: (_ for _ in ()).throw(OSError("send")))
    src.beat()
    assert conn.closed


def test_source_bounds_one_drain():
    conn = FakeConn([hb()] * (mavsource.MAX_MESSAGES_PER_POLL + 50))
    MavlinkSource("h", 1, connect=lambda: conn).poll()
    assert len(conn.messages) == 50


# ---- Jumper (libgpiod v2 fake) ----
class FakeRequest:
    def __init__(self, values, fail_reads=0):
        self.values, self.fail_reads, self.released = values, fail_reads, False

    def get_value(self, line):
        if self.fail_reads:
            self.fail_reads -= 1
            raise OSError("read error")
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]

    def release(self):
        self.released = True


def fake_gpiod(requests):
    seen = []

    class LineSettings:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    def request_lines(path, consumer, config):
        seen.append((path, consumer, config))
        if not requests:
            raise OSError("busy")
        return requests.pop(0)

    enums = SimpleNamespace(
        Direction=SimpleNamespace(INPUT="in"), Bias=SimpleNamespace(PULL_UP="up"), Value=SimpleNamespace(ACTIVE="hi", INACTIVE="lo"))
    return SimpleNamespace(LineSettings=LineSettings, request_lines=request_lines, line=enums), seen


def test_jumper_low_is_fitted_with_the_pull_up_requested():
    gpiod, seen = fake_gpiod([FakeRequest(["lo", "hi"])])
    jumper = Jumper("gpiochip0", 26, gpiod=gpiod)
    assert jumper.read() == logic.JUMPER_FITTED
    assert jumper.read() == logic.JUMPER_NOT_FITTED
    path, consumer, config = seen[0]
    assert (path, consumer) == ("/dev/gpiochip0", "swarm-wifi-guard")
    assert list(config) == [26]
    assert config[26].kwargs == {"direction": "in", "bias": "up"}
    assert len(seen) == 1  # requested once, kept


def test_jumper_errors_read_as_unknown_and_recover():
    first = FakeRequest(["hi"], fail_reads=1)
    gpiod, seen = fake_gpiod([first, FakeRequest(["lo"])])
    jumper = Jumper("gpiochip0", 26, gpiod=gpiod)
    assert jumper.read() == logic.JUMPER_UNKNOWN
    assert "read error" in jumper.last_error and first.released
    assert jumper.read() == logic.JUMPER_FITTED  # re-requested
    assert jumper.last_error == ""
    assert len(seen) == 2


def test_jumper_unknown_when_the_line_cannot_be_requested():
    gpiod, _ = fake_gpiod([])
    jumper = Jumper("gpiochip0", 26, gpiod=gpiod)
    assert jumper.read() == logic.JUMPER_UNKNOWN
    assert "busy" in jumper.last_error


def test_jumper_unknown_without_the_gpiod_module():
    jumper = Jumper("gpiochip0", 26)  # the laptop has no gpiod
    assert jumper.read() == logic.JUMPER_UNKNOWN


# ---- Rfkill ----
def make_sysfs(root, devices):
    for name, (kind, soft) in devices.items():
        d = root / name
        d.mkdir()
        (d / "type").write_text(kind + "\n")
        (d / "soft").write_text(f"{soft}\n")
    return root


@pytest.mark.parametrize("devices,want", [
    ({"rfkill0": ("wlan", 0)}, UNBLOCKED),
    ({"rfkill0": ("wlan", 1)}, BLOCKED),
    ({"rfkill0": ("bluetooth", 1), "rfkill1": ("wlan", 0)}, UNBLOCKED),  # a blocked bluetooth radio is not our business
    ({"rfkill0": ("bluetooth", 0)}, RFKILL_UNKNOWN),
    ({}, RFKILL_UNKNOWN),
])
def test_rfkill_state_reads_the_wlan_device_only(tmp_path, devices, want):
    assert Rfkill(sysfs=str(make_sysfs(tmp_path, devices))).state() == want


def test_rfkill_commands(tmp_path):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    rfkill = Rfkill("/usr/sbin/rfkill", "wifi", sysfs=str(tmp_path), run=run)
    rfkill.block()
    rfkill.unblock()
    assert calls == [["/usr/sbin/rfkill", "block", "wifi"], ["/usr/sbin/rfkill", "unblock", "wifi"]]


@pytest.mark.parametrize("failure", [
    lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no permission"),
    lambda argv, **kw: (_ for _ in ()).throw(FileNotFoundError("rfkill")),
    lambda argv, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, 5)),
])
def test_rfkill_failures_raise_rfkillerror(tmp_path, failure):
    with pytest.raises(RfkillError):
        Rfkill(run=failure, sysfs=str(tmp_path)).block()


# ---- StateWriter ----
def test_state_writer_writes_atomically_and_rate_limits(tmp_path):
    path = tmp_path / "state.json"
    writer = StateWriter(str(path))
    data = {"mode": "enforce", "armed": False, "heartbeat_age_s": 0.1, "updated": 1.0}
    assert writer.write(data, 0.0)
    assert json.loads(path.read_text()) == data
    assert oct(path.stat().st_mode & 0o777) == "0o644"
    assert not (tmp_path / "state.json.tmp").exists()
    # only the volatile fields changed, less than a second later: no write
    assert not writer.write({**data, "heartbeat_age_s": 0.6, "updated": 1.5}, 0.5)
    # a second later: write
    assert writer.write({**data, "heartbeat_age_s": 1.1, "updated": 2.0}, 1.0)
    # content change: write at once
    assert writer.write({**data, "armed": True, "updated": 2.1}, 1.1)
    assert json.loads(path.read_text())["armed"] is True


def test_state_writer_reports_an_unwritable_path_once(tmp_path):
    errors = []
    writer = StateWriter(str(tmp_path / "missing_dir" / "state.json"), on_error=errors.append)
    assert not writer.write({"a": 1}, 0.0)
    assert not writer.write({"a": 2}, 5.0)
    assert len(errors) == 1


# ---- settings ----
def test_settings_defaults_and_env_file(tmp_path):
    env_file = tmp_path / "wifi_guard.env"
    env_file.write_text("WIFI_GUARD_MAVLINK_PORT=14999\nWIFI_GUARD_POLL_S=0.25\nWIFI_GUARD_DISARM_DELAY_S=7\n")
    s = settings.resolve({"WIFI_GUARD_ENV_FILE": str(env_file), "WIFI_GUARD_JUMPER_GPIO": "5"})
    assert (s.mavlink_port, s.poll_s, s.disarm_delay_s, s.jumper_gpio) == (14999, 0.25, 7.0, 5)  # environment > env file
    assert s.logic_config == Config(disarm_delay_s=7.0, heartbeat_timeout_s=3.0)
    d = settings.resolve({"WIFI_GUARD_ENV_FILE": str(tmp_path / "none")})
    assert (d.mavlink_port, d.gpio_chip, d.jumper_gpio, d.rfkill_type, d.unit) == (14552, "gpiochip0", 26, "wifi", "swarm-wifi-guard.service")


@pytest.mark.parametrize("name,value", [
    ("WIFI_GUARD_MAVLINK_PORT", "abc"), ("WIFI_GUARD_MAVLINK_PORT", "0"), ("WIFI_GUARD_POLL_S", "0"), ("WIFI_GUARD_POLL_S", "x"),
    ("WIFI_GUARD_DISARM_DELAY_S", "-1"), ("WIFI_GUARD_HEARTBEAT_TIMEOUT_S", "-1"), ("WIFI_GUARD_JUMPER_GPIO", "-2"),
])
def test_settings_reject_bad_values(tmp_path, name, value):
    with pytest.raises(settings.SettingsError):
        settings.resolve({"WIFI_GUARD_ENV_FILE": str(tmp_path / "none"), name: value})
