"""Exercise the real settings -> open_link -> shared helper boundary without a MAVLink transport."""

import os
import sys
from types import ModuleType, SimpleNamespace

import pytest
from fake_fc import INT16, REAL32, FakeClock, FakeConn, FakeFC, FakeMav

from swarm import mavlink_link
from swarm.fcparams import cli, client, link, settings


class PacketMav(FakeMav):
    """Model pymavlink's encoder: each send uses mav.srcSystem, independently of conn.source_system."""

    def __init__(self, fc, source_system, source_component):
        super().__init__(fc)
        self.srcSystem = source_system
        self.srcComponent = source_component
        self.packets = []

    def __getattr__(self, name):
        send = super().__getattr__(name)

        def produce(*args, **kwargs):
            self.packets.append((self.srcSystem, self.srcComponent, name, args))
            send(*args, **kwargs)

        return produce


@pytest.fixture
def transport(monkeypatch, tmp_path):
    clock = FakeClock()
    monkeypatch.setattr(client, "CLOCK", clock)
    for key in list(os.environ):
        if key.startswith("FC_PARAMS_") or key == "FC_SYSID":
            monkeypatch.delenv(key)
    monkeypatch.setenv("SWARM_ENV_FILE", str(tmp_path / "drone.env"))
    monkeypatch.setenv("FC_PARAMS_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("FC_PARAMS_BACKUP_DIR", str(tmp_path / "backups"))
    state = SimpleNamespace(clock=clock, fc=None, created=[])

    def mavlink_connection(device, source_system, source_component):
        conn = FakeConn(state.fc)
        conn.source_system, conn.source_component = source_system, source_component
        conn.mav = PacketMav(state.fc, source_system, source_component)
        conn.device = device
        state.created.append(conn)
        return conn

    mavutil = SimpleNamespace(
        mavlink_connection=mavlink_connection,
        mavlink=SimpleNamespace(MAV_TYPE_ONBOARD_CONTROLLER=18, MAV_AUTOPILOT_INVALID=8, MAV_STATE_ACTIVE=4),
    )
    package = ModuleType("pymavlink")
    package.mavutil = mavutil
    monkeypatch.setitem(sys.modules, "pymavlink", package)
    monkeypatch.setitem(sys.modules, "pymavlink.mavutil", mavutil)
    return state


@pytest.mark.parametrize("origin", ["flag", "file"])
def test_resolved_identity_reaches_real_factory(transport, monkeypatch, tmp_path, origin):
    transport.fc = FakeFC(transport.clock, {"VALUE": (0.5, REAL32)}, sysid=3)
    if origin == "flag":
        monkeypatch.setenv("FC_SYSID", "1")
        flags = ["--sysid", "3"]
    else:
        (tmp_path / "drone.env").write_text("FC_SYSID=3\n")
        flags = []
    assert cli.main([*flags, "get", "VALUE"]) == 0
    conn = transport.created[0]
    assert conn.device == "udpout:127.0.0.1:14554" and conn.closed
    assert conn.mav.packets
    assert all(packet[:2] == (3, 194) for packet in conn.mav.packets)
    assert next(packet[3] for packet in conn.mav.packets if packet[2] == "heartbeat_send") == (18, 8, 0, 0, 4)
    assert next(packet[3][:2] for packet in conn.mav.packets if packet[2] == "param_request_read_send") == (3, 1)


@pytest.mark.parametrize("env_sysid,expected", [(None, 1), ("7", 7)])
def test_shared_helper_keeps_existing_callers_identity(transport, monkeypatch, env_sysid, expected):
    transport.fc = FakeFC(transport.clock, {})
    if env_sysid is not None:
        monkeypatch.setenv("FC_SYSID", env_sysid)
    conn = mavlink_link.connect()
    mavlink_link.send_heartbeat(conn)
    assert conn.mav.packets == [(expected, 193, "heartbeat_send", (18, 8, 0, 0, 4))]


@pytest.mark.parametrize("param_name", ["MAV_SYSID", "SYSID_THISMAV"])
def test_id_write_updates_subsequent_encoder_sources_and_targets(transport, param_name):
    transport.fc = FakeFC(transport.clock, {param_name: (1, INT16), "VALUE": (0.5, REAL32)})
    st = settings.resolve({})
    fc_link = link.open_link(st)
    conn = fc_link.conn
    fc_client = client.FcClient(fc_link, st)
    fc_client.connect()
    fc_client.set_param(param_name, 3, INT16)
    # Check the explicit read-back, later writes, and periodic heartbeat on the same connection.
    fc_client.set_param("VALUE", 1.5, REAL32)
    fc_link.send_heartbeat()
    packets = conn.mav.packets
    id_write = next(i for i, p in enumerate(packets) if p[2] == "param_set_send")
    assert packets[id_write][:2] == (1, 194)
    assert packets[id_write][3][:2] == (1, 1)
    subsequent = packets[id_write + 1:]
    assert subsequent and all(p[:2] == (3, 194) for p in subsequent)
    targeted = [p for p in subsequent if p[2] != "heartbeat_send"]
    assert all(p[3][:2] == (3, 1) for p in targeted)
    assert targeted[0][2:] == ("param_request_read_send", (3, 1, param_name.encode(), -1))
    assert any(p[2] == "param_set_send" and p[3][2] == b"VALUE" for p in targeted)
    assert any(p[2] == "heartbeat_send" for p in subsequent)
    # pymavlink can recreate its encoder using this connection attribute on a protocol change.
    assert conn.source_system == 3


@pytest.mark.parametrize("bad", [0, 255, -1, 256])
def test_shared_helper_rejects_invalid_explicit_sources(transport, bad):
    with pytest.raises(ValueError, match="FC_SYSID"):
        mavlink_link.connect(source_system=bad)
    assert transport.created == []
