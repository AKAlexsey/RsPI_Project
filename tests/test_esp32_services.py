"""swarm.esp32.services: services.yaml, systemctl calls, stop/restart bookkeeping."""

import subprocess
import textwrap

import pytest

from swarm.esp32 import services


def write(tmp_path, text):
    path = tmp_path / "services.yaml"
    path.write_text(textwrap.dedent(text))
    return path


def test_load_services_yaml(tmp_path):
    path = write(tmp_path, """
        services:
          - {name: swarm-comm, devices: [esp32_uart], enabled: true}
          - {name: swarm-tof, devices: [i2c1], enabled: true}
          - {name: swarm-fc, enabled: false}
          - {name: swarm-old, devices: [esp32_uart], enabled: false}
    """)
    loaded = services.load(path)
    assert [s.name for s in loaded] == ["swarm-comm", "swarm-tof", "swarm-fc", "swarm-old"]
    assert [s.name for s in services.using(loaded)] == ["swarm-comm", "swarm-old"]  # `enabled` does not matter
    assert services.using(loaded, "i2c1")[0].name == "swarm-tof"


def test_missing_file_means_nothing_to_stop(tmp_path):
    assert services.load(tmp_path / "nope.yaml") == []


@pytest.mark.parametrize("text", ["services: swarm-comm", "- a\n- b", "services: [{devices: [x]}]", "services: [1]",
                                  "services: [{name: a, devices: x}]", ": : :", "services: [\n"])
def test_malformed_file_is_an_error(tmp_path, text):
    with pytest.raises(services.ServicesError):
        services.load(write(tmp_path, text))


def test_empty_file_is_empty(tmp_path):
    assert services.load(write(tmp_path, "")) == []


class Runner:
    def __init__(self, states=None, fail=()):
        self.calls = []
        self.states = states or {}
        self.fail = set(fail)

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        verb, unit = argv[-2], argv[-1]
        if verb == "is-active":
            return subprocess.CompletedProcess(argv, 0 if self.states.get(unit) == "active" else 3, stdout=self.states.get(unit, "inactive") + "\n", stderr="")
        if (verb, unit) in self.fail:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="Failed to stop: boom")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


@pytest.mark.parametrize("state,running", [("active", True), ("activating", True), ("reloading", True), ("inactive", False),
                                           ("failed", False), ("deactivating", False), ("unknown", False)])
def test_running_states(state, running):
    assert services.Systemctl(Runner({"u": state}), euid=0).is_running("u") is running


def test_sudo_is_used_for_start_and_stop_unless_root():
    runner = Runner()
    services.Systemctl(runner, euid=1000).stop("swarm-comm")
    services.Systemctl(runner, euid=0).start("swarm-comm")
    # plain `sudo` (as swarm-stop does): the sudo user normally has a password, so `sudo -n` would fail for an interactive run
    assert runner.calls == [["sudo", "systemctl", "stop", "swarm-comm"], ["systemctl", "start", "swarm-comm"]]


def test_is_active_needs_no_sudo():
    runner = Runner()
    services.Systemctl(runner, euid=1000).is_running("swarm-comm")
    assert runner.calls == [["systemctl", "is-active", "swarm-comm"]]


def test_failed_systemctl_call_is_an_error_with_the_message():
    with pytest.raises(services.ServicesError, match="boom"):
        services.Systemctl(Runner(fail={("stop", "u")}), euid=0).stop("u")


def test_stop_running_only_stops_what_is_running_and_records_before_stopping():
    runner = Runner({"a": "active", "b": "inactive", "c": "active"}, fail={("stop", "c")})
    ctl, plan = services.Systemctl(runner, euid=0), services.Plan()
    candidates = [services.Service("a"), services.Service("b"), services.Service("c")]
    with pytest.raises(services.ServicesError):
        services.stop_running(ctl, candidates, plan, lambda _m: None)
    assert plan.stopped == ["a", "c"]  # c is listed although its stop failed: it may be half stopped, so it is started again


def test_restart_continues_after_a_failure_and_reports_it():
    runner = Runner(fail={("start", "a")})
    ctl, plan = services.Systemctl(runner, euid=0), services.Plan(stopped=["a", "b"])
    services.restart_stopped(ctl, plan, lambda _m: None)
    assert [c[-1] for c in runner.calls if c[-2] == "start"] == ["a", "b"]
    assert list(plan.restart_failed) == ["a"]
