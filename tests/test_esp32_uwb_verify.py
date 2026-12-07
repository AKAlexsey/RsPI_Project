"""track E: U5 - the three UWB rows of `make verify` (roles/esp32/tasks/verify_uwb.yml), run by Ansible itself on localhost.

The facts the rest of verify.yml prepares (the bus snapshot, the link) are set by hand and the `uwb_ranges.py --json` call is a stub
that prints a prepared object, so every combination of firmware / module / require can be checked without a drone.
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

NO_UWB = {"caps": ["ota", "mesh"], "status": {"tx_ok": 0}}  # today's firmware: no cap, no status.uwb
RANGE = {"peer": "DRONE_2", "distance_m": 2.5, "quality": 90, "age_ms": 40, "stale": False}


def run_rows(tmp_path, caps, uwb, listen, *, require=None, link_up=True, snapshot_ok=True):
    """The `verify_results` rows of the UWB tasks. `listen` is what `uwb_ranges.py --json` would print (None: not run, rc 1)."""
    status = {"tx_ok": 0, **({"uwb": uwb} if uwb is not None else {})}
    snapshot = {"topics": {"esp32.link": {"connected": link_up, "caps": caps}, "esp32.status": status}}
    stub = tmp_path / "python-stub"
    stub.write_text(f"#!/bin/sh\ncat '{tmp_path / 'listen.json'}'\n" if listen is not None else "#!/bin/sh\nexit 1\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "listen.json").write_text(json.dumps(listen))
    defaults = yaml.safe_load((ROOT / "roles/esp32/defaults/main.yml").read_text())
    playbook = [{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {
            "esp32_uwb_require": defaults["esp32_uwb_require"] if require is None else require,
            "esp32_uwb_verify_listen_s": 3, "esp32_verify_python": str(stub), "esp32_verify_uwb_script": "uwb_ranges.py",
            "esp32_verify_link": snapshot["topics"]["esp32.link"] if snapshot_ok else {}, "esp32_verify_link_up": link_up,
            "esp32_verify_snapshot": {"rc": 0 if snapshot_ok else 1, "stdout": json.dumps(snapshot) if snapshot_ok else ""},
        },
        "tasks": [
            {"ansible.builtin.import_tasks": str(ROOT / "roles/esp32/tasks/verify_uwb.yml")},
            {"ansible.builtin.copy": {"content": "{{ verify_results | to_json }}", "dest": str(tmp_path / "out.json")}},
        ],
    }]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(playbook))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "local"), ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"), ANSIBLE_NOCOLOR="1")
    done = subprocess.run([ANSIBLE_PLAYBOOK, "-i", "localhost,", str(tmp_path / "play.yml")], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads((tmp_path / "out.json").read_text())


def statuses(rows):
    return [r["status"] for r in rows]


def test_todays_firmware_gives_three_warn_rows_and_no_fail(tmp_path):
    rows = run_rows(tmp_path, ["ota", "mesh"], None, None)
    assert statuses(rows) == ["WARN", "WARN", "WARN"] and all(r["role"] == "esp32" for r in rows)
    assert [r["check"] for r in rows] == ["UWB module present", "UWB state ready or ranging", "UWB ranges to a peer"]
    assert "no uwb capability" in rows[0]["detail"] and "no uwb object" in rows[1]["detail"] and "no UWB peer" in rows[2]["detail"]


def test_the_same_firmware_with_uwb_required_fails_the_first_two_rows_only(tmp_path):
    rows = run_rows(tmp_path, ["ota", "mesh"], None, None, require=True)
    assert statuses(rows) == ["FAIL", "FAIL", "WARN"]  # a lone drone has no peer: that row is always at most a WARN


def test_a_working_module_with_a_fresh_range_passes_everything(tmp_path):
    uwb = {"state": "ranging", "dev_id": "0xDECA0302", "participants": 3}
    rows = run_rows(tmp_path, ["ota", "mesh", "uwb"], uwb, {"ranges": [RANGE, {**RANGE, "distance_m": 1.25}]}, require=True)
    assert statuses(rows) == ["PASS", "PASS", "PASS"]
    assert "2 fresh range(s), nearest 1.25 m" in rows[2]["detail"]


def test_a_module_that_is_ready_but_alone_warns_on_the_ranging_row_even_when_required(tmp_path):
    uwb = {"state": "ready", "participants": 1}
    for require in (False, True):
        rows = run_rows(tmp_path, ["ota", "mesh", "uwb"], uwb, {"ranges": []}, require=require)
        assert statuses(rows) == ["PASS", "PASS", "WARN"] and "no UWB peer" in rows[2]["detail"]


def test_peers_but_no_fresh_range_is_a_miss(tmp_path):
    uwb = {"state": "ranging", "participants": 3}
    stale = {"ranges": [{**RANGE, "stale": True}]}
    assert statuses(run_rows(tmp_path, ["ota", "mesh", "uwb"], uwb, stale)) == ["PASS", "PASS", "WARN"]
    rows = run_rows(tmp_path, ["ota", "mesh", "uwb"], uwb, stale, require=True)
    assert statuses(rows) == ["PASS", "PASS", "FAIL"] and "no fresh range within 3 s" in rows[2]["detail"]


@pytest.mark.parametrize("state,present,working", [("absent", "WARN", "WARN"), ("init", "PASS", "WARN"), ("error", "PASS", "WARN")])
def test_the_module_states_that_are_not_ready_are_misses(tmp_path, state, present, working):
    rows = run_rows(tmp_path, ["ota", "mesh", "uwb"], {"state": state, "participants": 0}, {"ranges": []})
    assert statuses(rows)[:2] == [present, working]
    strict = run_rows(tmp_path, ["ota", "mesh", "uwb"], {"state": state, "participants": 0}, {"ranges": []}, require=True)
    assert statuses(strict)[:2] == [("FAIL" if present == "WARN" else "PASS"), "FAIL"]


def test_no_link_on_the_bus_is_a_miss_with_its_own_wording(tmp_path):
    rows = run_rows(tmp_path, [], None, None, link_up=False, snapshot_ok=False)
    assert statuses(rows) == ["WARN", "WARN", "WARN"] and "no esp32.link on the bus" in rows[0]["detail"]
