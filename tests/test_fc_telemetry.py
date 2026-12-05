"""swarm.fc.telemetry: the message -> payload mappings of contract §4.1 (units §3), pure functions, no pymavlink."""

import math
from types import SimpleNamespace as NS

import pytest

from swarm.fc import telemetry as tm


def hb(custom_mode=0, base_mode=81, system_status=3, mtype=2, autopilot=3):
    return NS(custom_mode=custom_mode, base_mode=base_mode, system_status=system_status, type=mtype, autopilot=autopilot)


# ---- modes, armed, system status --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("number,name", [
    (0, "STABILIZE"), (2, "ALT_HOLD"), (3, "AUTO"), (4, "GUIDED"), (5, "LOITER"), (6, "RTL"), (9, "LAND"), (16, "POSHOLD"),
    (17, "BRAKE"), (21, "SMART_RTL"), (22, "FLOWHOLD"), (20, "GUIDED_NOGPS"),
])
def test_copter_mode_names(number, name):
    assert tm.mode_name(hb(custom_mode=number)) == name


@pytest.mark.parametrize("number", [8, 10, 12, 99, 255])
def test_an_unknown_mode_number_gives_mode_n(number):
    assert tm.mode_name(hb(custom_mode=number)) == f"MODE_{number}"


def test_a_vehicle_that_is_no_arducopter_gets_no_copter_name():
    assert tm.mode_name(hb(custom_mode=4, mtype=1)) == "MODE_4"            # fixed wing: 4 is not GUIDED here
    assert tm.mode_name(hb(custom_mode=4, autopilot=12)) == "MODE_4"       # PX4


def test_armed_comes_from_the_safety_armed_bit():
    assert tm.heartbeat_armed(hb(base_mode=81)) is False
    assert tm.heartbeat_armed(hb(base_mode=81 | 128)) is True


@pytest.mark.parametrize("number,name", [(3, "STANDBY"), (4, "ACTIVE"), (5, "CRITICAL"), (0, "UNINIT"), (42, "STATE_42")])
def test_system_status_names(number, name):
    assert tm.system_status_name(hb(system_status=number)) == name


def test_status_payload_guided_needs_a_live_link():
    limits = {"max_speed_mps": 0.5, "max_climb_mps": 0.3, "max_alt_m": 1.5, "max_yaw_rate_dps": 45.0}
    live = tm.status_payload(connected=True, armed=False, mode="GUIDED", system_status="STANDBY", control_mode="pilot", limits=limits)
    assert live["guided"] is True and live["lease"] is None and live["limits"] == limits
    lost = tm.status_payload(connected=False, armed=False, mode="GUIDED", system_status="STANDBY", control_mode="pilot", limits=limits)
    assert lost["guided"] is False
    other = tm.status_payload(connected=True, armed=False, mode="GUIDED_NOGPS", system_status="STANDBY", control_mode="pilot", limits=limits)
    assert other["guided"] is False


# ---- attitude -----------------------------------------------------------------------------------------------------------------


def att(roll=0.0, pitch=0.0, yaw=0.0, rs=0.0, ps=0.0, ys=0.0):
    return NS(roll=roll, pitch=pitch, yaw=yaw, rollspeed=rs, pitchspeed=ps, yawspeed=ys)


def test_attitude_is_in_degrees_and_degrees_per_second():
    out = tm.attitude_payload(att(math.radians(10), math.radians(-5), math.radians(90), math.radians(1), math.radians(2), math.radians(-3)))
    assert out == {"roll": 10.0, "pitch": -5.0, "yaw": 90.0, "roll_rate": 1.0, "pitch_rate": 2.0, "yaw_rate": -3.0}


@pytest.mark.parametrize("yaw_deg,expected", [(0, 0.0), (90, 90.0), (-90, 270.0), (-179.99, 180.01), (180, 180.0), (359.999, 0.0),
                                              (-0.001, 0.0), (-360, 0.0), (720.5, 0.5)])
def test_yaw_is_normalised_to_0_360(yaw_deg, expected):
    assert tm.attitude_payload(att(yaw=math.radians(yaw_deg)))["yaw"] == pytest.approx(expected, abs=0.011)
    assert 0.0 <= tm.attitude_payload(att(yaw=math.radians(yaw_deg)))["yaw"] < 360.0


def test_a_nan_angle_becomes_zero_not_invalid_json():
    assert tm.attitude_payload(att(roll=float("nan"), yaw=float("inf")))["roll"] == 0.0


# ---- local position -----------------------------------------------------------------------------------------------------------


def pos(x=0.0, y=0.0, z=0.0, vx=0.0, vy=0.0, vz=0.0):
    return NS(x=x, y=y, z=z, vx=vx, vy=vy, vz=vz)


def test_local_position_altitude_is_minus_z():
    out = tm.local_position_payload(pos(1.0, 2.0, -0.75, 0.1, 0.2, -0.3), True)
    assert out == {"x": 1.0, "y": 2.0, "z": -0.75, "vx": 0.1, "vy": 0.2, "vz": -0.3, "alt_m": 0.75, "valid": True}
    assert tm.local_position_payload(pos(z=0.0), False)["alt_m"] == 0.0 and str(tm.local_position_payload(pos(z=0.0), False)["alt_m"]) == "0.0"
    assert tm.local_position_payload(pos(z=1.2), False)["alt_m"] == -1.2           # below the origin: negative height


@pytest.mark.parametrize("flags,expected", [
    (8 | 32, True),                 # relative horizontal + absolute altitude
    (16 | 32, True),                # absolute horizontal + altitude
    (1 | 2 | 4 | 8 | 16 | 32, True),
    (128 | 32, False),              # constant position mode (no GPS, no flow): no horizontal estimate
    (8, False),                     # no altitude estimate
    (32, False),
    (0, False),
    (8 | 32 | 1024, False),         # EKF uninitialised
])
def test_ekf_flags_decide_the_position_estimate(flags, expected):
    assert tm.ekf_position_ok(flags) is expected


# ---- lidar, flow, battery, gps, events ---------------------------------------------------------------------------------------------


def dist(current=45, low=10, high=1200, orientation=25):
    return NS(current_distance=current, min_distance=low, max_distance=high, orientation=orientation)


def test_lidar_is_in_metres_with_range_validity():
    assert tm.lidar_payload(dist(45)) == {"altitude_m": 0.45, "min_m": 0.1, "max_m": 12.0, "valid": True}
    assert tm.lidar_payload(dist(10))["valid"] is True and tm.lidar_payload(dist(1200))["valid"] is True      # the limits are inside
    assert tm.lidar_payload(dist(9))["valid"] is False and tm.lidar_payload(dist(1201))["valid"] is False
    assert tm.lidar_payload(dist(45, 10, 0))["valid"] is False                                                 # no max: nothing is valid


def test_only_the_downward_sensor_counts():
    assert tm.is_down_sensor(dist(orientation=25)) is True
    assert tm.is_down_sensor(dist(orientation=0)) is False        # forward
    assert tm.is_down_sensor(dist(orientation=24)) is False       # up


def test_flow_validity_follows_the_quality_threshold():
    assert tm.flow_payload(NS(quality=200), 1) == {"quality": 200, "valid": True}
    assert tm.flow_payload(NS(quality=0), 1) == {"quality": 0, "valid": False}
    assert tm.flow_payload(NS(quality=50), 100)["valid"] is False


def test_battery_units_and_unknown_values_are_null():
    assert tm.battery_payload(NS(voltage_battery=11100, current_battery=250, battery_remaining=77)) == {
        "voltage_v": 11.1, "current_a": 2.5, "remaining_pct": 77}
    assert tm.battery_payload(NS(voltage_battery=65535, current_battery=-1, battery_remaining=-1)) == {
        "voltage_v": None, "current_a": None, "remaining_pct": None}
    assert tm.battery_payload(NS(voltage_battery=12600, current_battery=0, battery_remaining=0))["current_a"] == 0.0


def test_gps_units_and_unknown_hdop():
    msg = NS(fix_type=3, satellites_visible=9, lat=473977420, lon=-85455940, alt=488123, eph=121)
    assert tm.gps_payload(msg) == {"fix_type": 3, "satellites": 9, "lat": 47.397742, "lon": -8.545594, "alt_msl_m": 488.123, "hdop": 1.21}
    assert tm.gps_payload(NS(fix_type=0, satellites_visible=0, lat=0, lon=0, alt=0, eph=65535))["hdop"] is None


@pytest.mark.parametrize("number,name", [(0, "emergency"), (2, "critical"), (4, "warning"), (6, "info"), (7, "debug"), (9, "debug")])
def test_severity_names(number, name):
    assert tm.severity_name(number) == name


def test_event_text_is_cleaned():
    assert tm.event_payload(NS(severity=4, text="PreArm: Compass not healthy\x00\x00")) == {
        "severity": "warning", "text": "PreArm: Compass not healthy"}
    assert tm.event_payload(NS(severity=6, text=b"Hello\x00junk"))["text"] == "Hello"


def test_firmware_version():
    assert tm.firmware_version(NS(flight_sw_version=(4 << 24) | (7 << 16) | (3 << 8) | 255)) == "4.7.3"
