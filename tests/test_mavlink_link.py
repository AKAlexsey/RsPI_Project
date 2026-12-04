"""Spec 1.3.9: the Pi MAVLink clients identify as an onboard computer (sysid = the vehicle's, component 191-194)."""

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from swarm import mavlink_link
from swarm.wifi_guard.mavsource import MavlinkSource

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "app" / "scripts"

MAV_TYPE_GCS, MAV_TYPE_ONBOARD, MAV_TYPE_QUADROTOR = 6, 18, 2
AUTOPILOT_ARDUPILOT, AUTOPILOT_INVALID = 3, 8
STATE_ACTIVE = 4


class FakeMav:
    def __init__(self):
        self.heartbeats = []

    def heartbeat_send(self, *args):
        self.heartbeats.append(args)


class FakeConn:
    def __init__(self, messages=(), source_system=None, source_component=None):
        self.mav = FakeMav()
        self.messages = list(messages)
        self.source_system, self.source_component = source_system, source_component
        self.closed = False

    def recv_match(self, type=None, blocking=True, timeout=None):
        return self.messages.pop(0) if self.messages else None

    def close(self):
        self.closed = True


@pytest.fixture
def fake_pymavlink(monkeypatch):
    """A stand-in for pymavlink.mavutil that records the connection arguments."""
    created = []

    def mavlink_connection(device, source_system, source_component):
        conn = FakeConn(source_system=source_system, source_component=source_component)
        conn.device = device
        created.append(conn)
        return conn

    mavlink = SimpleNamespace(MAV_TYPE_GCS=MAV_TYPE_GCS, MAV_TYPE_ONBOARD_CONTROLLER=MAV_TYPE_ONBOARD,
                              MAV_AUTOPILOT_INVALID=AUTOPILOT_INVALID, MAV_STATE_ACTIVE=STATE_ACTIVE)
    mavutil = types.SimpleNamespace(mavlink_connection=mavlink_connection, mavlink=mavlink)
    package = types.ModuleType("pymavlink")
    package.mavutil = mavutil
    monkeypatch.setitem(sys.modules, "pymavlink", package)
    monkeypatch.setitem(sys.modules, "pymavlink.mavutil", mavutil)
    monkeypatch.delenv("FC_SYSID", raising=False)
    return created


def beat(mav_type=MAV_TYPE_QUADROTOR, autopilot=AUTOPILOT_ARDUPILOT, base_mode=0):
    return SimpleNamespace(type=mav_type, autopilot=autopilot, base_mode=base_mode)


# ---- component ids and constants ----
def test_component_ids_follow_the_spec():
    assert (mavlink_link.COMPONENT_SWARM_FC, mavlink_link.COMPONENT_WIFI_GUARD, mavlink_link.COMPONENT_TOOLS,
            mavlink_link.COMPONENT_PARAMS) == (191, 192, 193, 194)
    assert mavlink_link.DEFAULT_COMPONENT == 193


def test_constants_match_pymavlink():
    mavutil = pytest.importorskip("pymavlink.mavutil")
    assert mavutil.mavlink.MAV_TYPE_GCS == mavlink_link.MAV_TYPE_GCS
    assert mavutil.mavlink.MAV_TYPE_ONBOARD_CONTROLLER == mavlink_link.MAV_TYPE_ONBOARD_CONTROLLER
    assert mavutil.mavlink.MAV_AUTOPILOT_INVALID == mavlink_link.MAV_AUTOPILOT_INVALID


# ---- sysid from the environment ----
def test_sysid_defaults_to_one_and_reads_fc_sysid():
    assert mavlink_link.vehicle_sysid({}) == 1
    assert mavlink_link.vehicle_sysid({"FC_SYSID": ""}) == 1
    assert mavlink_link.vehicle_sysid({"FC_SYSID": " 7 "}) == 7
    assert mavlink_link.vehicle_sysid({"FC_SYSID": "254"}) == 254


def test_sysid_reads_the_process_environment_by_default(monkeypatch):
    monkeypatch.setenv("FC_SYSID", "5")
    assert mavlink_link.vehicle_sysid() == 5
    monkeypatch.delenv("FC_SYSID")
    assert mavlink_link.vehicle_sysid() == 1


@pytest.mark.parametrize("bad", ["abc", "1.5", "0", "-1", "255", "256", "1000"])
def test_sysid_refuses_unusable_values_and_never_255(bad):
    with pytest.raises(ValueError, match="FC_SYSID"):
        mavlink_link.vehicle_sysid({"FC_SYSID": bad})


def test_connect_uses_the_vehicle_sysid_and_the_component(fake_pymavlink, monkeypatch):
    mavlink_link.connect("udpout", "127.0.0.1", 14553)
    assert (fake_pymavlink[0].source_system, fake_pymavlink[0].source_component) == (1, 193)
    assert fake_pymavlink[0].device == "udpout:127.0.0.1:14553"

    monkeypatch.setenv("FC_SYSID", "3")
    mavlink_link.connect("udpout", "127.0.0.1", 14552, component=mavlink_link.COMPONENT_WIFI_GUARD)
    assert (fake_pymavlink[1].source_system, fake_pymavlink[1].source_component) == (3, 192)

    mavlink_link.connect("udpout", "127.0.0.1", 14551, component=mavlink_link.COMPONENT_SWARM_FC)
    assert (fake_pymavlink[2].source_system, fake_pymavlink[2].source_component) == (3, 191)
    assert all(c.source_system != 255 for c in fake_pymavlink)


def test_connect_refuses_to_run_as_a_ground_station(fake_pymavlink, monkeypatch):
    monkeypatch.setenv("FC_SYSID", "255")
    with pytest.raises(ValueError):
        mavlink_link.connect()
    assert fake_pymavlink == []


# ---- the heartbeat that is sent ----
def test_heartbeat_is_an_onboard_controller_without_autopilot(fake_pymavlink):
    conn = FakeConn()
    mavlink_link.send_heartbeat(conn)
    assert conn.mav.heartbeats == [(MAV_TYPE_ONBOARD, AUTOPILOT_INVALID, 0, 0, STATE_ACTIVE)]
    assert MAV_TYPE_GCS not in conn.mav.heartbeats[0][:1]
    assert 255 not in conn.mav.heartbeats[0]


def test_wait_heartbeat_sends_onboard_heartbeats_with_the_source_ids(fake_pymavlink, monkeypatch):
    monkeypatch.setenv("FC_SYSID", "4")
    conn = mavlink_link.connect("udpout", "127.0.0.1", 14553)
    autopilot = beat()
    conn.messages = [autopilot]
    assert mavlink_link.wait_heartbeat(conn, 1.0) is autopilot
    assert conn.mav.heartbeats and all(h[0] == MAV_TYPE_ONBOARD and h[1] == AUTOPILOT_INVALID for h in conn.mav.heartbeats)
    assert (conn.source_system, conn.source_component) == (4, 193)


# ---- the filter ----
@pytest.mark.parametrize("message", [
    beat(mav_type=MAV_TYPE_ONBOARD, autopilot=AUTOPILOT_INVALID),   # the echo of another Pi client
    beat(mav_type=MAV_TYPE_ONBOARD, autopilot=AUTOPILOT_ARDUPILOT),  # an onboard computer is never the autopilot
    beat(mav_type=MAV_TYPE_GCS, autopilot=AUTOPILOT_INVALID),
    beat(mav_type=MAV_TYPE_GCS, autopilot=AUTOPILOT_ARDUPILOT),
    beat(autopilot=AUTOPILOT_INVALID),                               # a vehicle-type component without an autopilot
])
def test_filter_rejects_everything_that_is_not_an_autopilot(message):
    assert mavlink_link.is_autopilot_heartbeat(message) is False
    assert MavlinkSource("h", 1, connect=lambda: FakeConn([message])).poll() is None


def test_filter_accepts_an_autopilot():
    assert mavlink_link.is_autopilot_heartbeat(beat()) is True


def test_wait_heartbeat_skips_echoes_and_returns_the_autopilot(fake_pymavlink):
    autopilot = beat(base_mode=81)
    conn = FakeConn([beat(MAV_TYPE_ONBOARD, AUTOPILOT_INVALID), beat(MAV_TYPE_GCS), beat(autopilot=AUTOPILOT_INVALID),
                     autopilot, beat(base_mode=1)])
    assert mavlink_link.wait_heartbeat(conn, 2.0) is autopilot


def test_wait_heartbeat_times_out_when_only_echoes_arrive(fake_pymavlink):
    conn = FakeConn([beat(MAV_TYPE_ONBOARD, AUTOPILOT_INVALID)] * 3)
    assert mavlink_link.wait_heartbeat(conn, 0.05) is None
    assert conn.mav.heartbeats  # it kept registering itself while it waited


# ---- the clients ----
def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_wifi_guard_connects_as_component_192(monkeypatch):
    calls = []
    monkeypatch.setattr(mavlink_link, "connect", lambda *a, **k: calls.append((a, k)) or FakeConn())
    MavlinkSource("127.0.0.1", 14552).beat()
    assert calls == [(("udpout", "127.0.0.1", 14552), {"component": 192})]


def test_wifi_guard_sends_the_onboard_heartbeat_by_default(fake_pymavlink, monkeypatch):
    monkeypatch.setenv("FC_SYSID", "2")
    src = MavlinkSource("127.0.0.1", 14552)
    src.beat()
    conn = fake_pymavlink[0]
    assert (conn.source_system, conn.source_component) == (2, 192)
    assert conn.mav.heartbeats == [(MAV_TYPE_ONBOARD, AUTOPILOT_INVALID, 0, 0, STATE_ACTIVE)]


def test_fc_heartbeat_script_is_a_tools_client(monkeypatch, capsys):
    script = load_script("fc_heartbeat")
    calls = []
    conn = FakeConn()
    monkeypatch.setattr(script.mavlink_link, "connect", lambda *a, **k: calls.append((a, k)) or conn)
    hb = SimpleNamespace(type=2, autopilot=3, base_mode=81, custom_mode=0, system_status=3, mavlink_version=3,
                         get_srcSystem=lambda: 1, get_srcComponent=lambda: 1)
    monkeypatch.setattr(script.mavlink_link, "wait_heartbeat", lambda c, t: hb)
    assert script.main(["--count", "2"]) == 0
    assert calls == [(("udpout", "127.0.0.1", 14553), {"component": 193})]
    assert conn.closed and "HEARTBEAT 2/2" in capsys.readouterr().out


def test_gripper_script_is_a_tools_client(monkeypatch):
    script = load_script("gripper_test")
    calls = []
    monkeypatch.setattr(script.mavlink_link, "connect", lambda *a, **k: calls.append((a, k)) or FakeConn())
    monkeypatch.setattr(script.mavlink_link, "wait_heartbeat", lambda c, t: None)  # no FC: stops before any command
    assert script.main(["--yes-props-removed"]) == 1
    assert calls == [(("udpout", "127.0.0.1", 14553), {"component": 193})]


def test_mavlink_router_verify_probe_is_a_tools_client():
    defaults = yaml.safe_load((ROOT / "roles/mavlink_router/defaults/main.yml").read_text())
    probe = defaults["mavlink_router_verify_script"]
    assert "component=mavlink_link.COMPONENT_TOOLS" in probe
    verify = yaml.safe_load((ROOT / "roles/mavlink_router/tasks/verify.yml").read_text())
    task = next(t for t in verify if "Wait for the autopilot HEARTBEAT" in t.get("name", ""))
    assert task["environment"]["FC_SYSID"] == "{{ fc_sysid }}"


# ---- where the sysid comes from ----
def test_fc_sysid_is_one_shared_variable_for_drone_env_and_the_guard():
    group_vars = yaml.safe_load((ROOT / "inventory/group_vars/drones/main.yml").read_text())
    assert group_vars["fc_sysid"] == 1
    assert "FC_SYSID={{ fc_sysid }}" in (ROOT / "roles/common/templates/drone.env.j2").read_text()
    assert "FC_SYSID={{ fc_sysid }}" in (ROOT / "roles/wifi_guard/templates/wifi_guard.env.j2").read_text()


def test_no_pi_code_sends_as_sysid_255_or_as_a_gcs():
    for path in (ROOT / "app" / "swarm").rglob("*.py"):
        text = path.read_text()
        assert "MAV_TYPE_GCS," not in text.replace("MAV_TYPE_GCS = 6", "")  # never passed to heartbeat_send
        assert "source_system=255" not in text and "SOURCE_SYSTEM = 255" not in text
