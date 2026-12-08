"""D3 review regressions: configuration boundaries, message bursts and first install."""

import copy
import math

import pytest
import yaml
from fake_fc_stream import make_settings
from test_fc_service import rig_with
from test_fc_control_role import ROLE, DEFAULT_FILES, _ansible, _recap

from swarm.fc.settings import SettingsError
from swarm.fc.service import MAX_BATCH


@pytest.mark.parametrize("name", ["FC_MAX_SPEED_MPS", "FC_MAX_CLIMB_MPS", "FC_MAX_ALT_M", "FC_MAX_YAW_RATE_DPS",
                                  "FC_HEARTBEAT_TIMEOUT_S", "FC_EKF_RATE_HZ"])
@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_nonfinite_scalar_settings_are_rejected(name, value):
    with pytest.raises(SettingsError):
        make_settings(**{name: value})


@pytest.mark.parametrize("value", ["-1", "256"])
def test_flow_quality_threshold_has_a_byte_range(value):
    with pytest.raises(SettingsError):
        make_settings(FC_FLOW_MIN_QUALITY=value)


def test_a_burst_does_not_drop_the_message_after_the_batch_limit():
    rig = rig_with()
    rig.run(2)
    rig.pub.clear()
    rig.sim.queue.clear()
    for i in range(MAX_BATCH + 1):
        rig.sim.statustext(f"burst {i}", 6)
    rig.service.step()
    rig.service.step()
    assert rig.pub.count("fc.event") == MAX_BATCH + 1


def test_invalid_position_numbers_never_claim_a_valid_estimate():
    rig = rig_with(ekf_flags=8 | 32, position=(math.nan, 0, -0.5))
    rig.run(2)
    assert rig.pub.last("fc.local_position")["valid"] is False


@pytest.mark.parametrize("state,expected_changes", [("active", 1), ("inactive", 0), ("missing", 0)])
def test_real_restart_handler_handles_active_inactive_and_uninstalled_units(tmp_path, state, expected_changes):
    fake = tmp_path / "systemctl"
    log = tmp_path / "calls"
    fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$1\" >> '" + str(log) + "'\n"
                    + ("exit 0\n" if state == "active" else
                       "[ \"$1\" = is-active ] && exit 3\n" + ("exit 5\n" if state == "missing" else "exit 0\n")))
    fake.chmod(0o755)
    tasks = copy.deepcopy(yaml.safe_load((ROLE / "handlers/main.yml").read_text()))
    for task in tasks:
        task.pop("listen", None)
        task["ansible.builtin.command"]["argv"][0] = str(fake)
    result = _ansible(tmp_path, tasks, files=DEFAULT_FILES)
    assert _recap(result)["changed"] == expected_changes
    assert log.read_text().splitlines() == (["is-active", "try-restart"] if state == "active" else ["is-active"])


@pytest.mark.parametrize("snapshot", [
    {"rc": 0, "stdout": "{bad json", "stderr": ""},
    {"rc": 2, "stdout": "", "stderr": "snapshot timeout"},
    {"rc": 0, "stdout": '{"topics": []}', "stderr": ""},
    {"rc": 0, "stdout": '{"topics": {"fc.status": []}}', "stderr": ""},
])
def test_invalid_snapshot_records_failure_without_aborting_verify(tmp_path, snapshot):
    from test_fc_control_role import _verify, _verify_case
    rows = _verify(tmp_path, [("invalid snapshot", _verify_case(snapshot=snapshot))])[0]
    assert rows[6]["status"] == "FAIL" and rows[7]["status"] == "FAIL"


@pytest.mark.parametrize("variables", [
    {"fc_max_alt_m": True}, {"fc_max_alt_m": float("inf")},
    {"fc_control_ekf_rate_hz": 51}, {"fc_control_flow_min_quality": 256},
    {"fc_control_flow_min_quality": -1}, {"fc_control_flow_min_quality": True},
])
def test_role_rejects_invalid_numeric_configuration(tmp_path, variables):
    from test_fc_control_role import _checks
    result = _checks(tmp_path, variables, expect_ok=False)
    assert result.returncode != 0


def test_restart_handler_is_safe_when_check_mode_skips_the_probe(tmp_path):
    tasks = copy.deepcopy(yaml.safe_load((ROLE / "handlers/main.yml").read_text()))
    for task in tasks:
        task.pop("listen", None)
        task["check_mode"] = True
    result = _ansible(tmp_path, tasks, files=DEFAULT_FILES)
    assert _recap(result)["changed"] == 0
