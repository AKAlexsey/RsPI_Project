"""swarm-fc must never act on the FC (D3 hard limit).

Only three things may leave the process: the onboard-computer HEARTBEAT, COMMAND_LONG MAV_CMD_SET_MESSAGE_INTERVAL (511) and
COMMAND_LONG MAV_CMD_REQUEST_MESSAGE (512). No arm/disarm, no mode change, no RC override, no parameter write, no motor test, no
reboot, no setpoint. The proof has three parts: every send of every simulated scenario is on the allowed list; the link class offers
no other way to send; the package source contains no trace of any forbidden message or command.
"""

import ast
import logging
from pathlib import Path

import pytest
from fake_fc_stream import ID, FakeClock, FakeConn, Rig, SimFC, make_settings, rad

from swarm.fc import link as fc_link
from swarm.fc import telemetry

PACKAGE = Path(fc_link.__file__).parent
STREAM_IDS = {number for number, _name, _topic in telemetry.STREAMS}
HEARTBEAT = ("heartbeat_send", (18, 8, 0, 0, 4))             # MAV_TYPE_ONBOARD_CONTROLLER, MAV_AUTOPILOT_INVALID, no flags, no mode, ACTIVE


def assert_only_allowed(rig):
    sent = rig.sent()
    assert sent, "the scenario sent nothing at all: the test would prove nothing"
    for name, args in sent:
        if (name, args) == HEARTBEAT:
            continue
        assert name == "command_long_send", f"{name} must never be sent"
        target_system, target_component, command, confirmation, p1, p2, *rest = args
        assert (target_system, target_component, confirmation) == (rig.settings.sysid, 1, 0) and rest == [0, 0, 0, 0, 0]
        assert command in (511, 512), f"COMMAND_LONG {command} must never be sent"
        if command == 511:
            assert int(p1) in STREAM_IDS and p2 > 0                # a stream we publish, switched on (never -1 = off, never 0 = default)
        else:
            assert int(p1) == ID["AUTOPILOT_VERSION"]
    assert all(conn.unexpected == [] for conn in rig.opened), [conn.unexpected for conn in rig.opened]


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


SCENARIOS = [scenario_normal, scenario_armed_in_guided, scenario_every_mode_and_unknown_modes, scenario_fc_loss_and_reboot,
             scenario_refused_acks, scenario_statustext_flood, scenario_link_failure, scenario_other_systems_and_garbage]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__.removeprefix("scenario_"))
def test_only_heartbeat_and_stream_requests_leave_the_service(scenario, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))
    scenario(rig)
    assert_only_allowed(rig)


def test_only_heartbeat_and_stream_requests_leave_the_service_with_every_topic_off_or_fast():
    for env in ({"FC_RATE_ATTITUDE_HZ": "0", "FC_RATE_LOCAL_POSITION_HZ": "0", "FC_RATE_BATTERY_HZ": "0", "FC_RATE_FLOW_HZ": "0",
                 "FC_RATE_LIDAR_ALTITUDE_HZ": "0", "FC_RATE_GPS_HZ": "0"},
                {"FC_RATE_ATTITUDE_HZ": "50", "FC_RATE_STATUS_HZ": "50", "FC_CONTROL_MODE": "follower"}):
        clock = FakeClock()
        rig = Rig(clock, SimFC(clock), make_settings(**env))
        rig.run(10)
        assert_only_allowed(rig)


def test_the_follower_control_mode_does_not_add_any_command():
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock), make_settings(FC_CONTROL_MODE="follower"))
    rig.sim.custom_mode = 4
    rig.run(10)
    assert rig.pub.last("fc.status")["control_mode"] == "follower"
    assert_only_allowed(rig)


def test_the_requested_streams_are_exactly_the_telemetry_ones():
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))
    rig.run(3)
    requested = {int(p1) for command, p1, _ in rig.sim.commands if command == 511}
    assert requested == {1, 24, 30, 32, 100, 132, 193}


# ---- the link offers no other way ---------------------------------------------------------------------------------------------


def test_the_link_class_has_no_method_that_could_send_anything_else():
    public = {name for name in vars(fc_link.Link) if not name.startswith("_")}
    assert public == {"recv", "send_heartbeat", "set_message_interval", "request_message", "close"}
    assert fc_link.ALLOWED_COMMANDS == {511, 512}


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
    "param_request", "set_position_target", "set_attitude_target", "motor_test", "do_motor", "preflight", "reboot", "command_int",
    "mission", "takeoff", "waypoint", "do_gripper", "servo", "mavutil.mavlink.mav_cmd", "send_mavlink", "msg_send",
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
    assert {f.name for f in files} == {"__init__.py", "__main__.py", "lease.py", "link.py", "safety.py", "service.py", "settings.py", "telemetry.py"}
    for path in files:
        for token in _code_tokens(path):
            lowered = token.lower()
            for word in FORBIDDEN:
                assert word not in lowered, f"{path.name}: {token!r} contains {word!r}"


def test_the_only_mavlink_send_in_the_package_is_command_long_in_link_py():
    sends = {}
    for path in sorted(PACKAGE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute) and (node.attr.endswith("_send") or node.attr in ("send", "write")):
                sends.setdefault(path.name, set()).add(node.attr)
    assert sends == {"link.py": {"command_long_send"}}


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
