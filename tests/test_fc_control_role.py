"""fc_control role on the laptop (D3): the real tasks, templates and verify decisions run against fixtures, no drone.

* fc.env: rendered from the inventory, byte-stable, every line is a setting `swarm.fc.settings` reads, and the settings round-trip;
* the swarm-fc unit loads it (`EnvironmentFile=-`) and no other unit does; a bad `env_files` is rejected;
* the checks reject a bad control mode, a bad limit and bad rates;
* the verify decisions (PASS / WARN / FAIL) run against registered probe results;
* the built-in defaults of swarm.fc.settings equal the inventory and the role defaults;
* the shared files: feature flag, site.yml, services.yml, verify_roles.
"""

import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from swarm.fc import settings

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/fc_control"
SERVICES = ROOT / "roles/services"
GROUP_VARS = ROOT / "inventory/group_vars/drones/main.yml"
PLAYBOOK = Path(sys.executable).with_name("ansible-playbook")


def _load(path):
    return yaml.safe_load(Path(path).read_text())


def _task(name, file="main.yml", role=ROLE):
    for task in _load(role / "tasks" / file):
        if task["name"] == name:
            return copy.deepcopy(task)
    raise KeyError(name)


def _ansible(tmp_path, tasks, variables=None, name="play.yml", files=(), expect_ok=True):
    """One play on localhost: the given var files (role defaults, the inventory) first, then `variables` as extra vars."""
    play = [{"name": "case", "hosts": "localhost", "gather_facts": False, "tasks": [
        {"name": "Load the variables", "ansible.builtin.include_vars": {"file": str(f)}} for f in files] + tasks}]
    (tmp_path / name).write_text(yaml.safe_dump(play, sort_keys=False))
    (tmp_path / "extra.json").write_text(json.dumps(variables or {}))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1", ANSIBLE_STDOUT_CALLBACK="default")
    cmd = [str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / name), "-e", f"@{tmp_path / 'extra.json'}"]
    result = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True, timeout=180)
    if expect_ok:
        assert result.returncode == 0, result.stdout + result.stderr
    return result


def _recap(result):
    match = re.search(r"localhost\s*:\s*ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)", result.stdout)
    assert match, result.stdout + result.stderr
    return dict(zip(("ok", "changed", "unreachable", "failed"), map(int, match.groups())))


DEFAULT_FILES = (ROLE / "defaults/main.yml", GROUP_VARS)


def _render_env(tmp_path, variables=None, name="render.yml"):
    out = tmp_path / "fc.env"
    task = {"name": "Render", "ansible.builtin.template": {"src": str(ROLE / "templates/fc.env.j2"), "dest": str(out), "mode": "0644"}}
    shared = {"swarm_etc": str(tmp_path), "swarm_venv": "/opt/swarm/venv", "swarm_app_dir": "/opt/swarm/app"}
    _ansible(tmp_path, [task], {**shared, **(variables or {})}, name=name, files=DEFAULT_FILES)
    return out


def _env(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if line and not line.startswith("#"))


# ---- fc.env ------------------------------------------------------------------------------------------------------------------------


def test_fc_env_carries_the_inventory_values(tmp_path):
    env = _env(_render_env(tmp_path))
    assert env == {
        "FC_CONTROL_MODE": "pilot", "FC_MAX_SPEED_MPS": "0.5", "FC_MAX_CLIMB_MPS": "0.3", "FC_MAX_ALT_M": "1.5",
        "FC_MAX_YAW_RATE_DPS": "45", "FC_HEARTBEAT_TIMEOUT_S": "3", "FC_EKF_RATE_HZ": "2", "FC_FLOW_MIN_QUALITY": "1",
        "FC_RATE_STATUS_HZ": "2", "FC_RATE_ATTITUDE_HZ": "10", "FC_RATE_LOCAL_POSITION_HZ": "10", "FC_RATE_LIDAR_ALTITUDE_HZ": "10",
        "FC_RATE_FLOW_HZ": "5", "FC_RATE_BATTERY_HZ": "1", "FC_RATE_GPS_HZ": "1",
        "FC_SETPOINT_TIMEOUT_S": "0.5", "FC_SETPOINT_RATE_HZ": "10", "FC_LEASE_TTL_DEFAULT_S": "1.0", "FC_ALT_KP": "0.8",
        "FC_GRIPPER_ACK_TIMEOUT_S": "2.0",
    }


def test_fc_env_is_byte_stable_and_starts_with_the_managed_comment(tmp_path):
    first = _render_env(tmp_path).read_bytes()
    second = _render_env(tmp_path, name="again.yml").read_bytes()
    assert first == second and first.startswith(b"# ") and first.endswith(b"\n")
    # the order of the lines does not depend on the order of the dict keys in the inventory
    shuffled = {"fc_telemetry_rates_hz": dict(reversed(list(_load(GROUP_VARS)["fc_telemetry_rates_hz"].items())))}
    assert _render_env(tmp_path, shuffled, name="shuffled.yml").read_bytes() == first


def test_every_line_of_fc_env_is_a_setting_the_service_reads_and_the_values_round_trip(tmp_path):
    out = _render_env(tmp_path, {"fc_control_mode": "follower", "fc_max_speed_mps": 0.8, "fc_telemetry_rates_hz": {
        "status": 4, "attitude": 20, "local_position": 5, "lidar_altitude": 0, "flow": 2.5, "battery": 0.5, "gps": 1}})
    env = _env(out)
    known = {name for _, name, _ in settings.SCALARS} | {settings.rate_env_name(t) for t in settings.RATE_TOPICS}
    assert set(env) <= known and set(env) == known - {"FC_UDP_HOST", "FC_UDP_PORT"}
    st = settings.resolve({**env, "FC_SYSID": "1", "SWARM_ENV_FILE": "/nonexistent", "FC_ENV_FILE": "/nonexistent"})
    assert st.control_mode == "follower" and st.max_speed_mps == 0.8
    assert dict(st.rates_hz) == {"status": 4.0, "attitude": 20.0, "local_position": 5.0, "lidar_altitude": 0.0, "flow": 2.5,
                                 "battery": 0.5, "gps": 1.0}


def test_the_service_reads_the_rendered_file_when_started_by_hand(tmp_path):
    out = _render_env(tmp_path, {"fc_control_mode": "follower"})
    st = settings.resolve({"FC_ENV_FILE": str(out), "SWARM_ENV_FILE": "/nonexistent", "FC_SYSID": "3"})
    assert st.control_mode == "follower" and st.sysid == 3 and st.rates_hz["attitude"] == 10.0


# ---- the built-in defaults equal the inventory and the role --------------------------------------------------------------------------


def test_the_built_in_defaults_equal_the_inventory_and_the_role_defaults():
    inventory, role = _load(GROUP_VARS), _load(ROLE / "defaults/main.yml")
    st = settings.resolve({"SWARM_ENV_FILE": "/nonexistent", "FC_ENV_FILE": "/nonexistent"})
    assert st.control_mode == inventory["fc_control_mode"]
    assert (st.max_speed_mps, st.max_climb_mps, st.max_alt_m, st.max_yaw_rate_dps) == (
        inventory["fc_max_speed_mps"], inventory["fc_max_climb_mps"], inventory["fc_max_alt_m"], inventory["fc_max_yaw_rate_dps"])
    assert dict(st.rates_hz) == {topic: float(rate) for topic, rate in inventory["fc_telemetry_rates_hz"].items()}
    assert st.heartbeat_timeout_s == role["fc_control_heartbeat_timeout_s"]
    assert st.ekf_rate_hz == role["fc_control_ekf_rate_hz"]
    assert st.flow_min_quality == role["fc_control_flow_min_quality"]
    assert (st.setpoint_timeout_s, st.setpoint_rate_hz, st.lease_ttl_default_s, st.alt_kp, st.gripper_ack_timeout_s) == (
        role["fc_control_setpoint_timeout_s"], role["fc_control_setpoint_rate_hz"], role["fc_control_lease_ttl_default_s"],
        role["fc_control_alt_kp"], role["fc_control_gripper_ack_timeout_s"])
    assert list(role["fc_control_rate_topics"]) == list(settings.RATE_TOPICS) and set(inventory["fc_telemetry_rates_hz"]) == set(settings.RATE_TOPICS)
    assert role["fc_control_modes"] == list(settings.CONTROL_MODES) and role["fc_control_rate_max_hz"] == settings.RATE_MAX_HZ
    # the contract defaults of §4.1
    assert inventory["fc_telemetry_rates_hz"] == {"status": 2, "attitude": 10, "local_position": 10, "lidar_altitude": 10, "flow": 5,
                                                  "battery": 1, "gps": 1}
    assert st.port == 14551 and [e["port"] for e in inventory["mavlink_router_endpoints"] if e["name"] == "swarm"] == [14551]


# ---- the checks --------------------------------------------------------------------------------------------------------------------------


CHECKS = ["Check the control mode", "Check the flight limits and timeouts", "Check the EKF rate and flow quality",
          "Check the setpoint, lease and gripper knobs", "Check the altitude gain", "Check the telemetry rates"]


def _checks(tmp_path, variables, expect_ok=True):
    return _ansible(tmp_path, [_task(n) for n in CHECKS], variables, files=DEFAULT_FILES, expect_ok=expect_ok)


def test_the_inventory_values_pass_the_checks(tmp_path):
    assert _recap(_checks(tmp_path, {}))["failed"] == 0


@pytest.mark.parametrize("variables,message", [
    ({"fc_control_mode": "auto"}, "fc_control_mode must be one of pilot, follower"),
    ({"fc_control_mode": ""}, "fc_control_mode must be one of"),
    ({"fc_max_speed_mps": 0}, "fc_max_speed_mps must be a number > 0"),
    ({"fc_max_climb_mps": -0.3}, "fc_max_climb_mps must be a number > 0"),
    ({"fc_max_alt_m": "1.5m"}, "fc_max_alt_m must be a number > 0"),
    ({"fc_max_yaw_rate_dps": None}, "fc_max_yaw_rate_dps must be a number > 0"),
    ({"fc_control_heartbeat_timeout_s": 0}, "fc_control_heartbeat_timeout_s must be a number > 0"),
    ({"fc_telemetry_rates_hz": {"status": 2, "attitude": 10}}, "needs exactly the topics"),
    ({"fc_telemetry_rates_hz": {"status": 2, "attitude": 10, "local_position": 10, "lidar_altitude": 10, "flow": 5, "battery": 1,
                                "gps": 1, "event": 1}}, "needs exactly the topics"),
    ({"fc_telemetry_rates_hz": {"status": 0, "attitude": 10, "local_position": 10, "lidar_altitude": 10, "flow": 5, "battery": 1, "gps": 1}},
     "status above 0"),
    ({"fc_telemetry_rates_hz": {"status": 2, "attitude": 500, "local_position": 10, "lidar_altitude": 10, "flow": 5, "battery": 1, "gps": 1}},
     "from 0 (off) to 50 Hz"),
    ({"fc_telemetry_rates_hz": {"status": 2, "attitude": -1, "local_position": 10, "lidar_altitude": 10, "flow": 5, "battery": 1, "gps": 1}},
     "from 0 (off) to 50 Hz"),
    ({"fc_telemetry_rates_hz": {"status": 2, "attitude": "fast", "local_position": 10, "lidar_altitude": 10, "flow": 5, "battery": 1, "gps": 1}},
     "needs exactly the topics"),
])
def test_a_bad_value_fails_the_checks_with_a_message(tmp_path, variables, message):
    result = _checks(tmp_path, variables, expect_ok=False)
    assert result.returncode != 0 and message in result.stdout.replace("\n", " ")


@pytest.mark.parametrize("variables,message", [
    ({"fc_control_setpoint_timeout_s": 0.19}, "fc_control_setpoint_timeout_s must be a number in 0.2..1.0"),
    ({"fc_control_setpoint_timeout_s": 1.01}, "fc_control_setpoint_timeout_s must be a number in 0.2..1.0"),
    ({"fc_control_setpoint_rate_hz": 1}, "fc_control_setpoint_rate_hz must be a number in 2..50"),
    ({"fc_control_setpoint_rate_hz": 51}, "fc_control_setpoint_rate_hz must be a number in 2..50"),
    ({"fc_control_lease_ttl_default_s": 0.19}, "fc_control_lease_ttl_default_s must be a number in 0.2..2.0"),
    ({"fc_control_lease_ttl_default_s": 2.01}, "fc_control_lease_ttl_default_s must be a number in 0.2..2.0"),
    ({"fc_control_gripper_ack_timeout_s": 0.05}, "fc_control_gripper_ack_timeout_s must be a number in 0.1..2.0"),
    ({"fc_control_gripper_ack_timeout_s": 2.5}, "fc_control_gripper_ack_timeout_s must be a number in 0.1..2.0"),
    ({"fc_control_setpoint_rate_hz": True}, "fc_control_setpoint_rate_hz must be a number"),
    ({"fc_control_lease_ttl_default_s": "1s"}, "fc_control_lease_ttl_default_s must be a number"),
    ({"fc_control_setpoint_timeout_s": None}, "fc_control_setpoint_timeout_s must be a number"),
    ({"fc_control_alt_kp": 0}, "fc_control_alt_kp must be a number > 0 and <= 5"),
    ({"fc_control_alt_kp": -1}, "fc_control_alt_kp must be a number > 0 and <= 5"),
    ({"fc_control_alt_kp": 5.1}, "fc_control_alt_kp must be a number > 0 and <= 5"),
    ({"fc_control_alt_kp": True}, "fc_control_alt_kp must be a number > 0 and <= 5"),
])
def test_a_bad_d4_knob_fails_the_checks(tmp_path, variables, message):
    result = _checks(tmp_path, variables, expect_ok=False)
    assert result.returncode != 0 and message in result.stdout.replace("\n", " ")


@pytest.mark.parametrize("variables", [
    {"fc_control_setpoint_timeout_s": 0.2}, {"fc_control_setpoint_timeout_s": 1.0}, {"fc_control_setpoint_rate_hz": 2},
    {"fc_control_setpoint_rate_hz": 50}, {"fc_control_lease_ttl_default_s": 0.2}, {"fc_control_lease_ttl_default_s": 2.0},
    {"fc_control_gripper_ack_timeout_s": 0.1}, {"fc_control_gripper_ack_timeout_s": 2.0}, {"fc_control_alt_kp": 5},
    {"fc_control_alt_kp": 0.01},
])
def test_the_d4_knob_bounds_are_accepted(tmp_path, variables):
    assert _recap(_checks(tmp_path, variables))["failed"] == 0


@pytest.mark.parametrize("topic", ["status", "attitude"])
@pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
def test_boolean_telemetry_rates_fail_the_checks(tmp_path, topic, value):
    rates = {**_load(GROUP_VARS)["fc_telemetry_rates_hz"], topic: value}
    result = _checks(tmp_path, {"fc_telemetry_rates_hz": rates}, expect_ok=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "needs exactly the topics" in result.stdout.replace("\n", " ")
    recap = _recap(result)
    assert recap["failed"] == 1 and recap["changed"] == 0


def test_a_rate_of_0_is_allowed_for_every_topic_but_status(tmp_path):
    rates = {"status": 2, "attitude": 0, "local_position": 0, "lidar_altitude": 0, "flow": 0, "battery": 0, "gps": 0}
    assert _recap(_checks(tmp_path, {"fc_telemetry_rates_hz": rates}))["failed"] == 0


# ---- the whole role, run twice ---------------------------------------------------------------------------------------------------------


def _role_play(tmp_path, variables):
    """The real tasks of the role (checks + render) against a temp /etc/swarm, as a play with the handler."""
    tasks = [_task(n) for n in CHECKS + ["Render the swarm-fc settings"]]
    tasks[-1]["ansible.builtin.template"] = {**tasks[-1]["ansible.builtin.template"], "src": str(ROLE / "templates/fc.env.j2")}
    for key in ("owner", "group"):                     # the tests do not run as root
        tasks[-1]["ansible.builtin.template"].pop(key)
    play = [{"name": "case", "hosts": "localhost", "gather_facts": False,
             "vars_files": [str(f) for f in DEFAULT_FILES], "tasks": tasks,
             "handlers": [{"name": "Restart swarm-fc if it is active", "ansible.builtin.command": {"argv": ["true"]}, "changed_when": True}]}]
    (tmp_path / "role.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    (tmp_path / "role-vars.json").write_text(json.dumps(variables))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1", ANSIBLE_STDOUT_CALLBACK="default")
    return subprocess.run([str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / "role.yml"), "-e", f"@{tmp_path / 'role-vars.json'}"], cwd=ROOT, env=env, text=True,
                          capture_output=True, timeout=180)


def test_the_role_is_idempotent_and_restarts_swarm_fc_only_when_the_file_changed(tmp_path):
    variables = {"fc_control_env_path": str(tmp_path / "fc.env"), "swarm_etc": str(tmp_path), "swarm_venv": "/v", "swarm_app_dir": "/a"}
    first, second = _role_play(tmp_path, variables), _role_play(tmp_path, variables)
    assert first.returncode == 0 and second.returncode == 0, first.stdout + second.stdout
    assert "RUNNING HANDLER [Restart swarm-fc if it is active]" in first.stdout and _recap(first)["changed"] >= 2
    assert "RUNNING HANDLER" not in second.stdout and _recap(second)["changed"] == 0
    changed = _role_play(tmp_path, {**variables, "fc_max_climb_mps": 0.2})
    assert "RUNNING HANDLER [Restart swarm-fc if it is active]" in changed.stdout and "FC_MAX_CLIMB_MPS=0.2" in (tmp_path / "fc.env").read_text()


def test_the_handler_is_a_try_restart_of_the_unit():
    handler = _load(ROLE / "handlers/main.yml")[-1]
    assert handler["name"] == "Restart swarm-fc if it is active"
    assert handler["ansible.builtin.command"]["argv"] == ["systemctl", "try-restart", "{{ fc_control_service }}"]
    assert _load(ROLE / "defaults/main.yml")["fc_control_service"] == "swarm-fc.service"
    template = _task("Render the swarm-fc settings")
    assert template["notify"] == "Restart swarm-fc if it is active"
    assert template["ansible.builtin.template"]["mode"] == "0644" and template["ansible.builtin.template"]["owner"] == "root"


# ---- the units: only swarm-fc loads fc.env --------------------------------------------------------------------------------------------


def _render_units(tmp_path, swarm_services=None):
    tasks = [{"name": "Render the units", "ansible.builtin.template": {
        "src": str(SERVICES / "templates/swarm-service.j2"), "dest": f"{tmp_path}/{{{{ item.name }}}}.service", "mode": "0644"},
        "loop": "{{ swarm_services }}", "loop_control": {"label": "{{ item.name }}"}}]
    variables = {"swarm_target": "swarm.target", "swarm_etc": "/etc/swarm"}
    if swarm_services is not None:
        variables["swarm_services"] = swarm_services
    _ansible(tmp_path, tasks, variables, files=(SERVICES / "defaults/main.yml", GROUP_VARS))
    return {p.stem: p.read_text() for p in tmp_path.glob("swarm-*.service")}


def test_only_the_swarm_fc_unit_loads_fc_env(tmp_path):
    units = _render_units(tmp_path)
    assert set(units) == {"swarm-comm", "swarm-tof", "swarm-fc", "swarm-logic"}
    for name, text in units.items():
        lines = [line for line in text.splitlines() if line.startswith("EnvironmentFile")]
        expected = ["EnvironmentFile=/etc/swarm/drone.env"] + (["EnvironmentFile=-/etc/swarm/fc.env"] if name == "swarm-fc" else [])
        assert lines == expected, name
    fc = units["swarm-fc"]
    assert fc.index("EnvironmentFile=/etc/swarm/drone.env") < fc.index("EnvironmentFile=-/etc/swarm/fc.env") < fc.index("ExecStart=")
    assert "{#" not in fc and "#}" not in fc and "\n\n\n" not in fc


def test_a_unit_without_env_files_is_unchanged_by_the_feature(tmp_path):
    baseline = subprocess.run(["git", "show", "HEAD:roles/services/templates/swarm-service.j2"], cwd=ROOT, text=True, capture_output=True).stdout
    out_new = _render_units(tmp_path, [{"name": "swarm-x", "exec": "/bin/true"}])["swarm-x"]
    (tmp_path / "old").mkdir()
    old_template = tmp_path / "old.j2"
    old_template.write_text(baseline)
    task = {"name": "Render", "ansible.builtin.template": {"src": str(old_template), "dest": str(tmp_path / "old/swarm-x.service"), "mode": "0644"}}
    _ansible(tmp_path, [task], {"swarm_target": "swarm.target", "swarm_etc": "/etc/swarm", "item": {"name": "swarm-x", "exec": "/bin/true"}},
             name="old.yml", files=(SERVICES / "defaults/main.yml", GROUP_VARS))
    assert out_new == (tmp_path / "old/swarm-x.service").read_text()


@pytest.mark.parametrize("env_files", ["/etc/swarm/fc.env", ["relative.env"], ["/etc/swarm/a b.env"], [1], {"a": "/x"}, [""]])
def test_a_bad_env_files_value_is_rejected_by_the_services_role(tmp_path, env_files):
    item = {"name": "swarm-x", "exec": "/bin/true", "env_files": env_files}
    task = _task("Check the swarm_services items", role=SERVICES)
    task["loop"] = [item]
    result = _ansible(tmp_path, [task], {}, files=(SERVICES / "defaults/main.yml",), expect_ok=False)
    assert result.returncode != 0 and "`env_files` must be a list of absolute paths" in result.stdout.replace("\n", " ")


@pytest.mark.parametrize("env_files", [None, [], ["/etc/swarm/fc.env"], ["/etc/swarm/a.env", "/etc/swarm/b.env"]])
def test_a_good_env_files_value_passes_the_services_check(tmp_path, env_files):
    item = {"name": "swarm-x", "exec": "/bin/true"}
    if env_files is not None:
        item["env_files"] = env_files
    task = _task("Check the swarm_services items", role=SERVICES)
    task["loop"] = [item]
    _ansible(tmp_path, [task], {}, files=(SERVICES / "defaults/main.yml",))


def test_services_yaml_for_esp32ctl_is_unchanged_by_env_files():
    text = (SERVICES / "templates/services.yaml.j2").read_text()
    assert "env_files" not in text


# ---- verify decisions ---------------------------------------------------------------------------------------------------------------------


def _probe(rc=0, stdout="", stderr=""):
    return {"rc": rc, "stdout": stdout, "stderr": stderr, "stdout_lines": stdout.splitlines()}


def _snapshot(status=None, service=None):
    topics = {}
    if status is not None:
        topics["fc.status"] = status
    if service is not None:
        topics["fc.service"] = service
    return _probe(0, json.dumps({"topics": topics}, sort_keys=True))


def _verify_case(env=True, active="active", ping=None, snapshot=None):
    return {
        "fc_control_verify_env": {"stat": {"exists": env, "size": 411 if env else 0}},
        "fc_control_verify_unit": _probe(0, f"LoadState=loaded\nActiveState={active}\nNRestarts=1"),
        "fc_control_verify_ping": ping or _probe(0, '{"uptime_s": 12.5}'),
        "fc_control_verify_snapshot": snapshot or _snapshot({"connected": True, "mode": "STABILIZE", "armed": False, "control_mode": "pilot"},
                                                            {"state": "ok", "detail": "FC connected"}),
    }


def _verify(tmp_path, cases):
    """Run the `Derive` / `Record` part of verify.yml once per case (a fresh play each) and return the rows of each case."""
    tasks = _load(ROLE / "tasks/verify.yml")
    first = [t["name"] for t in tasks].index("Derive the swarm-fc facts")
    decisions = tasks[first:]
    plays = []
    for index, (_label, facts) in enumerate(cases):
        plays.append({"name": f"case {index}", "hosts": "localhost", "gather_facts": False,
                      "vars_files": [str(f) for f in DEFAULT_FILES], "vars": {**facts, "swarm_etc": "/etc/swarm", "swarm_venv": "/opt/swarm/venv",
                                                                             "swarm_app_dir": "/opt/swarm/app"},
                      "tasks": [{"name": "Start a fresh result list", "ansible.builtin.set_fact": {"verify_results": []}}]
                      + copy.deepcopy(decisions) + [{"name": "Dump", "ansible.builtin.copy": {
                          "dest": str(tmp_path / f"rows-{index}.json"), "mode": "0600", "content": "{{ verify_results | to_json }}"}}]})
    (tmp_path / "verify.yml").write_text(yaml.safe_dump(plays, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    result = subprocess.run([str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / "verify.yml")], cwd=ROOT, env=env,
                            text=True, capture_output=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    return [json.loads((tmp_path / f"rows-{i}.json").read_text()) for i in range(len(cases))]


def test_verify_decisions(tmp_path):
    ok = {"connected": True, "mode": "GUIDED", "armed": False, "control_mode": "pilot"}
    cases = [
        ("all fine", _verify_case()),
        ("FC not connected", _verify_case(snapshot=_snapshot({**ok, "connected": False}, {"state": "degraded", "detail": "waiting for the FC heartbeat (sysid 1)"}))),
        ("nothing published yet", _verify_case(snapshot=_snapshot())),
        ("service down", _verify_case(active="inactive", ping=_probe(2, "", "timeout: no reply from 'fc' within 2 s"),
                                      snapshot=_probe(2, "", "timeout: no reply from 'fc' within 2 s"))),
        ("settings missing", _verify_case(env=False)),
        ("service error", _verify_case(snapshot=_snapshot(ok, {"state": "error", "detail": "boom"}))),
        ("service starting", _verify_case(snapshot=_snapshot(ok, {"state": "starting", "detail": "x"}))),
    ]
    rows = _verify(tmp_path, cases)
    statuses = [[r["status"] for r in group] for group in rows]
    assert statuses == [
        ["PASS", "PASS", "PASS", "PASS", "PASS"],
        ["PASS", "PASS", "PASS", "WARN", "WARN"],
        ["PASS", "PASS", "PASS", "WARN", "WARN"],
        ["PASS", "FAIL", "FAIL", "FAIL", "FAIL"],
        ["FAIL", "PASS", "PASS", "PASS", "PASS"],
        ["PASS", "PASS", "PASS", "PASS", "FAIL"],
        ["PASS", "PASS", "PASS", "PASS", "WARN"],
    ]
    assert {r["role"] for group in rows for r in group} == {"fc_control"}
    checks = [r["check"] for r in rows[0]]
    assert checks == ["/etc/swarm/fc.env present", "swarm-fc.service active", "ping answers on the fc command channel",
                      "snapshot has fc.status with connected=true", "fc.service state is ok"]
    assert "uptime_s" in rows[0][2]["detail"] and "mode=STABILIZE" in rows[0][3]["detail"]
    assert "waiting for the FC heartbeat" in rows[1][4]["detail"] and "connected=false" in rows[1][3]["detail"]
    assert "no reply from 'fc'" in rows[3][2]["detail"] and "missing - run make setup" in rows[4][0]["detail"]


def test_verify_never_fails_the_play_and_runs_the_probes_read_only_and_unprivileged():
    for task in _load(ROLE / "tasks/verify.yml"):
        for module in ("ansible.builtin.command", "ansible.builtin.stat"):
            if module in task:
                assert task.get("check_mode") is False
        if "ansible.builtin.command" in task:
            assert task["changed_when"] is False and task["failed_when"] is False
            argv = task["ansible.builtin.command"]["argv"]
            if "bus_cmd" in " ".join(argv):
                assert task["become"] is False
                assert argv[4] in ("ping", "snapshot")                  # only the built-in read-only commands


# ---- the shared files --------------------------------------------------------------------------------------------------------------------


def test_the_role_is_wired_into_site_services_verify_and_the_inventory():
    inventory = _load(GROUP_VARS)
    assert inventory["features"]["fc_control"] is True
    assert inventory["fc_control_env_path"] == "{{ swarm_etc }}/fc.env"
    fc = [s for s in inventory["swarm_services"] if s["name"] == "swarm-fc"][0]
    assert fc["env_files"] == ["{{ fc_control_env_path }}"]
    assert [s["name"] for s in inventory["swarm_services"] if "env_files" in s] == ["swarm-fc"]

    for playbook, before in (("site.yml", "Apply role services"), ("playbooks/services.yml", "Apply role services")):
        tasks = _load(ROOT / playbook)[0]["tasks"]
        names = [t.get("name", "") for t in tasks]
        entry = tasks[names.index("Apply role fc_control")]
        assert entry["when"] == "features.fc_control | default(false)" and entry["tags"] == ["fc_control"]
        assert entry["ansible.builtin.import_role"] == {"name": "fc_control"}
        assert names.index("Apply role fc_control") < names.index(before), playbook
    site_names = [t.get("name", "") for t in _load(ROOT / "site.yml")[0]["tasks"]]
    assert site_names.index("Apply role app_deploy") < site_names.index("Apply role fc_control")

    verify = [t for t in _load(ROOT / "playbooks/services.yml")[0]["tasks"] if t.get("name") == "Run the fc_control checks"][0]
    assert verify["ansible.builtin.include_role"]["tasks_from"] == "verify" and verify["tags"] == ["fc_control"]
    registered = [r for r in _load(ROOT / "roles/verify/defaults/main.yml")["verify_roles"] if r["name"] == "fc_control"]
    assert registered == [{"name": "fc_control", "feature": "fc_control"}]
    for part in ("tasks/main.yml", "tasks/verify.yml", "defaults/main.yml", "meta/main.yml", "templates/fc.env.j2", "handlers/main.yml"):
        assert (ROLE / part).is_file(), part


def test_the_role_writes_nothing_but_fc_env_and_touches_no_boot_file_or_package():
    text = "\n".join(p.read_text() for p in ROLE.rglob("*.yml"))
    for forbidden in ("config.txt", "cmdline.txt", "apt:", "pip:", "break-system-packages", "ansible.builtin.shell", "rfkill"):
        assert forbidden not in text, forbidden
