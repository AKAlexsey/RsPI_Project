"""roles/tof: the rendered /etc/swarm/tof.yaml passes the service's own validator (plan N4 §4).

The template is rendered by Ansible itself (`ansible -m template` on localhost, with the real inventory variables and
role defaults), so the filters, the variable nesting and the whitespace handling are the ones of a real run.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from swarm.tof import config as cfg

ROOT = pathlib.Path(__file__).resolve().parent.parent
ANSIBLE = shutil.which("ansible", path=str(pathlib.Path(sys.executable).parent)) or shutil.which("ansible")

pytestmark = pytest.mark.skipif(ANSIBLE is None, reason="ansible is not installed (make deps)")


def render(tmp_path, extra=None):
    dest = tmp_path / "tof.yaml"
    command = [
        ANSIBLE, "-i", "localhost,", "localhost", "-c", "local", "-m", "ansible.builtin.template",
        "-a", f"src={ROOT / 'roles/tof/templates/tof.yaml.j2'} dest={dest}",
        "-e", f"@{ROOT / 'inventory/group_vars/drones/main.yml'}", "-e", f"@{ROOT / 'roles/tof/defaults/main.yml'}",
        "-e", "swarm_user=test",
    ]  # fmt: skip
    if extra:
        command += ["-e", json.dumps(extra)]
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "local"), ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"))
    done = subprocess.run(command, capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False)  # cwd: no ansible.cfg of the repo
    assert done.returncode == 0, done.stdout + done.stderr
    return dest.read_text()


def test_inventory_defaults_render_a_valid_config_with_six_sensors_and_bottom_disabled(tmp_path):
    config = cfg.parse(render(tmp_path))
    assert [s.name for s in config.sensors] == ["front", "right", "rear", "left", "top", "bottom"]
    assert [s.name for s in config.enabled_sensors] == ["front", "right", "rear", "left", "top"]
    front = config.sensors[0]
    assert (front.res, front.hz, front.fov_deg, front.max_range_m) == (4, 15, (60.0, 60.0), 4.0)
    assert (config.i2c_bus, config.mux_addr) == (1, 0x70)
    assert config.sensors[4].pitch_deg == 90 and config.sensors[5].channel == 5 and not config.sensors[5].enabled


def test_a_sensor_overrides_the_defaults_and_a_typo_key_reaches_the_validator(tmp_path):
    sensor = {"name": "front", "channel": 0, "enabled": True, "pos_m": [0, 0, 0], "yaw_deg": 0, "pitch_deg": 0, "roll_deg": 0, "res": 8, "hz": 10}
    config = cfg.parse(render(tmp_path, {"tof_sensors": [sensor]}))
    assert (config.sensors[0].res, config.sensors[0].hz) == (8, 10)
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.parse(render(tmp_path, {"tof_sensors": [dict(sensor, max_rnage_m=3.0)]}))
    assert any("max_rnage_m" in p for p in exc.value.problems)
