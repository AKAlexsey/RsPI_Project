"""roles/esp32 (track E: N7): the mesh knobs reach esp32.env and swarm-comm's own settings loader (which reads that file itself).

The templates are rendered by Ansible itself (`ansible -m template` on localhost with the real inventory variables and role
defaults), as in tests/test_tof_role.py; the result goes through `swarm.comm.settings.load`, the code the service runs.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

from swarm.comm import settings

ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN = str(pathlib.Path(sys.executable).parent)
ANSIBLE = shutil.which("ansible", path=BIN) or shutil.which("ansible")
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook", path=BIN) or shutil.which("ansible-playbook")

pytestmark = pytest.mark.skipif(ANSIBLE is None or ANSIBLE_PLAYBOOK is None, reason="ansible is not installed (make deps)")


def variables(extra=None, *defaults):
    args = ["-e", f"@{ROOT / 'inventory/group_vars/drones/main.yml'}"]
    for path in defaults:
        args += ["-e", f"@{ROOT / path}"]
    args += ["-e", "swarm_user=test"]
    if extra:
        args += ["-e", json.dumps(extra)]
    return args


def run(command, tmp_path):
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "local"), ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"), ANSIBLE_NOCOLOR="1")
    return subprocess.run(command, capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False)  # cwd: no ansible.cfg of the repo


def render(tmp_path, template, extra=None, *defaults):
    dest = tmp_path / "rendered"
    command = [ANSIBLE, "-i", "localhost,", "localhost", "-c", "local", "-m", "ansible.builtin.template", "-a", f"src={ROOT / template} dest={dest}"]
    done = run(command + variables(extra, *defaults), tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    return dest.read_text()


def render_env(tmp_path, extra=None):
    return render(tmp_path, "roles/esp32/templates/esp32.env.j2", extra, "roles/esp32/defaults/main.yml")


def load_env(tmp_path, text):
    path = tmp_path / "esp32.env"
    path.write_text(text)
    return settings.load({"ESP32_ENV_FILE": str(path), "SWARM_ENV_FILE": str(tmp_path / "no-drone.env")})


def test_the_role_defaults_are_the_firmware_defaults_and_pass_the_service_loader(tmp_path):
    text = render_env(tmp_path)
    loaded = load_env(tmp_path, text)
    assert loaded.mesh == settings.MeshConfig() and loaded.problems == () and loaded.send_mesh_config
    assert loaded.baud == 115200  # the esp32ctl line next to them is still there
    assert "ESP32_FLASH_METHOD=uart_ota" in text and "ESP32_SERVICES_FILE=/etc/swarm/services.yaml" in text


def test_every_knob_of_the_inventory_reaches_the_service(tmp_path):
    knobs = {"esp32_mesh_channel": 6, "esp32_mesh_tx_power_dbm": 16, "esp32_mesh_state_hz": 8, "esp32_mesh_state_max_age_ms": 400,
             "esp32_mesh_peer_timeout_ms": 5000, "esp32_mesh_announce_ms": 1500}  # fmt: skip
    loaded = load_env(tmp_path, render_env(tmp_path, knobs))
    assert loaded.mesh.as_fields() == {"channel": 6, "tx_power_dbm": 16, "state_hz": 8, "state_max_age_ms": 400, "peer_timeout_ms": 5000, "announce_ms": 1500}


def test_the_ranges_of_the_role_are_the_ranges_of_the_service():
    defaults = yaml.safe_load((ROOT / "roles/esp32/defaults/main.yml").read_text())
    assert {name: tuple(r) for name, r in defaults["esp32_mesh_ranges"].items()} == {name: r for _env, name, r in settings.MESH_KNOBS}
    for name, value in defaults.items():
        if name.startswith("esp32_mesh_") and name != "esp32_mesh_ranges":
            assert value == getattr(settings.MeshConfig(), name.removeprefix("esp32_mesh_"))  # the defaults agree with the built-in ones


def assert_tasks(tmp_path, extra):
    """Run the two `assert` tasks that open roles/esp32/tasks/main.yml with the role defaults and the inventory."""
    tasks = yaml.safe_load((ROOT / "roles/esp32/tasks/main.yml").read_text())
    checks = [t for t in tasks if "ansible.builtin.assert" in t]
    assert len(checks) == 2
    playbook = tmp_path / "check.yml"
    playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "connection": "local", "tasks": checks}]))
    return run([ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)] + variables(extra, "roles/esp32/defaults/main.yml"), tmp_path)


def test_the_role_accepts_the_defaults(tmp_path):
    done = assert_tasks(tmp_path, None)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("name,value", [("channel", 14), ("channel", 0), ("tx_power_dbm", 21), ("state_hz", 11), ("state_max_age_ms", 99),
                                        ("peer_timeout_ms", 10001), ("announce_ms", 100), ("channel", "1"), ("channel", True), ("state_hz", 2.5)])  # fmt: skip
def test_the_role_refuses_a_value_the_firmware_would_refuse(tmp_path, name, value):
    done = assert_tasks(tmp_path, {f"esp32_mesh_{name}": value})
    assert done.returncode != 0 and f"esp32_mesh_{name} must be an integer" in done.stdout + done.stderr


def test_the_role_refuses_a_peer_timeout_below_twice_the_announce_period(tmp_path):
    done = assert_tasks(tmp_path, {"esp32_mesh_peer_timeout_ms": 1500, "esp32_mesh_announce_ms": 1000})
    assert done.returncode != 0 and "2 x esp32_mesh_announce_ms" in done.stdout + done.stderr
    assert assert_tasks(tmp_path, {"esp32_mesh_peer_timeout_ms": 2000, "esp32_mesh_announce_ms": 1000}).returncode == 0


def test_swarm_comm_reads_the_file_the_role_renders_without_a_unit_change(tmp_path):
    """The unit only loads drone.env (a test of Track D pins that); the service parses esp32.env itself, at the path the role writes."""
    shown = run([ANSIBLE, "-i", "localhost,", "localhost", "-c", "local", "-m", "ansible.builtin.debug", "-a", "msg={{ esp32_env_path }}"]
                + variables(None, "roles/esp32/defaults/main.yml"), tmp_path)  # fmt: skip
    assert shown.returncode == 0, shown.stdout + shown.stderr
    assert json.loads(shown.stdout[shown.stdout.index("{"):])["msg"] == settings.DEFAULT_ESP32_ENV_FILE == "/etc/swarm/esp32.env"
    entries = yaml.safe_load((ROOT / "inventory/group_vars/drones/main.yml").read_text())["swarm_services"]
    comm = next(e for e in entries if e["name"] == "swarm-comm")
    assert comm["exec"].endswith("-m swarm.comm") and "env_files" not in comm


def test_the_deployed_file_list_matches_the_package():
    expected = yaml.safe_load((ROOT / "roles/app_deploy/defaults/main.yml").read_text())["app_deploy_expected_files"]
    for path in expected:
        assert (ROOT / "app" / path).is_file(), f"{path} is expected on the drone but is not in app/"
    assert "swarm/comm/__init__.py" in expected and "swarm/comm.py" not in expected and "scripts/esp32_mesh_peer.py" in expected
