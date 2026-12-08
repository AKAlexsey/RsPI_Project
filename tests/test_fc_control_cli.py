"""D5: `swarm-control` (swarm.fc.control_cli) against a fake bus client and a fake systemctl; nothing real is touched."""

import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from swarm import bus
from swarm.fc import control_cli as cli

SOURCE = Path(cli.__file__)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class FakeBus:
    """A stand-in for CommandClient: `status` is the fc.status dict (None = no fc.status), `down` = no reply at all.
    `follow` makes the service pick the file up after that many seconds of fake time."""

    def __init__(self, clock, status=None, down=False, follow=None, path=None):
        self.clock, self.status, self.down, self.follow, self.path = clock, status, down, follow, path
        self.calls = []
        self.written_at = None

    def __call__(self, namespace, client, *, timeout_s=1.0):
        assert (namespace, client) == ("fc", "swarm-control")
        self.timeout_s = timeout_s
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def call(self, cmd, args=None, *, lease=None, timeout_s=None):
        self.calls.append((cmd, args, lease))
        if self.down:
            self.clock.t += timeout_s or self.timeout_s
            raise bus.CommandTimeout("timeout", "no reply")
        status = dict(self.status) if self.status is not None else None
        if status is not None and self.follow is not None and self.path:
            if self.written_at is None:
                self.written_at = self.clock.t
            if self.clock.t - self.written_at >= self.follow:
                status["control_mode"] = Path(self.path).read_text().strip()
        return {"topics": {} if status is None else {"fc.status": status}}


def fc_status(mode="pilot", lease=None):
    return {"connected": True, "armed": False, "mode": "STABILIZE", "control_mode": mode, "lease": lease, "limits": {}}


def systemctl(state="active"):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0 if state == "active" else 3, stdout=state + "\n", stderr="")
    run.calls = calls
    return run


class Env:
    def __init__(self, tmp_path, file_text="pilot\n", **bus_kwargs):
        self.path = str(tmp_path / "fc_control.mode")
        if file_text is not None:
            Path(self.path).write_text(file_text)
        self.clock = FakeClock()
        self.bus = FakeBus(self.clock, path=self.path, **bus_kwargs)
        self.lines, self.environ = [], {"FC_CONTROL_MODE_FILE": self.path, "SWARM_CONTROL_WRAPPER": "/usr/local/bin/swarm-control"}

    def main(self, *argv, euid=0, state="active", **kwargs):
        run = systemctl(state)
        self.run = run
        code = cli.main(list(argv), environ={**self.environ, **kwargs.pop("environ", {})}, euid=euid, run=run, client_factory=self.bus,
                        clock=self.clock, sleep=self.clock.sleep, out=self.lines.append, execvp=kwargs.pop("execvp", None) or self._no_exec)
        return code

    def _no_exec(self, *_):
        raise AssertionError("must not re-exec")

    @property
    def text(self):
        return "\n".join(self.lines)

    def file(self):
        return Path(self.path).read_text()


# ---- arguments and sudo ---------------------------------------------------------------------------------------------------------------


def test_the_parser_knows_pilot_follower_and_status_only(capsys):
    parser = cli.build_parser()
    assert parser.parse_args(["pilot"]).command == "pilot" and parser.parse_args(["status", "--json"]).json is True
    for argv in ([], ["auto"], ["status", "--bogus"], ["pilot", "follower"], ["--json"]):
        with pytest.raises(SystemExit) as raised:
            parser.parse_args(argv)
        assert raised.value.code == 1                                             # 2 is kept for "not confirmed"
    assert "swarm-control" in capsys.readouterr().err


def test_not_root_reruns_itself_under_sudo_with_the_same_arguments(tmp_path):
    env = Env(tmp_path)
    seen = []
    code = env.main("follower", euid=1000, execvp=lambda prog, argv: seen.append((prog, argv)))
    assert seen == [("sudo", ["sudo", "/usr/local/bin/swarm-control", "follower"])] and code == 0
    assert env.file() == "pilot\n" and env.bus.calls == []                          # nothing happened before the re-exec


def test_status_never_uses_sudo(tmp_path):
    env = Env(tmp_path, status=fc_status())
    assert env.main("status", euid=1000) == 0 and env.lines


def test_no_wrapper_path_is_an_error(tmp_path, capsys):
    env = Env(tmp_path)
    env.environ.pop("SWARM_CONTROL_WRAPPER")
    assert env.main("pilot", euid=1000) == 1 and "run it with sudo" in capsys.readouterr().err


def test_a_failing_sudo_exec_is_an_error(tmp_path, capsys):
    def boom(*_):
        raise FileNotFoundError("sudo")
    assert Env(tmp_path).main("pilot", euid=1000, execvp=boom) == 1 and "cannot run sudo" in capsys.readouterr().err


# ---- switching ------------------------------------------------------------------------------------------------------------------------


def test_follower_is_written_atomically_and_confirmed(tmp_path):
    env = Env(tmp_path, status=fc_status("pilot"), follow=1.0)
    assert env.main("follower") == 0
    assert env.file() == "follower\n" and oct(os.stat(env.path).st_mode & 0o777) == "0o644"
    assert not Path(env.path + ".tmp").exists()                                     # tmp + rename: no leftover
    assert env.text == "swarm-control: mode follower (fc.status.control_mode confirms it)"
    assert {c for c, *_ in env.bus.calls} == {"snapshot"}
    assert env.run.calls == [["systemctl", "is-active", "swarm-fc.service"]]


def test_pilot_back_is_confirmed_too(tmp_path):
    env = Env(tmp_path, file_text="follower\n", status=fc_status("follower"), follow=0.5)
    assert env.main("pilot") == 0 and env.file() == "pilot\n" and "mode pilot" in env.text


def test_the_write_replaces_the_inode_so_a_reader_never_sees_a_half_file(tmp_path, monkeypatch):
    env = Env(tmp_path, status=fc_status(), follow=0.0)
    before = os.stat(env.path).st_ino
    replaced = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: replaced.append((a, b)) or real(a, b))
    env.main("follower")
    assert replaced == [(Path(env.path + ".tmp"), Path(env.path))] and os.stat(env.path).st_ino != before


def test_the_same_value_again_prints_already_and_does_not_rewrite(tmp_path, monkeypatch):
    env = Env(tmp_path, file_text="follower\n", status=fc_status("follower"))
    monkeypatch.setattr(cli, "write_mode_file", lambda *a: pytest.fail("must not write"))
    assert env.main("follower") == 0
    assert env.lines[0] == "swarm-control: already follower" and "confirms" in env.lines[1]


def test_an_invalid_file_is_overwritten_even_with_the_requested_mode_equal_to_the_fallback(tmp_path):
    env = Env(tmp_path, file_text="garbage\n", status=fc_status("pilot"))
    assert env.main("pilot") == 0 and env.file() == "pilot\n" and "already" not in env.text


def test_it_waits_up_to_3_seconds_then_exits_2_when_swarm_fc_does_not_confirm(tmp_path):
    env = Env(tmp_path, status=fc_status("pilot"))                                  # the service never follows
    assert env.main("follower") == 2
    assert env.file() == "follower\n" and "did not show it within 3 s" in env.text
    assert 2.5 <= env.clock.t <= 3.4                                                # about the 3 s, on the fake clock
    assert {c for c, *_ in env.bus.calls} == {"snapshot"}


def test_a_service_that_is_active_but_silent_on_the_bus_is_exit_2(tmp_path):
    env = Env(tmp_path, down=True)
    assert env.main("follower") == 2 and env.file() == "follower\n"
    assert 2.5 <= env.clock.t <= 3.6


def test_no_fc_status_yet_is_exit_2(tmp_path):
    assert Env(tmp_path, status=None).main("follower") == 2


def test_the_confirm_timeout_comes_from_the_wrapper_environment(tmp_path):
    env = Env(tmp_path, status=fc_status("pilot"))
    assert env.main("follower", environ={"SWARM_CONTROL_CONFIRM_S": "1"}) == 2 and env.clock.t <= 1.4 and "within 1 s" in env.text
    assert Env(tmp_path).main("follower", environ={"SWARM_CONTROL_CONFIRM_S": "soon"}) == 1


def test_service_down_says_so_and_does_not_wait_or_touch_the_bus(tmp_path):
    env = Env(tmp_path, status=fc_status())
    assert env.main("follower", state="inactive") == 0
    assert env.file() == "follower\n" and "swarm-fc.service is inactive, so it applies when swarm-fc starts" in env.text
    assert env.bus.calls == [] and env.clock.t == 0


def test_the_unit_name_comes_from_the_environment(tmp_path):
    env = Env(tmp_path, status=fc_status("follower"))
    env.main("follower", environ={"SWARM_CONTROL_UNIT": "other.service"})
    assert env.run.calls == [["systemctl", "is-active", "other.service"]]


def test_a_missing_directory_is_an_error_and_exits_1(tmp_path, capsys):
    env = Env(tmp_path, file_text=None)
    env.environ["FC_CONTROL_MODE_FILE"] = str(tmp_path / "no" / "such" / "dir" / "mode")
    assert env.main("follower") == 1 and "swarm-control:" in capsys.readouterr().err


def test_systemctl_missing_counts_as_not_running(tmp_path):
    env = Env(tmp_path)

    def run(*_a, **_k):
        raise FileNotFoundError("systemctl")
    code = cli.main(["follower"], environ=env.environ, euid=0, run=run, client_factory=env.bus, clock=env.clock, sleep=env.clock.sleep,
                    out=env.lines.append)
    assert code == 0 and "is unknown" in env.text


def test_the_default_mode_file_is_etc_swarm(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "write_mode_file", lambda path, mode: seen.append(path))
    cli.main(["follower"], environ={}, euid=0, run=systemctl("inactive"), client_factory=None, out=lambda _: None)
    assert seen == ["/etc/swarm/fc_control.mode"]


# ---- status ---------------------------------------------------------------------------------------------------------------------------


def test_status_text(tmp_path):
    env = Env(tmp_path, file_text="follower\n", status=fc_status("follower", lease={"client": "tester", "expires_in_s": 0.8}))
    assert env.main("status") == 0
    assert env.lines == ["\n".join(["mode file:   follower", "fc.status:   follower", "service:     active",
                                    "lease:       tester (expires in 0.8 s)"])]


def test_status_without_a_lease_and_with_a_mismatch_hint(tmp_path):
    env = Env(tmp_path, file_text="follower\n", status=fc_status("pilot"))
    env.main("status")
    assert "lease:       none" in env.text and "has not picked up the file yet" in env.text


def test_status_json(tmp_path):
    env = Env(tmp_path, status=fc_status("pilot", lease={"client": "c", "expires_in_s": 0.5}))
    assert env.main("status", "--json") == 0
    assert json.loads(env.lines[0]) == {
        "file": env.path, "file_mode": "pilot", "file_problem": None, "answering": True, "control_mode": "pilot",
        "service": "active", "lease": {"client": "c", "expires_in_s": 0.5}}


def test_status_when_swarm_fc_is_not_answering_exits_0(tmp_path):
    env = Env(tmp_path, down=True)
    assert env.main("status", state="failed") == 0
    assert "fc.status:   swarm-fc not answering" in env.text and "service:     failed" in env.text


def test_status_json_when_down_and_with_a_bad_file(tmp_path):
    env = Env(tmp_path, file_text="nope\n", down=True)
    env.main("status", "--json", state="inactive")
    info = json.loads(env.lines[0])
    assert info["answering"] is False and info["control_mode"] is None and info["file_mode"] is None and "nope" in info["file_problem"]
    assert info["service"] == "inactive" and info["lease"] is None


def test_status_text_with_a_bad_file_says_swarm_fc_uses_pilot(tmp_path):
    env = Env(tmp_path, file_text=None, status=fc_status("pilot"))
    env.main("status")
    assert "is missing); swarm-fc uses pilot" in env.text


def test_status_with_a_reply_without_fc_status_is_not_answering(tmp_path):
    env = Env(tmp_path, status=None)
    env.main("status")
    assert "swarm-fc not answering" in env.text


def test_a_bus_oserror_is_treated_as_not_answering(tmp_path):
    env = Env(tmp_path)

    def broken(*_a, **_k):
        raise OSError("no socket dir")
    assert cli.read_status(broken, 1.0) is None


# ---- it only ever reads --------------------------------------------------------------------------------------------------------------


def test_the_only_bus_command_in_the_source_is_snapshot():
    tree = ast.parse(SOURCE.read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "call"]
    assert len(calls) == 1 and calls[0].args[0].value == "snapshot"
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for word in ("acquire", "renew", "release", "set_velocity", "set_altitude", "hold", "gripper"):
        assert not [n for n in names if word in n.lower()], word


def test_the_wrapper_exports_work_with_the_cli_names():
    template = (Path(__file__).resolve().parents[1] / "roles/fc_control/templates/swarm-control.j2").read_text()
    for name in (cli.MODE_FILE_ENV, cli.UNIT_ENV, cli.CONFIRM_ENV, cli.WRAPPER_ENV):
        assert name in template
