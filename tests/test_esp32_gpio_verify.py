"""track E: N12 - the `make verify` row that checks GPIO23/24 are released at rest (roles/esp32/tasks/verify_gpio.yml), run by Ansible on localhost.

`gpioinfo` is a stub script that prints a prepared libgpiod v2 listing, so no GPIO chip is needed.
"""

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN = str(pathlib.Path(sys.executable).parent)
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook", path=BIN) or shutil.which("ansible-playbook")

pytestmark = pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible is not installed (make deps)")

FREE = 'gpiochip0 23\t"GPIO23"\tinput\ngpiochip0 24\t"GPIO24"\tinput\n'
HELD = 'gpiochip0 23\t"GPIO23"\tinput\ngpiochip0 24\t"GPIO24"\tused\toutput\tconsumer="esp32ctl"\n'


def run_row(tmp_path, stdout, rc=0, method="bootloader"):
    stub = tmp_path / "gpioinfo"
    (tmp_path / "listing").write_text(stdout)
    stub.write_text(f"#!/bin/sh\necho \"$@\" > '{tmp_path / 'argv'}'\ncat '{tmp_path / 'listing'}'\nexit {rc}\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    playbook = [{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {"esp32_verify_gpioinfo_cmd": str(stub), "esp32_gpio_chip": "gpiochip0", "esp32_en_gpio": 23, "esp32_boot_gpio": 24,
                 "esp32_flash_method": method},
        "tasks": [
            {"ansible.builtin.import_tasks": str(ROOT / "roles/esp32/tasks/verify_gpio.yml")},
            {"ansible.builtin.copy": {"content": "{{ verify_results | to_json }}", "dest": str(tmp_path / "out.json")}},
        ],
    }]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(playbook))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "local"), ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"), ANSIBLE_NOCOLOR="1")
    done = subprocess.run([ANSIBLE_PLAYBOOK, "-i", "localhost,", str(tmp_path / "play.yml")], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads((tmp_path / "out.json").read_text())[0], (tmp_path / "argv").read_text().split()


def test_released_lines_pass_and_both_lines_are_asked_for(tmp_path):
    row, argv = run_row(tmp_path, FREE)
    assert row["status"] == "PASS" and row["role"] == "esp32" and "GPIO23 EN, GPIO24 IO0" in row["check"]
    assert argv == ["-c", "gpiochip0", "23", "24"]


def test_a_line_that_a_process_holds_fails(tmp_path):
    row, _ = run_row(tmp_path, HELD)
    assert row["status"] == "FAIL" and 'consumer="esp32ctl"' in row["detail"]


def test_uart_ota_only_looks_at_en(tmp_path):
    row, argv = run_row(tmp_path, 'gpiochip0 23\t"GPIO23"\tinput\n', method="uart_ota")
    assert row["status"] == "PASS" and argv == ["-c", "gpiochip0", "23"] and "IO0" not in row["check"]


def test_an_unusable_gpioinfo_is_a_warn_not_a_fail(tmp_path):
    row, _ = run_row(tmp_path, "", rc=1)
    assert row["status"] == "WARN" and "gpioinfo not usable" in row["detail"]
