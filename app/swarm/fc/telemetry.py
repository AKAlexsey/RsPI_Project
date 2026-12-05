"""MAVLink message -> `fc.*` topic payload (contract §4.1, units §3). Pure functions: no pymavlink, no I/O, no clock.

Every function takes a message object with pymavlink's attribute names and returns the topic-specific fields; the service adds
`v` and `ts_ms`. Tables are the ArduCopter ones (checked against ArduPilot 4.7.3: ArduCopter/mode.h, MAV_MODE_FLAG, MAV_STATE).
"""

from __future__ import annotations

import math
from typing import Any

MAV_MODE_FLAG_SAFETY_ARMED = 128
MAV_AUTOPILOT_ARDUPILOTMEGA = 3
# MAV_TYPE of the multicopters ArduCopter reports: quadrotor, coaxial, helicopter, hexarotor, octorotor, tricopter, dodecarotor, decarotor.
COPTER_TYPES = frozenset({2, 3, 4, 13, 14, 15, 29, 35})

# ArduCopter `custom_mode` -> name (ArduCopter/mode.h, Mode::Number)
COPTER_MODES = {
    0: "STABILIZE", 1: "ACRO", 2: "ALT_HOLD", 3: "AUTO", 4: "GUIDED", 5: "LOITER", 6: "RTL", 7: "CIRCLE", 9: "LAND",
    11: "DRIFT", 13: "SPORT", 14: "FLIP", 15: "AUTOTUNE", 16: "POSHOLD", 17: "BRAKE", 18: "THROW", 19: "AVOID_ADSB",
    20: "GUIDED_NOGPS", 21: "SMART_RTL", 22: "FLOWHOLD", 23: "FOLLOW", 24: "ZIGZAG", 25: "SYSTEMID", 26: "AUTOROTATE",
    27: "AUTO_RTL",
}
GUIDED_MODE = "GUIDED"

# MAV_STATE
SYSTEM_STATES = {
    0: "UNINIT", 1: "BOOT", 2: "CALIBRATING", 3: "STANDBY", 4: "ACTIVE", 5: "CRITICAL", 6: "EMERGENCY", 7: "POWEROFF",
    8: "FLIGHT_TERMINATION",
}
# MAV_SEVERITY
SEVERITIES = ("emergency", "alert", "critical", "error", "warning", "notice", "info", "debug")

# MAVLink message ids the service asks for (SET_MESSAGE_INTERVAL) and the topic rate that drives each one.
MSG_SYS_STATUS = 1
MSG_GPS_RAW_INT = 24
MSG_ATTITUDE = 30
MSG_LOCAL_POSITION_NED = 32
MSG_OPTICAL_FLOW = 100
MSG_DISTANCE_SENSOR = 132
MSG_EKF_STATUS_REPORT = 193
MSG_AUTOPILOT_VERSION = 148
# (message id, name for the log, topic whose rate it follows; "ekf" = the EKF rate setting)
STREAMS = (
    (MSG_ATTITUDE, "ATTITUDE", "attitude"),
    (MSG_LOCAL_POSITION_NED, "LOCAL_POSITION_NED", "local_position"),
    (MSG_SYS_STATUS, "SYS_STATUS", "battery"),
    (MSG_DISTANCE_SENSOR, "DISTANCE_SENSOR", "lidar_altitude"),
    (MSG_OPTICAL_FLOW, "OPTICAL_FLOW", "flow"),
    (MSG_GPS_RAW_INT, "GPS_RAW_INT", "gps"),
    (MSG_EKF_STATUS_REPORT, "EKF_STATUS_REPORT", "ekf"),
)

DISTANCE_SENSOR_DOWN = 25               # MAV_SENSOR_ROTATION_PITCH_270: pointing down
UINT16_UNKNOWN = 65535                  # SYS_STATUS.voltage_battery, GPS_RAW_INT.eph: "unknown"

# EKF_STATUS_FLAGS
EKF_POS_HORIZ_REL = 8
EKF_POS_HORIZ_ABS = 16
EKF_POS_VERT_ABS = 32
EKF_UNINITIALIZED = 1024


def _num(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _text(raw: Any) -> str:
    if isinstance(raw, bytes | bytearray):
        raw = bytes(raw).decode("utf-8", errors="replace")
    return str(raw).split("\x00", 1)[0].strip()


def heartbeat_armed(msg: Any) -> bool:
    return bool(int(msg.base_mode) & MAV_MODE_FLAG_SAFETY_ARMED)


def mode_name(msg: Any) -> str:
    """The ArduCopter mode name of a HEARTBEAT; `MODE_<n>` for a number the table does not know or a vehicle that is no copter."""
    number = int(msg.custom_mode)
    if int(msg.autopilot) == MAV_AUTOPILOT_ARDUPILOTMEGA and int(msg.type) in COPTER_TYPES and number in COPTER_MODES:
        return COPTER_MODES[number]
    return f"MODE_{number}"


def system_status_name(msg: Any) -> str:
    number = int(msg.system_status)
    return SYSTEM_STATES.get(number, f"STATE_{number}")


def status_payload(*, connected: bool, armed: bool, mode: str, system_status: str, control_mode: str, limits: dict[str, float],
                   lease: dict[str, Any] | None = None) -> dict[str, Any]:
    """`fc.status`. `guided` needs a live link: a lost FC never claims to be guided."""
    return {
        "connected": connected,
        "armed": armed,
        "mode": mode,
        "guided": connected and mode == GUIDED_MODE,
        "system_status": system_status,
        "control_mode": control_mode,
        "lease": lease,
        "limits": dict(limits),
    }


def wrap_deg(angle_deg: float) -> float:
    """An angle normalised to 0 <= a < 360, rounded to 0.01 deg."""
    wrapped = round(angle_deg % 360.0, 2)
    return 0.0 if wrapped >= 360.0 else wrapped


def attitude_payload(msg: Any) -> dict[str, Any]:
    """`fc.attitude`: rad -> deg, rad/s -> deg/s, yaw 0-360."""
    deg = math.degrees
    return {
        "roll": round(deg(_num(msg.roll)), 2),
        "pitch": round(deg(_num(msg.pitch)), 2),
        "yaw": wrap_deg(deg(_num(msg.yaw))),
        "roll_rate": round(deg(_num(msg.rollspeed)), 2),
        "pitch_rate": round(deg(_num(msg.pitchspeed)), 2),
        "yaw_rate": round(deg(_num(msg.yawspeed)), 2),
    }


def ekf_position_ok(flags: int) -> bool:
    """The EKF has a horizontal and a vertical position estimate (a relative or absolute horizontal one, and an absolute altitude)."""
    flags = int(flags)
    horizontal = bool(flags & (EKF_POS_HORIZ_REL | EKF_POS_HORIZ_ABS))
    vertical = bool(flags & EKF_POS_VERT_ABS)
    return horizontal and vertical and not flags & EKF_UNINITIALIZED


def local_position_payload(msg: Any, valid: bool) -> dict[str, Any]:
    """`fc.local_position`: NED metres and m/s, `alt_m` = -z. `valid` is decided by the service (fresh position + EKF flags)."""
    z = _num(msg.z)
    return {
        "x": round(_num(msg.x), 3), "y": round(_num(msg.y), 3), "z": round(z, 3),
        "vx": round(_num(msg.vx), 3), "vy": round(_num(msg.vy), 3), "vz": round(_num(msg.vz), 3),
        "alt_m": round(-z, 3) + 0.0,        # + 0.0: no "-0.0" for z = 0
        "valid": bool(valid) and all(math.isfinite(_num(getattr(msg, field), math.nan))
                                    for field in ("x", "y", "z", "vx", "vy", "vz")),
    }


def is_down_sensor(msg: Any) -> bool:
    return int(msg.orientation) == DISTANCE_SENSOR_DOWN


def lidar_payload(msg: Any) -> dict[str, Any]:
    """`fc.lidar_altitude`: cm -> m; `valid` = the distance is within min..max."""
    distance, low, high = _num(msg.current_distance), _num(msg.min_distance), _num(msg.max_distance)
    return {
        "altitude_m": round(distance / 100.0, 3),
        "min_m": round(low / 100.0, 3),
        "max_m": round(high / 100.0, 3),
        "valid": high > 0 and low <= distance <= high,
    }


def flow_payload(msg: Any, min_quality: int) -> dict[str, Any]:
    quality = int(msg.quality)
    return {"quality": quality, "valid": quality >= min_quality}


def battery_payload(msg: Any) -> dict[str, Any]:
    """`fc.battery` from SYS_STATUS: mV -> V, cA -> A, %; the FC's "unknown" values become null."""
    millivolt, centiamp, percent = int(msg.voltage_battery), int(msg.current_battery), int(msg.battery_remaining)
    return {
        "voltage_v": None if millivolt == UINT16_UNKNOWN or millivolt < 0 else round(millivolt / 1000.0, 3),
        "current_a": None if centiamp < 0 else round(centiamp / 100.0, 2),
        "remaining_pct": None if percent < 0 else percent,
    }


def gps_payload(msg: Any) -> dict[str, Any]:
    """`fc.gps` from GPS_RAW_INT: degE7 -> deg, mm -> m, hdop = eph / 100."""
    eph = int(msg.eph)
    return {
        "fix_type": int(msg.fix_type),
        "satellites": int(msg.satellites_visible),
        "lat": round(int(msg.lat) / 1e7, 7),
        "lon": round(int(msg.lon) / 1e7, 7),
        "alt_msl_m": round(int(msg.alt) / 1000.0, 3),
        "hdop": None if eph == UINT16_UNKNOWN else round(eph / 100.0, 2),
    }


def severity_name(number: int) -> str:
    number = int(number)
    return SEVERITIES[number] if 0 <= number < len(SEVERITIES) else "debug"


def event_payload(msg: Any) -> dict[str, Any]:
    """`fc.event` from STATUSTEXT."""
    return {"severity": severity_name(msg.severity), "text": _text(msg.text)}


def firmware_version(msg: Any) -> str:
    """AUTOPILOT_VERSION.flight_sw_version = major << 24 | minor << 16 | patch << 8 | type  ->  "4.7.3"."""
    version = int(msg.flight_sw_version)
    return f"{version >> 24 & 0xFF}.{version >> 16 & 0xFF}.{version >> 8 & 0xFF}"
