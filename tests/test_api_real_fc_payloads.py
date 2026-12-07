"""swarm.api.types against payloads captured from the real swarm-fc on drone1 (`bus_cmd.py fc snapshot`, 2026-12-07, E1).

swarm-fc 0.1.0, ArduPilot 4.7.3 on USB, FC disarmed on the bench with no GPS fix and no flow/lidar. fc.local_position,
fc.lidar_altitude and fc.flow were not in the snapshot (the FC doesn't send them there), so they have no real payload yet.
"""

import pytest

from fake_services import FakeFc, run_dir  # noqa: F401
from swarm import bus
from swarm.api import Drone
from swarm.api import types

REAL = {
    "fc.attitude": {"pitch": -4.05, "pitch_rate": 0.03, "roll": 1.95, "roll_rate": -0.01, "ts_ms": 2618386, "v": 1, "yaw": 357.31, "yaw_rate": 0.06},
    "fc.battery": {"current_a": 1.48, "remaining_pct": 67, "ts_ms": 2618088, "v": 1, "voltage_v": 25.815},
    "fc.event": {"severity": "critical", "text": "PreArm: Compass 1 not healthy", "ts_ms": 2603557, "v": 1},
    "fc.gps": {"alt_msl_m": 0.0, "fix_type": 0, "hdop": None, "lat": 0.0, "lon": 0.0, "satellites": 0, "ts_ms": 2618089, "v": 1},
    "fc.service": {"detail": "FC connected (ArduPilot 4.7.3)", "seq": 1110, "state": "ok", "ts_ms": 2617783, "uptime_s": 1111.0, "v": 1},
    "fc.status": {
        "armed": False, "connected": True, "control_mode": "pilot", "guided": False, "lease": None,
        "limits": {"max_alt_m": 1.5, "max_climb_mps": 0.3, "max_speed_mps": 0.5, "max_yaw_rate_dps": 45.0},
        "mode": "STABILIZE", "system_status": "STANDBY", "ts_ms": 2617962, "v": 1,
    },
}  # fmt: skip


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(bus, "now_ms", lambda: 2618400)


@pytest.mark.parametrize("topic", sorted(REAL))
def test_a_real_payload_parses_into_its_type(topic):
    value = types.parse(topic, REAL[topic])
    assert type(value) is types.TYPES[topic]
    assert value.ts_ms == REAL[topic]["ts_ms"] and not value.stale


def test_real_status_attitude_battery_gps_values():
    status = types.parse("fc.status", REAL["fc.status"])
    assert (status.connected, status.armed, status.mode, status.guided, status.control_mode) == (True, False, "STABILIZE", False, "pilot")
    assert status.lease is None and status.limits["max_speed_mps"] == 0.5
    assert types.parse("fc.attitude", REAL["fc.attitude"]).yaw == pytest.approx(357.31)
    assert types.parse("fc.battery", REAL["fc.battery"]).remaining_pct == 67
    gps = types.parse("fc.gps", REAL["fc.gps"])
    assert (gps.fix_type, gps.satellites) == (0, 0)


def test_the_real_prearm_event_seeds_fc_events_from_the_snapshot(run_dir):
    """A program that starts after "PreArm: Compass 1 not healthy" still sees it, marked as from the snapshot."""
    with FakeFc() as fc:
        fc.publish("fc.event", REAL["fc.event"])
        with Drone(client="pytest", snapshot_timeout_s=0.2) as drone:
            (event,) = drone.fc.events
            assert (event.severity, event.text, event.from_snapshot) == ("critical", "PreArm: Compass 1 not healthy", True)
            assert event.age_s == pytest.approx((2618400 - 2603557) / 1000.0) and not event.stale
