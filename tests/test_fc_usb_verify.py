"""Exercise the real fc_usb verification tasks (the `Derive`/`Record` steps) against fixtures, and render the udev rule.

The probes (stat, slurp, systemctl) are replaced by their registered results, so the PASS/WARN/FAIL
decisions run unchanged without a drone.
"""

import base64
import copy
import os
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/fc_usb"
BLOCK = "[all]\n# BEGIN ANSIBLE MANAGED: fc_usb\n[all]\ndtoverlay=dwc2,dr_mode=host\n# END ANSIBLE MANAGED: fc_usb\n"
BLOCK_NO_HOST = BLOCK.replace(",dr_mode=host", "")
RULE = ('SUBSYSTEM=="tty", ATTRS{idVendor}=="1209", ATTRS{idProduct}=="5741", ENV{ID_USB_INTERFACE_NUM}=="00", '
        'SYMLINK+="fc", GROUP="dialout", MODE="0660"\n')
DRIVERS = ["dwc2", "dwc_otg"]


def _b64(text):
    return base64.b64encode(text.encode()).decode()


def _bound(*drivers):
    return {"results": [{"item": d, "stat": {"exists": d in drivers}} for d in DRIVERS]}


def _case(driver="dwc2", bound=("dwc2",), config=BLOCK, rule=RULE, units=("inactive",), device=False, require=False):
    return {
        "fc_usb_host_driver": driver,
        "fc_usb_verify_bound": _bound(*bound),
        "fc_usb_verify_config": {"content": _b64(config)},
        "fc_usb_verify_rule": {"content": _b64(rule)} if rule is not None else {"msg": "missing", "failed": True},
        "fc_usb_verify_units": {"stdout_lines": list(units)},
        "fc_usb_verify_device": {"stat": {"exists": device, "lnk_target": "ttyACM0"} if device else {"exists": False}},
        "fc_require": require,
    }


def _tasks():
    tasks = yaml.safe_load((ROLE / "tasks/verify.yml").read_text())
    return [copy.deepcopy(t) for t in tasks if t["name"].startswith(("Derive", "Record"))]


def _ansible(tmp_path, plays):
    path = tmp_path / "fc-usb.yml"
    path.write_text(yaml.safe_dump(plays, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    result = subprocess.run(
        [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local", str(path)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout and "unreachable=0" in result.stdout


def _run(tmp_path, cases):
    """Every case is its own play and asserts the recorded statuses (in the order of verify.yml)."""
    plays = []
    for name, variables, expected in cases:
        plays.append({
            "name": name, "hosts": "localhost", "gather_facts": False,
            "vars": {
                "fc_device_symlink": "/dev/fc", "fc_usb_vendor_id": "1209", "fc_usb_product_id": "5741",
            },
            # Role defaults first, then the case on top (set_fact outranks include_vars, as a real group_vars value would).
            # set_fact persists across plays on the same host: start every case from an empty table.
            "tasks": [
                {"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")},
                {"ansible.builtin.set_fact": {"verify_results": [], **variables}},
            ] + _tasks() + [{
                "name": "Require the expected rows",
                "ansible.builtin.assert": {
                    "that": ["verify_results | map(attribute='status') | list == " + repr(expected)],
                    "fail_msg": "Unexpected rows: {{ verify_results | to_json }}",
                    "quiet": True,
                },
            }],
        })
    _ansible(tmp_path, plays)


def test_verify_decisions(tmp_path):
    cases = [
        # driver, boot block, udev rule, units, /dev/fc
        ("dwc2 everything fine, FC unplugged", _case(), ["PASS", "PASS", "PASS", "PASS", "WARN"]),
        ("FC plugged in", _case(device=True), ["PASS", "PASS", "PASS", "PASS", "PASS"]),
        ("FC absent and required", _case(require=True), ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("dwc_otg still bound after switching to dwc2", _case(bound=("dwc_otg",)), ["FAIL", "PASS", "PASS", "PASS", "WARN"]),
        ("dwc2 without dr_mode=host is gadget mode", _case(config=BLOCK_NO_HOST), ["PASS", "FAIL", "PASS", "PASS", "WARN"]),
        ("dwc2 knob but no block", _case(config="[all]\n"), ["PASS", "FAIL", "PASS", "PASS", "WARN"]),
        ("dwc_otg knob, block gone, dwc_otg bound", _case(driver="dwc_otg", bound=("dwc_otg",), config="[all]\n"),
         ["PASS", "PASS", "PASS", "PASS", "WARN"]),
        ("dwc_otg knob but block left behind", _case(driver="dwc_otg", bound=("dwc_otg",)), ["PASS", "FAIL", "PASS", "PASS", "WARN"]),
        ("udev rule missing", _case(rule=None), ["PASS", "PASS", "FAIL", "PASS", "WARN"]),
        ("udev rule has the bootloader product id", _case(rule=RULE.replace("5741", "5740")), ["PASS", "PASS", "FAIL", "PASS", "WARN"]),
        ("ModemManager active", _case(units=("active",)), ["PASS", "PASS", "PASS", "FAIL", "WARN"]),
    ]
    _run(tmp_path, cases)


def test_udev_rule_renders_for_the_fc(tmp_path):
    out = tmp_path / "rule"
    play = [{
        "hosts": "localhost", "gather_facts": False,
        "vars_files": [str(ROLE / "defaults/main.yml")],
        "vars": {"fc_device_symlink": "/dev/fc", "fc_usb_vendor_id": "1209", "fc_usb_product_id": "5741"},
        "tasks": [{"ansible.builtin.template": {"src": str(ROLE / "templates/90-swarm-fc.rules.j2"), "dest": str(out), "mode": "0644"}}],
    }]
    _ansible(tmp_path, play)
    rules = [line for line in out.read_text().splitlines() if line and not line.startswith("#")]
    assert rules == [RULE.strip()]
