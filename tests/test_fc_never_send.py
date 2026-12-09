"""swarm-fc must never act on the FC beyond the D4 allow-list.

Only these may leave the process: the onboard-computer HEARTBEAT; COMMAND_LONG 511 (SET_MESSAGE_INTERVAL), 512 (REQUEST_MESSAGE) and
211 (DO_GRIPPER); SET_POSITION_TARGET_LOCAL_NED, only while the last FC HEARTBEAT said GUIDED and armed; and (D6, N5) OBSTACLE_DISTANCE
(sensor data: allowed in any FC state, but only while `fc_control_obstacles_enabled` and with fresh tof.obstacles; on a disarmed FC it makes
nothing act, on an armed one with avoidance configured by the phase 2 parameters it can slow or stop the drone, which is its purpose). Never: arm/disarm (400),
a mode change (SET_MODE, DO_SET_MODE 176), RC_CHANNELS_OVERRIDE, MANUAL_CONTROL, PARAM_SET, a motor test (209), a reboot (246),
SET_POSITION_TARGET_GLOBAL_INT, SET_ATTITUDE_TARGET. The proof has parts: every send of every simulated scenario is on the allowed
list (and the checker is shown to fail on each forbidden one); the link class offers no other way to send; the package source contains
no trace of any forbidden message or command.
"""

import ast
import logging
from pathlib import Path

import pytest
from fake_fc_stream import ID, FakeClock, FakeConn, Rig, SimFC, make_settings, rad, tof_payload, write_mode

from swarm.fc import link as fc_link
from swarm.fc import telemetry

PACKAGE = Path(fc_link.__file__).parent
STREAM_IDS = {number for number, _name, _topic in telemetry.STREAMS}
HEARTBEAT = ("heartbeat_send", (18, 8, 0, 0, 4))             # MAV_TYPE_ONBOARD_CONTROLLER, MAV_AUTOPILOT_INVALID, no flags, no mode, ACTIVE


SETPOINT = "set_position_target_local_ned_send"
OBSTACLE = "obstacle_distance_send"
GUIDED_MODE = 4


def assert_only_allowed(rig):
    sent = rig.sent()
    assert sent, "the scenario sent nothing at all: the test would prove nothing"
    for name, args in sent:
        if (name, args) == HEARTBEAT:
            continue
        if name == SETPOINT:
            _time, target, component, frame, mask, *rest = args
            assert (target, component, frame, mask) == (rig.settings.sysid, 1, 9, 0x05C7)
            assert rest[:3] == [0.0, 0.0, 0.0] and rest[6:9] == [0.0, 0.0, 0.0] and rest[9] == 0.0     # no position, accel or yaw
            continue
        if name == OBSTACLE:
            assert rig.settings.obstacles_enabled, "OBSTACLE_DISTANCE sent while disabled"
            time_usec, sensor_type, distances, increment, min_cm, max_cm, increment_f, angle_offset, frame = args
            assert (sensor_type, increment, increment_f, angle_offset, frame) == (0, 5, 5.0, 0.0, 12)
            assert len(distances) == 72 and all(isinstance(d, int) and 1 <= d <= 65535 for d in distances)
            assert 0 <= min_cm < max_cm <= 65534 and all(d == 65535 or min_cm <= d <= max_cm for d in distances)
            continue
        assert name == "command_long_send", f"{name} must never be sent"
        target_system, target_component, command, confirmation, p1, p2, *rest = args
        assert (target_system, target_component, confirmation) == (rig.settings.sysid, 1, 0) and rest == [0, 0, 0, 0, 0]
        assert command in (511, 512, 211), f"COMMAND_LONG {command} must never be sent"
        if command == 511:
            assert int(p1) in STREAM_IDS and p2 > 0                # a stream we publish, switched on (never -1 = off, never 0 = default)
        elif command == 512:
            assert int(p1) == ID["AUTOPILOT_VERSION"]
        else:
            assert p1 == 1.0 and p2 in (0.0, 1.0)                  # gripper 1: open or close
    assert all(conn.unexpected == [] for conn in rig.opened), [conn.unexpected for conn in rig.opened]
    # every setpoint was sent while the last HEARTBEAT the FC had emitted said GUIDED and armed
    assert all(sp["hb_mode"] == GUIDED_MODE and sp["hb_armed"] for sp in rig.sim.setpoints), rig.sim.setpoints
    assert len(rig.sim.setpoints) == sum(1 for name, _ in sent if name == SETPOINT)


def scenario_normal(rig):
    rig.sim.sensors |= {"DISTANCE_SENSOR", "OPTICAL_FLOW", "GPS_RAW_INT"}
    rig.sim.down_lidar = True
    rig.run(30)


def scenario_armed_in_guided(rig):
    rig.run(3)
    rig.sim.custom_mode, rig.sim.armed, rig.sim.system_status = 4, True, 4              # the pilot arms and flips to GUIDED
    rig.sim.next_beat = rig.clock.t
    rig.sim.attitude = (rad(8), rad(-4), rad(120))
    rig.run(10)
    rig.sim.armed, rig.sim.custom_mode = False, 9
    rig.run(5)


def scenario_every_mode_and_unknown_modes(rig):
    for mode in (0, 2, 3, 4, 5, 6, 9, 16, 17, 21, 22, 12, 99):
        rig.sim.custom_mode = mode
        rig.sim.next_beat = rig.clock.t
        rig.run(1.2)


def scenario_fc_loss_and_reboot(rig):
    rig.run(5)
    rig.sim.alive = False
    rig.run(8)
    rig.sim.reboot()
    rig.sim.alive = True
    rig.sim.next_beat = rig.clock.t
    rig.run(5)


def scenario_refused_acks(rig):
    rig.sim.ack_result = {511: 3, 512: 2}
    rig.run(8)


def scenario_statustext_flood(rig):
    rig.run(2)
    for number in range(200):
        rig.sim.statustext(f"Arm: pretend {number % 7}", 4)
        rig.sim.statustext("Disarming motors", 6)
        rig.run(0.05)


def scenario_link_failure(rig):
    rig.run(4)
    rig.conn.fail_recv = ConnectionRefusedError("refused")
    rig.run(1)
    rig.run(6)


def scenario_other_systems_and_garbage(rig):
    rig.sim.extra_heartbeats = [(255, 190, 6, 8), (1, 194, 18, 8), (2, 1, 2, 3)]
    rig.run(3)
    rig.sim.queue.append(rig.sim.msg("ATTITUDE", roll="x"))
    rig.sim.queue.append(rig.sim.msg("COMMAND_ACK", command=400, result=0))            # an arm ack that is not ours
    rig.sim.queue.append(rig.sim.msg("COMMAND_LONG", command=400, param1=1.0))         # somebody asks swarm-fc to arm: it is not even read
    rig.run(3)


def scenario_stream_running(rig):
    """The setpoint stream flies, then the FC leaves GUIDED, is disarmed, comes back, and the FC goes silent."""
    stream = rig.service.stream
    rig.sim.custom_mode, rig.sim.armed, rig.sim.system_status = GUIDED_MODE, True, 4
    rig.sim.give_position(0.5)
    rig.sim.next_beat = rig.clock.t
    rig.run(2)

    def refresh(seconds, **kw):
        for _ in range(round(seconds / 0.1)):
            stream.set_velocity({"forward": 0.2, "right": 0.0, "up": 0.0, "yaw_rate": 10.0, **kw}, rig.clock.t)
            stream.set_altitude({"alt_m": 1.0, "climb_mps": 0.3}, rig.clock.t)
            rig.run(0.1)

    refresh(2)                                                  # climbing and moving
    stream.hold(rig.clock.t)
    refresh(1)
    lease = rig.service.lease.acquire("t", 2.0)["lease"]        # released while the stream runs
    refresh(0.5)
    rig.service.lease.release(lease)
    rig.run(1)
    rig.service.lease.acquire("t", 0.3)                         # expires while the stream runs
    refresh(1)
    rig.sim.custom_mode = 0                                     # the pilot leaves GUIDED
    rig.sim.next_beat = rig.clock.t
    refresh(1)
    rig.sim.custom_mode, rig.sim.armed = GUIDED_MODE, False     # GUIDED but disarmed
    rig.sim.next_beat = rig.clock.t
    refresh(1)
    rig.sim.armed = True
    rig.sim.next_beat = rig.clock.t
    refresh(1)
    rig.sim.alive = False                                       # the FC goes silent
    refresh(5)
    assert rig.sim.setpoints, "the scenario must really send setpoints"
    rig.service.link.send_gripper("open")                       # the allowed gripper command (the handlers come in Pass C)


def scenario_commands_and_gripper(rig):
    """Every bus command through the real handlers: flying, refusals, all gripper outcomes, an FC loss while the gripper waits."""
    from swarm import bus
    from swarm.fc.commands import Commands

    commands = Commands(rig.service)
    rig.service.gripper.attach(lambda req, result: None, lambda req, code, msg, **details: None)
    calls = iter(range(10_000))
    token = [None]

    def call(cmd, **args):
        try:
            return commands.handlers()[cmd](bus.Request(id=str(next(calls)), client="t", cmd=cmd, args=args, lease=token[0]))
        except bus.CommandError:
            return None

    last = []

    def new_lease():
        for old in last:                                          # free the previous one first
            try:
                commands.handlers()["release"](bus.Request(id=str(next(calls)), client="t", cmd="release", lease=old))
            except bus.CommandError:
                pass
        req = bus.Request(id=str(next(calls)), client="t", cmd="acquire", args={"client": "t", "ttl_s": 2.0})
        last[:] = [commands.handlers()["acquire"](req)["lease"]]
        return last[0]

    rig.sim.custom_mode, rig.sim.armed, rig.sim.system_status = GUIDED_MODE, True, 4
    rig.sim.give_position(0.5)
    rig.sim.next_beat = rig.clock.t
    rig.run(2)
    token[0] = new_lease()
    call("set_velocity", forward=2.0, right=0.0, up=0.0, yaw_rate=90.0)
    call("set_altitude", alt_m=1.0)
    rig.run(0.3)
    call("hold")
    for result in (0, 2, 5, 4):
        rig.sim.ack_result[211] = result
        call("gripper", action="open")
        rig.run(0.2)
    rig.sim.ack_script[211] = []                                  # no ack at all: the timeout
    call("gripper", action="close")
    call("gripper", action="open")                                # busy
    call("gripper", action="nonsense")
    call("renew")
    rig.run(2.5)
    token[0] = new_lease()
    rig.sim.custom_mode = 0                                       # refusals: not guided, not armed, no lease, wrong token
    rig.sim.next_beat = rig.clock.t
    rig.run(0.3)
    call("set_velocity", forward=0.1, right=0.0, up=0.0)
    rig.sim.custom_mode, rig.sim.armed = GUIDED_MODE, False
    rig.sim.next_beat = rig.clock.t
    rig.run(0.3)
    call("set_altitude", alt_m=1.0)
    token[0] = "wrong"
    call("set_velocity", forward=0.1, right=0.0, up=0.0)
    token[0] = None
    call("gripper", action="open")
    rig.sim.ack_script.pop(211)
    rig.sim.armed = True
    rig.sim.next_beat = rig.clock.t
    rig.run(0.3)
    token[0] = new_lease()
    call("gripper", action="open")
    rig.sim.alive = False                                         # the FC is lost while the gripper waits and while commands arrive
    rig.sim.ack_script[211] = []
    rig.run(4)
    call("set_velocity", forward=0.1, right=0.0, up=0.0)
    call("hold")
    call("release")
    assert rig.sim.setpoints and any(c == 211 for c, *_ in rig.sim.commands), "the scenario must really fly and grip"


def scenario_obstacles_flowing(rig):
    """tof.obstacles at 10 Hz in every FC state: disarmed, GUIDED armed with a flying stream, FC silent, back again, then the data stops."""
    def feed(seconds):
        for _ in range(round(seconds / 0.1)):
            rig.tof.push(tof_payload(rig.clock))
            rig.run(0.1)

    feed(2)
    rig.sim.custom_mode, rig.sim.armed, rig.sim.system_status = GUIDED_MODE, True, 4
    rig.sim.give_position(0.5)
    rig.sim.next_beat = rig.clock.t
    rig.service.lease.acquire("t", 2.0)
    rig.service.stream.set_velocity({"forward": 0.2, "right": 0.0, "up": 0.0, "yaw_rate": 0.0}, rig.clock.t)
    feed(2)
    rig.sim.alive = False
    feed(4)
    rig.sim.alive = True
    rig.sim.next_beat = rig.clock.t
    feed(2)
    rig.run(2)                                                  # the data stops
    assert any(name == OBSTACLE for name, _ in rig.sent()), "the scenario must really send obstacle data"


SCENARIOS = [scenario_normal, scenario_armed_in_guided, scenario_every_mode_and_unknown_modes, scenario_fc_loss_and_reboot,
             scenario_refused_acks, scenario_statustext_flood, scenario_link_failure, scenario_other_systems_and_garbage, scenario_stream_running,
             scenario_commands_and_gripper, scenario_obstacles_flowing]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__.removeprefix("scenario_"))
def test_only_the_allowed_messages_leave_the_service(scenario, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))
    scenario(rig)
    assert_only_allowed(rig)


def test_only_the_allowed_messages_leave_the_service_with_every_topic_off_or_fast():
    for env in ({"FC_RATE_ATTITUDE_HZ": "0", "FC_RATE_LOCAL_POSITION_HZ": "0", "FC_RATE_BATTERY_HZ": "0", "FC_RATE_FLOW_HZ": "0",
                 "FC_RATE_LIDAR_ALTITUDE_HZ": "0", "FC_RATE_GPS_HZ": "0"},
                {"FC_RATE_ATTITUDE_HZ": "50", "FC_RATE_STATUS_HZ": "50", }):
        clock = FakeClock()
        rig = Rig(clock, SimFC(clock), make_settings(**env))
        rig.run(10)
        assert_only_allowed(rig)


def test_the_follower_control_mode_does_not_add_any_command(tmp_path):
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock), make_settings(FC_CONTROL_MODE_FILE=write_mode(tmp_path / "mode", "follower")))
    rig.sim.custom_mode = 4
    rig.run(10)
    assert rig.pub.last("fc.status")["control_mode"] == "follower"
    assert_only_allowed(rig)


def test_switching_the_control_mode_back_and_forth_does_not_add_any_command(tmp_path):
    clock = FakeClock()
    path = write_mode(tmp_path / "mode", "pilot")
    rig = Rig(clock, SimFC(clock), make_settings(FC_CONTROL_MODE_FILE=path))
    scenario_stream_running(rig)
    for mode in ("follower", "pilot", "garbage", "follower"):
        write_mode(path, mode)
        rig.run(2)
    assert_only_allowed(rig)


# ---- the checker itself fails on every forbidden message --------------------------------------------------------------------------

FORBIDDEN_SENDS = [
    ("command_long_send", (1, 1, 400, 0, 1.0, 0.0, 0, 0, 0, 0, 0)),         # arm / disarm
    ("command_long_send", (1, 1, 176, 0, 1.0, 4.0, 0, 0, 0, 0, 0)),         # DO_SET_MODE
    ("command_long_send", (1, 1, 209, 0, 1.0, 0.0, 0, 0, 0, 0, 0)),         # motor test
    ("command_long_send", (1, 1, 246, 0, 1.0, 0.0, 0, 0, 0, 0, 0)),         # reboot
    ("set_mode_send", (1, 1, 4)),
    ("rc_channels_override_send", (1, 1, 1500, 1500, 1000, 1500, 0, 0, 0, 0)),
    ("manual_control_send", (1, 0, 0, 500, 0, 0)),
    ("param_set_send", (1, 1, b"ARMING_CHECK", 0.0, 9)),
    ("set_position_target_global_int_send", (0, 1, 1, 6, 0x05C7, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)),
    ("set_attitude_target_send", (0, 1, 1, 0, [1, 0, 0, 0], 0, 0, 0, 0.5)),
    ("obstacle_distance_send", (0, 0, [65535] * 71, 5, 10, 350, 5.0, 0.0, 12)),         # a bin missing
    ("obstacle_distance_send", (0, 0, [0] * 72, 5, 10, 350, 5.0, 0.0, 12)),             # a 0 bin (ArduPilot drops it)
    ("obstacle_distance_send", (0, 0, [100] * 72, 5, 10, 350, 5.0, 0.0, 1)),            # the wrong frame
    ("obstacle_distance_send", (0, 1, [100] * 72, 5, 10, 350, 5.0, 0.0, 12)),           # the wrong sensor type
    ("obstacle_distance_send", (0, 0, [500] * 72, 5, 10, 350, 5.0, 0.0, 12)),           # a bin above max_distance
]


@pytest.mark.parametrize("send", FORBIDDEN_SENDS, ids=lambda item: f"{item[0]}-{item[1][2] if item[0] == 'command_long_send' else ''}")
def test_the_checker_fails_on_every_forbidden_message(send):
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))
    rig.run(3)
    assert_only_allowed(rig)                                    # clean so far
    rig.conn.sent.append(send)
    with pytest.raises(AssertionError):
        assert_only_allowed(rig)


def test_the_checker_fails_on_a_setpoint_sent_when_the_last_heartbeat_was_not_guided_and_armed():
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))
    scenario_stream_running(rig)
    assert_only_allowed(rig)
    rig.sim.setpoints[0]["hb_mode"] = 0
    with pytest.raises(AssertionError):
        assert_only_allowed(rig)
    rig.sim.setpoints[0]["hb_mode"], rig.sim.setpoints[0]["hb_armed"] = GUIDED_MODE, False
    with pytest.raises(AssertionError):
        assert_only_allowed(rig)


def test_the_checker_fails_on_obstacle_data_sent_while_the_feature_is_disabled():
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock), make_settings(FC_OBSTACLES_ENABLED="false"))
    rig.run(3)
    assert_only_allowed(rig)
    rig.conn.sent.append(("obstacle_distance_send", (0, 0, [100] * 72, 5, 10, 350, 5.0, 0.0, 12)))
    with pytest.raises(AssertionError, match="while disabled"):
        assert_only_allowed(rig)


def test_the_stream_scenario_really_exercises_setpoints_and_the_gripper():
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))
    scenario_stream_running(rig)
    assert len(rig.sim.setpoints) > 40
    assert (211, 1.0, 0.0) in rig.sim.commands


def test_the_requested_streams_are_exactly_the_telemetry_ones():
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))
    rig.run(3)
    requested = {int(p1) for command, p1, _ in rig.sim.commands if command == 511}
    assert requested == {1, 24, 30, 32, 100, 132, 193}


# ---- the link offers no other way ---------------------------------------------------------------------------------------------


def test_the_link_class_has_no_method_that_could_send_anything_else():
    public = {name for name in vars(fc_link.Link) if not name.startswith("_")}
    assert public == {"recv", "send_heartbeat", "set_message_interval", "request_message", "send_gripper", "send_setpoint",
                      "send_obstacle_distance", "close"}
    assert fc_link.ALLOWED_COMMANDS == {511, 512, 211}


@pytest.mark.parametrize("command", [400, 176, 21, 22, 246, 209, 183, 31010, 0, 510, 513])
def test_the_link_refuses_every_other_command_id(command):
    clock = FakeClock()
    link = fc_link.Link(FakeConn(SimFC(clock)), 1, send_heartbeat=lambda: None, is_autopilot_heartbeat=lambda m: True)
    with pytest.raises(ValueError):
        link._command(command, 1.0, 0.0)
    assert link.conn.sent == []


# ---- the source ------------------------------------------------------------------------------------------------------------------------

FORBIDDEN = (
    "arm_disarm", "component_arm", "do_set_mode", "set_mode", "rc_channels_override", "rc_channel", "manual_control", "param_set",
    "param_request", "set_position_target_global", "set_attitude_target", "motor_test", "do_motor", "preflight", "reboot", "command_int",
    "mission", "takeoff", "waypoint", "servo", "mavutil.mavlink.mav_cmd", "send_mavlink", "msg_send",
)


def _code_tokens(path):
    """Every identifier, attribute name and non-docstring string constant of a source file (comments and docstrings excluded)."""
    tree = ast.parse(path.read_text())
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef) and node.body and isinstance(node.body[0], ast.Expr)
                  and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str)}
    tokens = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            tokens.append(node.id)
        elif isinstance(node, ast.Attribute):
            tokens.append(node.attr)
        elif isinstance(node, ast.alias):
            tokens.append(node.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            tokens.append(node.value)
    return tokens


def test_the_package_source_has_no_forbidden_message_or_command():
    files = sorted(PACKAGE.glob("*.py"))
    assert {f.name for f in files} == {"__init__.py", "__main__.py", "altitude.py", "commands.py", "control_cli.py", "control_mode.py", "gripper.py", "lease.py", "link.py",
                                       "obstacles.py", "safety.py", "service.py", "settings.py", "setpoint.py", "telemetry.py"}
    for path in files:
        for token in _code_tokens(path):
            lowered = token.lower()
            for word in FORBIDDEN:
                assert word not in lowered, f"{path.name}: {token!r} contains {word!r}"


def test_the_only_mavlink_sends_in_the_package_are_command_long_the_local_setpoint_and_obstacle_distance_in_link_py():
    sends = {}
    for path in sorted(PACKAGE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute) and (node.attr.endswith("_send") or node.attr in ("send", "write")):
                sends.setdefault(path.name, set()).add(node.attr)
    assert sends == {"link.py": {"command_long_send", "set_position_target_local_ned_send", "obstacle_distance_send"}}


def test_the_heartbeat_comes_from_the_shared_onboard_helper_not_from_this_package():
    link_text = (PACKAGE / "link.py").read_text()
    assert "mavlink_link.send_heartbeat(conn)" in link_text and "COMPONENT_SWARM_FC" in link_text
    for path in PACKAGE.glob("*.py"):
        assert not [t for t in _code_tokens(path) if "gcs" in t.lower()], path.name      # never the ground-station identity


def test_the_package_does_not_import_the_parameter_tool():
    for path in PACKAGE.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom | ast.Import):
                names = [getattr(node, "module", None) or ""] + [a.name for a in node.names]
                assert not any("fcparams" in n for n in names), path.name
