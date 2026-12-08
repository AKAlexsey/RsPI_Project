"""app/scripts/fc_cmd_check.py (the D4 drone acceptance) against the real FcService + CommandServer over the fake FC."""

import importlib.util
import json
import pathlib
import time

import pytest
from fake_fc_stream import GUIDED_MODE, STABILIZE_MODE
from fake_services import run_dir  # noqa: F401
from test_fc_integration import Live, wait_for

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts" / "fc_cmd_check.py"


def load():
    spec = importlib.util.spec_from_file_location("fc_cmd_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Disconnected(Live):
    """The service runs but the FC never sends a heartbeat."""

    def __init__(self):
        super().__init__(mode=STABILIZE_MODE, armed=False)
        self.sim.alive = False

    def __enter__(self):
        self.thread.start()
        time.sleep(0.3)
        return self


def wait_published(live, **want):
    """Wait until the published fc.status shows `want` (the script reads the snapshot, not the service)."""
    def seen():
        status = live.publisher.snapshot().get("fc.status") or {}
        return all(status.get(k) == v for k, v in want.items())
    wait_for(seen, 4.0)


def no_traffic(live):
    assert live.sim.setpoints == []
    assert [c for c in live.sim.commands if c[0] == 211] == []
    assert live.service.sent["SET_POSITION_TARGET_LOCAL_NED"] == 0 and live.service.sent["COMMAND_LONG/211"] == 0


def test_stabilize_disarmed_all_pass(run_dir, capsys):
    with Live(mode=STABILIZE_MODE, armed=False) as live:
        wait_published(live, connected=True, mode="STABILIZE")
        assert load().main([]) == 0
        no_traffic(live)
        assert live.service.lease.status() is None
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert lines[-1].endswith(" PASS / 0 FAIL"), out
    assert all(line.endswith("| PASS") for line in lines[:-1]), out
    assert len(lines) - 1 >= 14


def test_json_lines(run_dir, capsys):
    with Live(mode=STABILIZE_MODE, armed=False) as live:
        wait_published(live, connected=True, mode="STABILIZE")
        assert load().main(["--json"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert rows[-1] == {"summary": {"pass": len(rows) - 1, "fail": 0}}
    assert all(r["result"] == "PASS" and {"step", "name", "expected", "got"} <= set(r) for r in rows[:-1])


def test_guided_armed_from_the_start_aborts_before_any_command(run_dir, capsys, monkeypatch):
    mod = load()
    calls = []
    real_call = mod.bus.CommandClient.call
    monkeypatch.setattr(mod.bus.CommandClient, "call",
                        lambda self, cmd, *a, **kw: (calls.append(cmd), real_call(self, cmd, *a, **kw))[1])
    with Live(mode=GUIDED_MODE, armed=True) as live:
        wait_published(live, connected=True, mode="GUIDED", armed=True)
        assert mod.main([]) == 3
        no_traffic(live)
        assert live.service.lease.status() is None
        assert (live.publisher.snapshot()["fc.status"])["lease"] is None
    assert set(calls) == {"snapshot"}
    assert "GUARD FAILED" in capsys.readouterr().err


def test_guided_disarmed_also_aborts(run_dir):
    with Live(mode=GUIDED_MODE, armed=False) as live:
        wait_published(live, mode="GUIDED")
        assert load().main([]) == 3
        no_traffic(live)


def test_armed_in_stabilize_also_aborts(run_dir):
    with Live(mode=STABILIZE_MODE, armed=True) as live:
        wait_published(live, armed=True)
        assert load().main([]) == 3


def test_fc_disconnected_aborts(run_dir, capsys):
    with Disconnected() as live:
        wait_published(live, connected=False)
        assert load().main([]) == 3
        no_traffic(live)
    assert "not connected" in capsys.readouterr().err


def test_no_service_exits_2(run_dir, capsys):
    assert load().main([]) == 2
    assert "swarm-fc" in capsys.readouterr().err


def test_fc_turns_guided_and_armed_mid_run(run_dir, capsys, monkeypatch):
    mod = load()
    real = mod.snapshot_topics
    state = {"n": 0}

    def hooked(client):
        state["n"] += 1
        if state["n"] == 6 and live.sim.custom_mode != GUIDED_MODE:      # after acquire, before the first movement command
            live.sim.custom_mode, live.sim.armed = GUIDED_MODE, True
            live.sim.next_beat = time.monotonic()
            wait_for(lambda: live.service.mode == "GUIDED" and live.service.armed)
            wait_published(live, guided=True, armed=True)
        return real(client)

    monkeypatch.setattr(mod, "snapshot_topics", hooked)
    with Live(mode=STABILIZE_MODE, armed=False) as live:
        wait_published(live, connected=True, mode="STABILIZE")
        assert mod.main([]) == 3
        assert live.sim.custom_mode == GUIDED_MODE
        no_traffic(live)
        assert live.service.lease.status() is None            # released on the abort
    captured = capsys.readouterr()
    assert "GUARD FAILED" in captured.err
    assert "FAIL" not in captured.out


def test_restart_check_guard_and_args(run_dir):
    mod = load()
    ns = mod.parse_args(["--restart-check", "--json", "--wait-s", "3"])
    assert ns.restart_check and ns.json and ns.wait_s == 3
    assert mod.parse_args([]).wait_s == 60.0
    with Live(mode=GUIDED_MODE, armed=True) as live:
        wait_published(live, mode="GUIDED", armed=True)
        assert mod.main(["--restart-check"]) == 3
        assert live.service.lease.status() is None


def test_restart_check_without_a_kill_fails_and_releases(run_dir, capsys):
    with Live(mode=STABILIZE_MODE, armed=False) as live:
        wait_published(live, connected=True, mode="STABILIZE")
        assert load().main(["--restart-check", "--wait-s", "1.2"]) == 1
        assert live.service.lease.status() is None
        no_traffic(live)
    out = capsys.readouterr().out
    assert "READY: kill swarm-fc now" in out and "no restart seen" in out


def test_guard_problem_cases():
    mod = load()
    ok = {"connected": True, "guided": False, "mode": "STABILIZE", "armed": False, "ts_ms": 10_000}
    assert mod.guard_problem(ok, now_ms=10_500) is None
    assert "does not exist" in mod.guard_problem(None)
    assert "stale" in mod.guard_problem(ok, now_ms=20_000)
    assert "not connected" in mod.guard_problem({**ok, "connected": False}, now_ms=10_500)
    assert "GUIDED" in mod.guard_problem({**ok, "guided": True, "mode": "GUIDED"}, now_ms=10_500)
    assert "GUIDED" in mod.guard_problem({**ok, "mode": "GUIDED"}, now_ms=10_500)
    assert "armed" in mod.guard_problem({**ok, "armed": True}, now_ms=10_500)


def test_source_has_no_gripper_and_no_mavlink():
    source = SCRIPT.read_text().lower()
    assert "gripper" not in source
    assert "pymavlink" not in source and "mavutil" not in source and "set_mode" not in source and "mavlink" not in source.replace("never opens mavlink", "").replace("opens mavlink", "")
