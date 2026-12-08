"""track E: N12 - roles/esp32 for the bootloader method: the settings reach esp32.env and esp32ctl, and the flash command carries the id.

The flash task's `argv` expression is taken from roles/esp32/tasks/flash.yml and evaluated by Ansible with prepared variables.
"""

import json
import pathlib

import yaml
from test_comm_role import ANSIBLE_PLAYBOOK, pytestmark, render_env, run  # noqa: F401 (pytestmark skips without ansible)

from swarm.esp32 import settings

ROOT = pathlib.Path(__file__).resolve().parent.parent


def flash_argv(tmp_path, method, force=False):
    tasks = yaml.safe_load((ROOT / "roles/esp32/tasks/flash.yml").read_text())
    task = next(t for t in tasks if t.get("register") == "esp32_flash")
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": {"esp32_wrapper_path": "/usr/local/bin/esp32ctl", "esp32_state_dir": "/var/lib/swarm/esp32", "esp32_flash_method": method,
                      "esp32_force_flash": force, "drone_id": "DRONE_1",
                      "esp32_artifact_by_method": {"uart_ota": "/x/firmware.bin", "bootloader": "/x/firmware-merged.bin"}},
             "tasks": [{"ansible.builtin.copy": {"content": "{{ (" + task["ansible.builtin.command"]["argv"].strip().removeprefix("{{").removesuffix("}}") + ") | to_json }}", "dest": str(tmp_path / "argv.json")}}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    done = run([ANSIBLE_PLAYBOOK, "-i", "localhost,", str(tmp_path / "play.yml")], tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads((tmp_path / "argv.json").read_text())


def test_the_bootloader_method_is_implemented_and_uses_the_merged_image():
    defaults = yaml.safe_load((ROOT / "roles/esp32/defaults/main.yml").read_text())
    assert defaults["esp32_implemented_methods"] == ["uart_ota", "bootloader"]
    assert defaults["esp32_artifact_by_method"]["bootloader"] == "{{ esp32_merged_firmware_local }}"


def test_bootloader_flash_command_stores_the_drone_id_and_names_the_merged_image(tmp_path):
    assert flash_argv(tmp_path, "bootloader") == ["/usr/local/bin/esp32ctl", "flash", "/var/lib/swarm/esp32/firmware-merged.bin", "--json",
                                                  "--set-id", "DRONE_1"]
    assert flash_argv(tmp_path, "bootloader", force=True)[-3:] == ["--force", "--set-id", "DRONE_1"]


def test_uart_ota_flash_command_is_unchanged(tmp_path):
    assert flash_argv(tmp_path, "uart_ota") == ["/usr/local/bin/esp32ctl", "flash", "/var/lib/swarm/esp32/firmware.bin", "--json"]
    assert flash_argv(tmp_path, "uart_ota", force=True)[-1] == "--force"


def test_the_flash_baud_reaches_esp32_env_and_the_cli_settings(tmp_path):
    text = render_env(tmp_path, {"esp32_flash_method": "bootloader", "esp32_flash_baud": 230400})
    assert "ESP32_FLASH_BAUD=230400" in text and "ESP32_FLASH_METHOD=bootloader" in text and "ESP32_BOOT_GPIO=24" in text
    env = tmp_path / "esp32.env"
    env.write_text(text)
    st = settings.resolve({}, {"ESP32_ENV_FILE": str(env), "SWARM_ENV_FILE": str(tmp_path / "none")})
    assert (st.method, st.flash_baud, st.boot_line, st.en_line) == ("bootloader", 230400, 24, 23)
