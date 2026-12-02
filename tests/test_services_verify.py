"""Exercise the real Ansible verification task against systemd state fixtures."""

import copy
import itertools
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml


@pytest.mark.parametrize("autostart", [True, False])
def test_services_verify_state_matrix(tmp_path, autostart):
    root = Path(__file__).resolve().parents[1]
    tasks = yaml.safe_load((root / "roles/services/tasks/verify.yml").read_text())
    record = copy.deepcopy(next(task for task in tasks if task["name"] == "Record the service checks"))
    fixtures, expected = [], {}

    def case(active, unit, enabled, status, loaded="loaded"):
        name = f"swarm-case-{len(fixtures)}"
        fixtures.append({
            "item": {"name": name, "enabled": enabled},
            "stdout_lines": [
                f"LoadState={loaded}", f"ActiveState={active}",
                f"UnitFileState={unit}", "NRestarts=5",
            ],
        })
        expected[name] = status

    # Includes crash-loop activation, shutdown/reload transitions and non-disabled install states.
    active_states = ["inactive", "active", "activating", "deactivating", "reloading", "failed", "maintenance"]
    unit_states = ["disabled", "enabled", "enabled-runtime", "masked", "masked-runtime", "static", "indirect", "generated", "transient"]
    for active, unit in itertools.product(active_states, unit_states):
        case(active, unit, False, "PASS" if (active, unit) == ("inactive", "disabled") else "WARN")
    # Enabled-service behavior must remain independent of install state and preserve autostart semantics.
    for active, unit in itertools.product(["active", "inactive", "activating", "failed"], ["enabled", "enabled-runtime", "disabled"]):
        case(active, unit, True, "PASS" if active == "active" else ("FAIL" if autostart else "WARN"))
    for enabled in [True, False]:
        case("inactive", "disabled", enabled, "FAIL", loaded="not-found")
    case("active", "enabled", True, "PASS")
    del fixtures[-1]["item"]["enabled"]  # omitted enabled defaults to true

    playbook = [{
        "name": "Check service verification state matrix locally",
        "hosts": "localhost", "gather_facts": False,
        "vars": {
            "services_autostart": autostart,
            "services_verify_show": {"results": fixtures},
            "expected": expected,
        },
        "tasks": [record, {
            "name": "Require the expected status for every fixture",
            "ansible.builtin.assert": {
                "that": ["item.status == expected[item.check.split(' ')[0]]"],
                "fail_msg": "Unexpected service status: {{ item | to_json }}",
                "quiet": True,
            },
            "loop": "{{ verify_results }}",
            "loop_control": {"label": "{{ item.check }}"},
        }],
    }]
    path = tmp_path / "verify-state-matrix.yml"
    path.write_text(yaml.safe_dump(playbook, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    result = subprocess.run(
        [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local", str(path)],
        cwd=root, env=env, text=True, capture_output=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
