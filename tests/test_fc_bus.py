"""swarm-fc on the real bus (ZeroMQ over ipc:// in a temp run dir) and as a process; the link class; the settings.

* the service publishes the `fc.*` topics a subscriber sees, answers `ping`/`version`/`snapshot`, and knows no movement command yet;
* `python -m swarm.fc` starts without pymavlink and a router (degraded, not crashed), answers the bus and stops on SIGTERM;
* `swarm.fc.link` sends exactly the COMMAND_LONG messages it is asked for and imports pymavlink lazily;
* the settings: precedence, validation.
"""

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fake_fc_stream import ID, FakeConn, SimFC, make_settings

from swarm import bus
from swarm.fc import link as fc_link
from swarm.fc import settings as fc_settings
from swarm.fc.service import FcService

APP = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture(autouse=True)
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path))
    return tmp_path


class RealtimeClock:
    """The sim wants a `.t` attribute; here it is the real monotonic clock."""

    @property
    def t(self) -> float:
        return time.monotonic()


class RealtimeConn(FakeConn):
    """A fake connection for a service running in real time: the sim ticks on every receive, a quiet receive sleeps a little."""

    def recv_match(self, type=None, blocking=False, timeout=None):  # noqa: A002
        self.sim.tick()
        msg = super().recv_match(type, blocking, timeout)
        if msg is None and blocking:
            time.sleep(min(timeout or 0.005, 0.005))
        return msg


@pytest.fixture
def running_service():
    """The real FcService + CommandServer + Publisher on a fake FC, in the thread that owns the sockets."""
    sim = SimFC(RealtimeClock())
    sim.sensors |= {"DISTANCE_SENSOR", "OPTICAL_FLOW", "GPS_RAW_INT"}
    sim.down_lidar = True
    sim.custom_mode = 4
    stop = threading.Event()
    state = {}

    def worker():
        with bus.Publisher("fc") as publisher:
            server = bus.CommandServer("fc", {}, service="swarm-fc", version="9.9", snapshot=publisher.snapshot)
            st = make_settings()

            def open_link(settings):
                conn = RealtimeConn(sim)
                return fc_link.Link(conn, settings.sysid, send_heartbeat=lambda: conn.record("heartbeat_send", (18, 8, 0, 0, 4)),
                                    is_autopilot_heartbeat=lambda m: m.autopilot != 8 and m.type not in (6, 18))

            service = FcService(st, publisher.publish, open_link_fn=open_link, log=logging.getLogger("test.fc.bus"))
            state["service"] = service
            state["ready"] = True
            try:
                service.run(stop, server.poll)
            finally:
                service.close()
                server.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not state.get("ready") and time.monotonic() < deadline:
        time.sleep(0.01)
    yield sim
    stop.set()
    thread.join(5)
    assert not thread.is_alive()


def wait_for(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_a_subscriber_sees_every_fc_topic_with_the_contract_fields(running_service):
    seen = {}
    with bus.Subscriber("fc", topics=["fc."]) as sub:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not {"fc.status", "fc.attitude", "fc.local_position", "fc.lidar_altitude", "fc.flow",
                                                    "fc.battery", "fc.gps", "fc.service"} <= seen.keys():
            got = sub.recv(200)
            if got:
                seen[got[0]] = got[1]
    assert {"fc.status", "fc.attitude", "fc.local_position", "fc.lidar_altitude", "fc.flow", "fc.battery", "fc.gps", "fc.service"} <= seen.keys()
    for topic, payload in seen.items():
        assert payload["v"] == 1 and isinstance(payload["ts_ms"], int), topic
        assert abs(bus.now_ms() - payload["ts_ms"]) < 10_000                         # the monotonic clock of the contract
    assert set(seen["fc.status"]) >= {"connected", "armed", "mode", "guided", "system_status", "control_mode", "lease", "limits"}
    assert seen["fc.status"]["mode"] == "GUIDED" and seen["fc.status"]["guided"] is True and seen["fc.status"]["lease"] is None
    assert set(seen["fc.attitude"]) >= {"roll", "pitch", "yaw", "roll_rate", "pitch_rate", "yaw_rate"}
    assert set(seen["fc.local_position"]) >= {"x", "y", "z", "vx", "vy", "vz", "alt_m", "valid"}
    assert set(seen["fc.lidar_altitude"]) >= {"altitude_m", "min_m", "max_m", "valid"}
    assert set(seen["fc.battery"]) >= {"voltage_v", "current_a", "remaining_pct"}
    assert set(seen["fc.gps"]) >= {"fix_type", "satellites", "lat", "lon", "alt_msl_m", "hdop"}
    assert set(seen["fc.service"]) >= {"state", "detail", "uptime_s", "seq"}


def test_the_built_in_commands_work_and_snapshot_has_the_latest_of_every_topic(running_service):
    with bus.CommandClient("fc", "pytest") as client:
        wait_for(lambda: {"fc.status", "fc.attitude", "fc.local_position", "fc.battery", "fc.service", "fc.lidar_altitude", "fc.flow",
                          "fc.gps"} <= client.call("snapshot")["topics"].keys())
        ping = client.call("ping")
        assert ping["uptime_s"] >= 0
        assert client.call("version") == {"contract": 1, "service": "swarm-fc", "version": "9.9"}
        first = client.call("snapshot")["topics"]
        time.sleep(0.6)
        second = client.call("snapshot")["topics"]
    assert second["fc.attitude"]["ts_ms"] > first["fc.attitude"]["ts_ms"]               # the latest, not the first
    assert second["fc.service"]["seq"] >= first["fc.service"]["seq"]
    assert "fc.event" not in first                                                      # nothing happened: nothing to snapshot
    assert all(not topic.endswith(".frame") for topic in second)


def test_snapshot_includes_a_status_event_once_it_happened(running_service):
    with bus.CommandClient("fc", "pytest") as client:
        wait_for(lambda: "fc.status" in client.call("snapshot")["topics"])
        running_service.statustext("PreArm: Compass not healthy", 4)
        event = wait_for(lambda: client.call("snapshot")["topics"].get("fc.event"))
    assert event["severity"] == "warning" and event["text"] == "PreArm: Compass not healthy"


@pytest.mark.parametrize("cmd", ["acquire", "release", "renew", "set_velocity", "set_altitude", "hold", "gripper", "arm", "set_mode", "takeoff"])
def test_the_movement_commands_do_not_exist_in_d3(running_service, cmd):
    with bus.CommandClient("fc", "pytest") as client, pytest.raises(bus.UnknownCmd):
        client.call(cmd, {"forward": 0.1})


def test_a_bus_command_never_reaches_the_fc(running_service):
    with bus.CommandClient("fc", "pytest") as client:
        wait_for(lambda: "fc.status" in client.call("snapshot")["topics"])
        for cmd in ("ping", "version", "snapshot"):
            client.call(cmd)
        for cmd in ("set_velocity", "arm", "set_mode", "gripper"):
            with pytest.raises(bus.UnknownCmd):
                client.call(cmd)
    commands = {command for command, _p1, _p2 in running_service.commands}
    assert commands <= {511, 512}


# ---- the process ----------------------------------------------------------------------------------------------------------------------


def start_service(tmp_path, **env_extra):
    if tmp_path.is_dir() and "FC_CONTROL_MODE_FILE" not in env_extra:
        (tmp_path / "fc_control.mode").write_text("pilot\n")
        env_extra["FC_CONTROL_MODE_FILE"] = str(tmp_path / "fc_control.mode")
    env = {**os.environ, "PYTHONPATH": str(APP), bus.RUN_DIR_ENV: str(tmp_path), "SWARM_ENV_FILE": str(tmp_path / "none.env"),
           "FC_ENV_FILE": str(tmp_path / "none-fc.env"), "FC_UDP_PORT": "14599", "PYTHONUNBUFFERED": "1", **env_extra}
    return subprocess.Popen([sys.executable, "-B", "-m", "swarm.fc"], env=env, cwd=APP, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def test_python_m_swarm_fc_runs_degraded_without_a_router_and_stops_on_sigterm(tmp_path):
    proc = start_service(tmp_path)
    try:
        with bus.CommandClient("fc", "pytest", timeout_s=0.5) as client:
            wait_for(lambda: _try(lambda: client.call("ping")), timeout=15)
            assert client.call("version")["service"] == "swarm-fc"
            service = wait_for(lambda: client.call("snapshot")["topics"].get("fc.service"))
            status = wait_for(lambda: client.call("snapshot")["topics"].get("fc.status"))
        assert service["state"] == "degraded" and status["connected"] is False and status["mode"] == "UNKNOWN"
        assert status["limits"] == {"max_speed_mps": 0.5, "max_climb_mps": 0.3, "max_alt_m": 1.5, "max_yaw_rate_dps": 45.0}
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    out = proc.stdout.read()
    assert "started: drone sysid=1 control_mode=pilot" in out and "stopping" in out
    assert "Traceback" not in out and out.count("\n") < 12                              # quiet: no per-message or per-retry logging


def _try(fn):
    try:
        return fn()
    except bus.CommandError:
        return None


def test_an_invalid_setting_stops_the_service_with_exit_2_and_a_message(tmp_path):
    proc = start_service(tmp_path, FC_UDP_PORT="70000")
    out, _ = proc.communicate(timeout=15)
    assert proc.returncode == 2 and "invalid settings: FC_UDP_PORT" in out


def test_an_invalid_mode_file_does_not_stop_the_service_it_reports_pilot_and_says_why(tmp_path):
    (tmp_path / "bad.mode").write_text("autonomous\n")
    proc = start_service(tmp_path, FC_CONTROL_MODE_FILE=str(tmp_path / "bad.mode"))
    try:
        with bus.CommandClient("fc", "pytest", timeout_s=0.5) as client:
            wait_for(lambda: _try(lambda: client.call("ping")), timeout=15)
            status = wait_for(lambda: client.call("snapshot")["topics"].get("fc.status"))
            service = wait_for(lambda: client.call("snapshot")["topics"].get("fc.service"))
        assert status["control_mode"] == "pilot" and "control mode file" in service["detail"] and "autonomous" in service["detail"]
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    out = proc.stdout.read()
    assert "WARNING control mode file" in out and "started: drone sysid=1 control_mode=pilot" in out


def test_without_a_bus_directory_the_service_exits_1(tmp_path):
    proc = start_service(tmp_path / "missing")
    out, _ = proc.communicate(timeout=15)
    assert proc.returncode == 1 and "bus fc not available" in out


def test_the_package_keeps_python_m_swarm_fc_and_the_old_module_is_gone():
    import importlib

    module = importlib.import_module("swarm.fc")
    assert module.NAME == "fc" and callable(module.main)
    assert (APP / "swarm/fc/__main__.py").is_file() and not (APP / "swarm/fc.py").exists()


def test_the_package_imports_without_pymavlink_and_zmq_only_when_the_service_runs():
    code = (f"import sys; sys.path.insert(0, {str(APP)!r}); import swarm.fc, swarm.fc.settings, swarm.fc.telemetry, swarm.fc.link; "
            "print('pymavlink' in sys.modules, 'zmq' in sys.modules)")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.split() == ["False", "False"]


# ---- the link ---------------------------------------------------------------------------------------------------------------------------


def make_link():
    sim = SimFC(RealtimeClock())
    conn = FakeConn(sim)
    return fc_link.Link(conn, 7, send_heartbeat=lambda: conn.record("heartbeat_send", (18, 8, 0, 0, 4)), is_autopilot_heartbeat=lambda m: True), conn


def test_set_message_interval_and_request_message_are_command_long_to_the_autopilot():
    link, conn = make_link()
    link.set_message_interval(30, 100_000)
    link.request_message(148)
    link.send_heartbeat()
    assert conn.sent == [
        ("command_long_send", (7, 1, 511, 0, 30.0, 100000.0, 0, 0, 0, 0, 0)),
        ("command_long_send", (7, 1, 512, 0, 148.0, 0.0, 0, 0, 0, 0, 0)),
        ("heartbeat_send", (18, 8, 0, 0, 4)),
    ]
    assert conn.unexpected == []


def test_recv_filters_the_message_types_and_does_not_block_with_a_zero_timeout():
    seen = []

    class Conn:
        def recv_match(self, **kwargs):
            seen.append(kwargs)

    link = fc_link.Link(Conn(), 1, send_heartbeat=lambda: None, is_autopilot_heartbeat=lambda m: True)
    link.recv(0.0)
    link.recv(0.05)
    assert seen[0]["blocking"] is False and seen[0]["timeout"] is None
    assert seen[1]["blocking"] is True and seen[1]["timeout"] == 0.05
    assert set(seen[0]["type"]) == set(fc_link.RECV_TYPES) and "HEARTBEAT" in seen[0]["type"]


def test_open_link_uses_the_swarm_fc_component_and_the_resolved_sysid(monkeypatch):
    calls = {}

    def fake_connect(mode, host, port, component, source_system):
        calls.update(mode=mode, host=host, port=port, component=component, source_system=source_system)
        return FakeConn(SimFC(RealtimeClock()))

    from swarm import mavlink_link

    monkeypatch.setattr(mavlink_link, "connect", fake_connect)
    monkeypatch.setattr(mavlink_link, "send_heartbeat", lambda conn: conn.record("heartbeat_send", ()))
    link = fc_link.open_link(make_settings(FC_SYSID="3", FC_UDP_PORT="14551"))
    assert calls == {"mode": "udpout", "host": "127.0.0.1", "port": 14551, "component": 191, "source_system": 3}
    link.send_heartbeat()
    assert link.conn.sent == [("heartbeat_send", ())] and link.sysid == 3


def test_message_ids_of_the_streams_are_the_mavlink_ones():
    assert {name: number for number, name, _topic in __import__("swarm.fc.telemetry", fromlist=["x"]).STREAMS} == {
        "ATTITUDE": 30, "LOCAL_POSITION_NED": 32, "SYS_STATUS": 1, "DISTANCE_SENSOR": 132, "OPTICAL_FLOW": 100, "GPS_RAW_INT": 24,
        "EKF_STATUS_REPORT": 193}
    assert ID["AUTOPILOT_VERSION"] == 148


# ---- settings -----------------------------------------------------------------------------------------------------------------------------


def test_settings_precedence_is_environment_then_fc_env_then_drone_env_then_default(tmp_path):
    drone, fc = tmp_path / "drone.env", tmp_path / "fc.env"
    drone.write_text("FC_SYSID=4\nFC_UDP_PORT=14999\nFC_MAX_ALT_M=9\nFC_CONTROL_MODE_FILE=/from/drone.env\n")
    fc.write_text("FC_MAX_ALT_M=2.5\nFC_RATE_ATTITUDE_HZ=7\n# comment\nFC_CONTROL_MODE_FILE=/from/fc.env\n")
    base = {"SWARM_ENV_FILE": str(drone), "FC_ENV_FILE": str(fc)}
    st = fc_settings.resolve({**base, "FC_RATE_ATTITUDE_HZ": "3"})
    assert (st.sysid, st.port, st.max_alt_m, st.control_mode_file, st.rates_hz["attitude"]) == (4, 14999, 2.5, "/from/fc.env", 3.0)
    assert fc_settings.resolve({**base, "FC_CONTROL_MODE_FILE": "/from/env"}).control_mode_file == "/from/env"
    st = fc_settings.resolve(base)
    assert st.rates_hz["attitude"] == 7.0 and st.rates_hz["gps"] == 1.0 and st.host == "127.0.0.1"
    st = fc_settings.resolve({"SWARM_ENV_FILE": str(tmp_path / "x"), "FC_ENV_FILE": str(tmp_path / "y")})
    assert (st.sysid, st.port, st.max_alt_m, st.control_mode_file) == (1, 14551, 1.5, "/etc/swarm/fc_control.mode")


@pytest.mark.parametrize("env", [
    {"FC_SYSID": "0"}, {"FC_SYSID": "255"}, {"FC_SYSID": "x"}, {"FC_UDP_PORT": "0"}, {"FC_UDP_PORT": "70000"}, {"FC_UDP_PORT": "abc"},
    {"FC_MAX_SPEED_MPS": "0"}, {"FC_MAX_CLIMB_MPS": "-1"}, {"FC_MAX_ALT_M": "high"},
    {"FC_MAX_YAW_RATE_DPS": "0"}, {"FC_HEARTBEAT_TIMEOUT_S": "0"}, {"FC_EKF_RATE_HZ": "0"}, {"FC_FLOW_MIN_QUALITY": "-1"},
    {"FC_RATE_STATUS_HZ": "0"}, {"FC_RATE_ATTITUDE_HZ": "51"}, {"FC_RATE_GPS_HZ": "-1"}, {"FC_RATE_FLOW_HZ": "fast"},
])
def test_settings_reject_bad_values(env):
    with pytest.raises(fc_settings.SettingsError):
        make_settings(**env)


def test_a_blank_value_falls_back_to_the_next_source(tmp_path):
    fc = tmp_path / "fc.env"
    fc.write_text("FC_MAX_ALT_M=2\n")
    st = fc_settings.resolve({"SWARM_ENV_FILE": str(tmp_path / "x"), "FC_ENV_FILE": str(fc), "FC_MAX_ALT_M": "  ", "FC_SYSID": ""})
    assert st.max_alt_m == 2.0 and st.sysid == 1


def test_the_limits_object_is_what_fc_status_reports():
    st = make_settings()
    assert st.limits() == {"max_speed_mps": 0.5, "max_climb_mps": 0.3, "max_alt_m": 1.5, "max_yaw_rate_dps": 45.0}
    json.dumps(st.limits())
