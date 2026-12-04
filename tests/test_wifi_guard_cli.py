"""wifi-guard command: argument handling, mode-file write, systemctl sequence, the sudo re-exec decision and `status`."""

import json
import subprocess

import pytest

from swarm.wifi_guard import cli
from swarm.wifi_guard.rfkill import RfkillError

WRAPPER = "/usr/local/bin/wifi-guard"


class FakeRfkill:
    def __init__(self, log, state="unblocked", fail=False):
        self.log, self.radio, self.fail = log, state, fail

    def unblock(self):
        self.log.append(("rfkill", "unblock"))
        if self.fail:
            raise RfkillError("rfkill unblock wifi failed")

    def state(self):
        return self.radio


class Env:
    """A temp /etc/swarm and /run, a fake systemctl and a fake rfkill, all recording into one ordered log."""

    def __init__(self, tmp_path, monkeypatch, unit_installed=True, failing=(), rfkill_fails=False):
        self.dir = tmp_path
        self.log = []
        self.unit_installed, self.failing = unit_installed, set(failing)
        self.environ = {
            "WIFI_GUARD_ENV_FILE": str(tmp_path / "none.env"),
            "WIFI_GUARD_MODE_FILE": str(tmp_path / "wifi_guard.mode"),
            "WIFI_GUARD_STATE_FILE": str(tmp_path / "state.json"),
            "WIFI_GUARD_WRAPPER": WRAPPER,
        }
        self.rfkill = FakeRfkill(self.log, fail=rfkill_fails)
        monkeypatch.setattr(cli, "Rfkill", lambda *a, **k: self.rfkill)
        self.execs, self.out, self.state_calls = [], [], []

    def run(self, argv, **kwargs):
        self.log.append(tuple(argv))
        verb = argv[1]
        if verb == "cat":
            rc = 0 if self.unit_installed else 1
        elif verb == "is-active":
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        else:
            rc = 1 if verb in self.failing else 0
        return subprocess.CompletedProcess(argv, rc, "", "Unit not found" if rc else "")

    def main(self, *argv, euid=0, now=1000.0):
        return cli.main(list(argv), environ=self.environ, euid=euid, execvp=lambda f, a: self.execs.append((f, a)),
                        run=self.run, now=lambda: now, out=self.out.append)

    @property
    def mode_file(self):
        path = self.dir / "wifi_guard.mode"
        return path.read_text() if path.exists() else None


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


# ---- arguments ----
@pytest.mark.parametrize("argv", [[], ["panic"], ["enforce", "extra"], ["status", "--bogus"]])
def test_bad_arguments_exit_2(env, argv):
    with pytest.raises(SystemExit) as exc:
        env.main(*argv)
    assert exc.value.code == 2
    assert env.mode_file is None and env.log == []


# ---- off|monitor|enforce ----
@pytest.mark.parametrize("mode", ["monitor", "enforce"])
def test_monitor_and_enforce_write_the_mode_enable_and_restart(env, mode):
    assert env.main(mode) == 0
    assert env.mode_file == f"{mode}\n"
    assert env.log == [("systemctl", "cat", "swarm-wifi-guard.service"),
                       ("systemctl", "enable", "swarm-wifi-guard.service"),
                       ("systemctl", "restart", "swarm-wifi-guard.service")]
    assert oct((env.dir / "wifi_guard.mode").stat().st_mode & 0o777) == "0o644"
    assert not list(env.dir.glob("*.tmp"))
    assert mode in env.out[-1]


def test_off_unblocks_first_then_stops_and_disables_the_service(env):
    assert env.main("off") == 0
    assert env.mode_file == "off\n"
    assert env.log == [("systemctl", "cat", "swarm-wifi-guard.service"), ("rfkill", "unblock"),
                       ("systemctl", "disable", "--now", "swarm-wifi-guard.service"), ("rfkill", "unblock")]


def test_off_works_when_the_unit_is_not_installed(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, unit_installed=False)
    assert env.main("off") == 0
    assert env.mode_file == "off\n"
    assert ("rfkill", "unblock") in env.log and not any(c[:2] == ("systemctl", "disable") for c in env.log if c[0] == "systemctl")
    assert any("not installed" in line for line in env.out)


@pytest.mark.parametrize("mode", ["monitor", "enforce"])
def test_monitor_and_enforce_need_the_unit_and_write_nothing_without_it(tmp_path, monkeypatch, capsys, mode):
    env = Env(tmp_path, monkeypatch, unit_installed=False)
    assert env.main(mode) == 1
    assert env.mode_file is None
    assert "not installed" in capsys.readouterr().err


def test_a_failing_restart_is_an_error(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, failing=["restart"])
    assert env.main("enforce") == 1
    assert "restart" in capsys.readouterr().err


def test_off_with_failing_systemctl_still_unblocks_and_reports(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, failing=["disable"])
    assert env.main("off") == 1
    assert env.log.count(("rfkill", "unblock")) == 2
    assert "disable" in capsys.readouterr().err


def test_off_with_failing_rfkill_reports_but_writes_the_mode_and_stops_the_service(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, rfkill_fails=True)
    assert env.main("off") == 1
    assert env.mode_file == "off\n"
    assert ("systemctl", "disable", "--now", "swarm-wifi-guard.service") in env.log
    assert "rfkill unblock wifi failed" in capsys.readouterr().err


def test_unwritable_mode_file_is_an_error_not_a_traceback(env, capsys):
    env.environ["WIFI_GUARD_MODE_FILE"] = str(env.dir / "no_such_dir" / "mode")
    assert env.main("enforce") == 1
    assert "wifi-guard:" in capsys.readouterr().err
    assert not any(c[:2] == ("systemctl", "restart") for c in env.log)


# ---- sudo ----
@pytest.mark.parametrize("mode", ["off", "monitor", "enforce"])
def test_not_root_re_executes_the_wrapper_with_sudo(env, mode):
    assert env.main(mode, euid=1000) == 0
    assert env.execs == [("sudo", ["sudo", WRAPPER, mode])]
    assert env.mode_file is None and env.log == []  # nothing happens before the re-exec


def test_root_does_not_use_sudo(env):
    env.main("enforce", euid=0)
    assert env.execs == []


def test_status_never_uses_sudo(env):
    assert env.main("status", euid=1000) == 0
    assert env.execs == []


def test_not_root_without_a_wrapper_path_is_an_error(env, capsys):
    del env.environ["WIFI_GUARD_WRAPPER"]
    assert env.main("enforce", euid=1000) == 1
    assert "sudo" in capsys.readouterr().err and env.execs == []


def test_a_missing_sudo_is_an_error(env, capsys):
    def no_sudo(file, argv):
        raise FileNotFoundError("sudo")

    assert cli.main(["enforce"], environ=env.environ, euid=1000, execvp=no_sudo, run=env.run, out=env.out.append) == 1
    assert "cannot run sudo" in capsys.readouterr().err


def test_sudo_argv_keeps_every_argument():
    assert cli.sudo_argv(["status", "--json"], {cli.WRAPPER_ENV: WRAPPER}) == ["sudo", WRAPPER, "status", "--json"]


# ---- status ----
def write_state(env, **overrides):
    state = {"mode": "enforce", "armed": False, "heartbeat_age_s": 0.4, "jumper": "not_fitted", "wifi": "unblocked",
             "wifi_wanted": "on", "reason": "disarmed", "updated": 1000.0,
             "last_transition": {"wifi": "on", "reason": "disarmed long enough", "at": "2026-12-04T10:00:00+01:00", "applied": True,
                                 "action": "unblock"}, **overrides}
    (env.dir / "state.json").write_text(json.dumps(state))


def test_status_without_a_state_file_says_not_running(env):
    (env.dir / "wifi_guard.mode").write_text("monitor\n")
    assert env.main("status") == 0
    text = env.out[-1]
    assert "mode:        monitor" in text and "service not running" in text and "wifi rfkill: unblocked" in text


def test_status_with_a_fresh_state_file(env):
    (env.dir / "wifi_guard.mode").write_text("enforce\n")
    write_state(env)
    assert env.main("status", now=1002.0) == 0
    text = env.out[-1]
    assert "service:     active" in text
    assert "arm state:   disarmed (heartbeat 2.4 s ago)" in text  # 0.4 s when written + 2 s since
    assert "jumper:      not fitted" in text
    assert "last change: Wi-Fi on at 2026-12-04T10:00:00+01:00 (disarmed long enough)" in text


def test_status_shows_armed_and_the_jumper(env):
    write_state(env, armed=True, jumper="fitted", wifi_wanted="on")
    env.main("status")
    assert "ARMED" in env.out[-1] and "fitted (Wi-Fi forced on)" in env.out[-1]


def test_status_without_a_heartbeat_yet(env):
    write_state(env, armed=None, heartbeat_age_s=None, last_transition=None)
    env.main("status")
    assert "no FC heartbeat yet" in env.out[-1] and "none since start" in env.out[-1]


def test_status_treats_a_stale_state_file_as_not_running(env):
    write_state(env, updated=900.0)
    env.main("status", now=1000.0)
    assert "service not running" in env.out[-1] and "arm state" not in env.out[-1]


@pytest.mark.parametrize("content", ["", "not json", "[1, 2]", '{"updated": "yesterday"}'])
def test_status_survives_a_broken_state_file(env, content):
    (env.dir / "state.json").write_text(content)
    assert env.main("status") == 0
    assert "service not running" in env.out[-1]


def test_status_json(env):
    (env.dir / "wifi_guard.mode").write_text("enforce\n")
    write_state(env)
    assert env.main("status", "--json", now=1001.0) == 0
    info = json.loads(env.out[-1])
    assert info["mode"] == "enforce" and info["running"] is True and info["armed"] is False
    assert info["heartbeat_age_s"] == 1.4 and info["state_age_s"] == 1.0 and info["rfkill"] == "unblocked"


def test_status_json_when_the_service_is_not_running(env):
    assert env.main("status", "--json") == 0
    info = json.loads(env.out[-1])
    assert info["running"] is False and info["armed"] is None and info["heartbeat_age_s"] is None and info["mode"] is None
