"""Exercise the real verify role task files (select, evaluate, summary) on localhost with fixtures.

Pure logic cases (registry selection, probe evaluation, summary table) are batched into ONE ansible-playbook run whose
results are written to JSON; the exit-code behaviour is checked with a few real runs, because the return code is the contract.
"""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = str(Path(sys.executable).with_name("ansible-playbook"))
ROLE = ROOT / "roles/verify"


def run_playbook(tmp_path, name, plays, *args):
    path = tmp_path / f"{name}.yml"
    path.write_text(yaml.safe_dump(plays, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    return subprocess.run(
        [ANSIBLE, "-i", "localhost,", "-c", "local", str(path), *args],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=90,
    )


def role_task(tasks_from, **extra):
    task = {"name": f"verify {tasks_from}", "ansible.builtin.include_role": {"name": "verify", "tasks_from": tasks_from}}
    task.update(extra)
    return task


def b64(text):
    return base64.b64encode(text.encode()).decode()


def r(role, check, status, detail="d"):
    return {"role": role, "check": check, "status": status, "detail": detail}


# ---- summary cases: (results, skipped). Check mode cannot be switched per task (ansible_check_mode is a play-level magic
# variable), so it is covered by the real `--check` run in test_exit_code. ----
PASS3 = [r("common", "DRONE_ID matches", "PASS"), r("i2c", "bus present", "PASS"), r("services", "swarm-tof active", "PASS")]
FAIL_TOF = r("services", "swarm-tof active", "FAIL", "state=inactive NRestarts=0")
SUMMARY_CASES = {
    "all_pass": (PASS3, []),
    "pass_warn": (PASS3 + [r("i2c", "line 6", "WARN", "outside the managed block")], []),
    "one_fail": (PASS3[:2] + [FAIL_TOF], []),
    "two_fail": ([r("common", "DRONE_ID", "FAIL"), r("i2c", "bus", "PASS"), FAIL_TOF], []),
    "skip_present": (PASS3, ["fc_usb", "mavlink_router", "wifi_guard"]),
    "skip_absent": (PASS3, []),
    "bad_status": (PASS3 + [r("fc_usb", "heartbeat", "OK", "fine")], []),
    "bad_status_empty": (PASS3 + [r("fc_usb", "heartbeat", "")], []),
    "bad_shape": (PASS3 + [{"role": "esp32", "status": "PASS"}, "just a string"], []),
    "empty": ([], []),
    # registry order must be kept (FAIL first and last, PASS in between), long check names must not break the columns
    "order_alignment": (
        [r("common", "first", "FAIL"), r("boot_config", "a rather long check name for alignment", "PASS"), r("i2c", "z", "WARN"),
         r("services", "last", "FAIL")], []),
}


def summary_block(name, results, skipped):
    include = role_task("summary")
    record = {"cases": "{{ cases | combine({'%s': {'failed': %s, 'msg': %s, 'table': verify_table | default([]),"
                      " 'fail_count': verify_fail_count | default(-1)}}) }}"}
    return {
        "name": f"case {name}",
        "block": [
            {"ansible.builtin.set_fact": {"verify_results": results, "verify_skipped": skipped}},
            include,
            {"ansible.builtin.set_fact": {"cases": record["cases"] % (name, "false", "''")}},
        ],
        "rescue": [{"ansible.builtin.set_fact": {"cases": record["cases"] % (name, "true", "ansible_failed_result.msg")}}],
    }


# ---- registry selection ----
SELECT_REGISTRY = [
    {"name": "common"},
    {"name": "boot_config", "feature": "flag_unset_in_features"},          # flag absent from features: disabled
    {"name": "services", "feature": "services"},                            # exists, flag on: run
    {"name": "i2c", "feature": "i2c"},                                      # exists, flag off: not run, not listed
    {"name": "no_such_role", "feature": "services"},                        # missing, flag on: skipped and listed
    {"name": "no_such_role_off", "feature": "i2c"},                         # missing, flag off: neither
    {"name": "no_such_role_nofeature"},                                     # missing, no flag: skipped and listed
    {"name": "esp32", "feature": "esp32"},                                  # exists, flag on: run (order is kept)
]
SELECT_FEATURES = {"services": True, "i2c": False, "esp32": True}

# ---- probe evaluation: (verify_df, verify_thermal, verify_throttled) ----
HEADER = "Filesystem     1024-blocks      Used Available Capacity Mounted on"


def df(used, avail, rc=0):
    return {"rc": rc, "stdout_lines": [HEADER, f"/dev/root 30000000 {used} {avail} 67% /"]}


OK_DF, OK_TEMP, OK_THR = df(20000000, 10000000), {"content": b64("52345\n")}, {"rc": 0, "stdout": "throttled=0x0\n"}
EVAL_CASES = {
    "all_ok": (OK_DF, OK_TEMP, OK_THR),
    "disk_warn": (df(26000000, 4000000), OK_TEMP, OK_THR),                  # 13.3 % free
    "disk_warn_boundary": (df(85, 15), OK_TEMP, OK_THR),                    # exactly 15 %
    "disk_rounding_edge": (df(84960, 15040), OK_TEMP, OK_THR),              # 15.04 % free rounds to 15.0 but is above the bar
    "disk_fail": (df(97000000, 3000000), OK_TEMP, OK_THR),                  # 3 % free
    "disk_fail_boundary": (df(95, 5), OK_TEMP, OK_THR),                     # exactly 5 %
    "disk_unreadable": ({"rc": 1, "stdout_lines": []}, OK_TEMP, OK_THR),
    "temp_ok_edge": (OK_DF, {"content": b64("74999\n")}, OK_THR),
    "temp_warn": (OK_DF, {"content": b64("75000\n")}, OK_THR),
    "temp_fail": (OK_DF, {"content": b64("82000\n")}, OK_THR),
    "temp_missing": (OK_DF, {"failed": False, "msg": "file not found: /sys/class/thermal/thermal_zone0/temp"}, OK_THR),
    "temp_garbage": (OK_DF, {"content": b64("n/a")}, OK_THR),
    "thr_flags": (OK_DF, OK_TEMP, {"rc": 0, "stdout": "throttled=0x50005\n"}),
    "thr_unknown_bit": (OK_DF, OK_TEMP, {"rc": 0, "stdout": "throttled=0x100001\n"}),
    "thr_no_vcgencmd": (OK_DF, OK_TEMP, {"rc": 2, "msg": "[Errno 2] No such file or directory: b'vcgencmd'"}),
    "thr_garbage": (OK_DF, OK_TEMP, {"rc": 0, "stdout": "error=1\n"}),
}


def eval_block(name, probes):
    verify_df, verify_thermal, verify_throttled = probes
    include = role_task("evaluate", vars={"verify_df": verify_df, "verify_thermal": verify_thermal, "verify_throttled": verify_throttled})
    return [
        {"ansible.builtin.set_fact": {"verify_results": []}},
        include,
        {"ansible.builtin.set_fact": {"cases": "{{ cases | combine({'eval_%s': verify_results}) }}" % name}},
    ]


@pytest.fixture(scope="module")
def logic(tmp_path_factory):
    """Run every pure-logic case in one ansible-playbook invocation and return {case name: result}."""
    tmp_path = tmp_path_factory.mktemp("verify_logic")
    out = tmp_path / "out.json"
    tasks = [{"ansible.builtin.set_fact": {"cases": {}}}]
    tasks += [summary_block(n, *c) for n, c in SUMMARY_CASES.items()]
    tasks += [
        role_task("select", vars={"verify_roles": SELECT_REGISTRY, "features": SELECT_FEATURES}),
        {"ansible.builtin.set_fact": {"cases": "{{ cases | combine({'select': {'selected': verify_selected, 'skipped': verify_skipped}}) }}"}},
    ]
    for name, probes in EVAL_CASES.items():
        tasks += eval_block(name, probes)
    tasks.append({"ansible.builtin.copy": {"content": "{{ cases | to_nice_json }}", "dest": str(out), "mode": "0600"}})
    result = run_playbook(tmp_path, "logic", [{"name": "verify logic", "hosts": "localhost", "gather_facts": False, "tasks": tasks}])
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(out.read_text())


# ---- summary ----
def count_line(table):
    return next(line for line in table if line.startswith("localhost: "))


def test_all_pass_counts_and_does_not_fail(logic):
    case = logic["all_pass"]
    assert case["failed"] is False
    assert count_line(case["table"]) == "localhost: 3 PASS, 0 WARN, 0 FAIL"


def test_warn_does_not_fail(logic):
    case = logic["pass_warn"]
    assert case["failed"] is False
    assert count_line(case["table"]) == "localhost: 3 PASS, 1 WARN, 0 FAIL"


def test_fail_fails_and_names_the_check(logic):
    case = logic["one_fail"]
    assert case["failed"] is True
    assert "services: swarm-tof active" in case["msg"]
    assert count_line(case["table"]) == "localhost: 2 PASS, 0 WARN, 1 FAIL"
    assert any(line.startswith("FAIL") and "swarm-tof active" in line and "NRestarts=0" in line for line in case["table"])


def test_every_failed_check_is_named(logic):
    msg = logic["two_fail"]["msg"]
    assert "common: DRONE_ID" in msg and "services: swarm-tof active" in msg
    assert "2 verify check(s) FAIL" in msg


def test_skip_line(logic):
    assert "not implemented yet: fc_usb, mavlink_router, wifi_guard" in logic["skip_present"]["table"]
    assert logic["skip_present"]["failed"] is False
    assert count_line(logic["skip_present"]["table"]) == "localhost: 3 PASS, 0 WARN, 0 FAIL"   # the skip list is not a WARN
    assert not any("not implemented" in line for line in logic["skip_absent"]["table"])


@pytest.mark.parametrize("case_name,detail", [
    ("bad_status", "bad status 'OK' from fc_usb"),
    ("bad_status_empty", "bad status '' from fc_usb"),
])
def test_bad_status_is_counted_as_fail(logic, case_name, detail):
    case = logic[case_name]
    assert case["failed"] is True
    assert count_line(case["table"]).endswith("3 PASS, 0 WARN, 1 FAIL")
    assert any(line.startswith("FAIL") and detail in line for line in case["table"])
    assert "fc_usb: heartbeat" in case["msg"]


def test_malformed_results_are_counted_as_fail(logic):
    case = logic["bad_shape"]
    assert case["failed"] is True
    assert count_line(case["table"]).endswith("3 PASS, 0 WARN, 2 FAIL")
    assert any("malformed result" in line and "just a string" in line for line in case["table"])


def test_empty_results_pass(logic):
    case = logic["empty"]
    assert case["failed"] is False
    assert count_line(case["table"]) == "localhost: 0 PASS, 0 WARN, 0 FAIL"


def test_registry_order_kept_and_columns_aligned(logic):
    table = logic["order_alignment"]["table"]
    rows = [line for line in table if line[:4] in ("PASS", "WARN", "FAIL")]
    assert [row.split(" | ")[1].strip() for row in rows] == ["common", "boot_config", "i2c", "services"]
    assert [row[:4] for row in rows] == ["FAIL", "PASS", "WARN", "FAIL"]       # not sorted by status
    bars = {tuple(i for i, ch in enumerate(line) if ch == "|") for line in table[:1] + rows}
    assert len(bars) == 1, table
    assert table[0].startswith("STATUS | role") and table[0].endswith("| detail")


# ---- registry selection ----
def test_registry_selection(logic):
    select = logic["select"]
    assert select["selected"] == ["common", "services", "esp32"]
    assert select["skipped"] == ["no_such_role", "no_such_role_nofeature"]


def test_default_registry_follows_spec_order():
    registry = yaml.safe_load((ROLE / "defaults/main.yml").read_text())["verify_roles"]
    assert [item["name"] for item in registry] == [
        "common", "boot_config", "uart_esp32", "i2c", "fc_usb", "servo_bench_pwm", "python_env", "mavlink_router",
        "app_deploy", "fc_params", "tof", "fc_control", "esp32", "services", "wifi_guard",  # track E: N4; track D: N2/N3
    ]
    assert [item["name"] for item in registry if "feature" not in item] == ["common", "boot_config"]


def test_registry_loop_does_not_clash_with_included_item_loops_and_keeps_tags():
    tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    include = next(t for t in tasks if "ansible.builtin.include_role" in t)
    assert include["loop_control"]["loop_var"] not in ("item", None)
    assert include["loop_control"].get("label")
    assert include["ansible.builtin.include_role"]["apply"]["tags"] == ["verify"]


# ---- probe evaluation ----
def evaluated(logic, name):
    disk, temp, throttle = logic[f"eval_{name}"]
    assert [x["role"] for x in (disk, temp, throttle)] == ["verify"] * 3
    return disk, temp, throttle


def test_probes_all_ok(logic):
    disk, temp, throttle = evaluated(logic, "all_ok")
    assert (disk["status"], temp["status"], throttle["status"]) == ("PASS", "PASS", "PASS")
    assert disk["check"] == "disk free on /" and "33.3%" in disk["detail"] and "9765 MB" in disk["detail"]
    assert "52.3 C" in temp["detail"]
    assert throttle["detail"].startswith("0x0")


@pytest.mark.parametrize("case_name,status", [
    ("disk_warn", "WARN"), ("disk_warn_boundary", "WARN"), ("disk_rounding_edge", "PASS"), ("disk_fail", "FAIL"), ("disk_fail_boundary", "FAIL"), ("disk_unreadable", "WARN"),
])
def test_disk_thresholds(logic, case_name, status):
    assert evaluated(logic, case_name)[0]["status"] == status


@pytest.mark.parametrize("case_name,status", [
    ("temp_ok_edge", "PASS"), ("temp_warn", "WARN"), ("temp_fail", "FAIL"), ("temp_missing", "WARN"), ("temp_garbage", "WARN"),
])
def test_temperature_thresholds(logic, case_name, status):
    temp = evaluated(logic, case_name)[1]
    assert temp["status"] == status
    if case_name in ("temp_missing", "temp_garbage"):
        assert "cannot read /sys/class/thermal/thermal_zone0/temp" in temp["detail"]


def test_throttle_flags_are_decoded_and_only_warn(logic):
    throttle = evaluated(logic, "thr_flags")[2]
    assert throttle["status"] == "WARN"
    assert throttle["detail"] == ("0x50005: under-voltage now, throttled now, under-voltage has occurred, throttling has occurred")
    unknown = evaluated(logic, "thr_unknown_bit")[2]
    assert unknown["status"] == "WARN" and "under-voltage now" in unknown["detail"] and "unknown bits 0x100000" in unknown["detail"]


@pytest.mark.parametrize("case_name", ["thr_no_vcgencmd", "thr_garbage"])
def test_missing_vcgencmd_is_a_warn_not_a_failure(logic, case_name):
    throttle = evaluated(logic, case_name)[2]
    assert throttle["status"] == "WARN"
    assert "no usable output from vcgencmd get_throttled" in throttle["detail"]


# ---- exit codes (real runs) ----
def summary_play(results, skipped=()):
    return [{
        "name": "verify summary", "hosts": "localhost", "gather_facts": False,
        "tasks": [{"ansible.builtin.set_fact": {"verify_results": results, "verify_skipped": list(skipped)}}, role_task("summary")],
    }]


@pytest.mark.parametrize("name,results,skipped,args,rc_ok,expect", [
    ("pass", PASS3, [], [], True, ["localhost: 3 PASS, 0 WARN, 0 FAIL"]),
    ("pass_warn_skip", PASS3 + [r("i2c", "line 6", "WARN")], ["fc_usb", "wifi_guard"], [], True,
     ["localhost: 3 PASS, 1 WARN, 0 FAIL", "not implemented yet: fc_usb, wifi_guard"]),
    ("fail", PASS3[:2] + [FAIL_TOF], [], [], False, ["services: swarm-tof active", "localhost: 2 PASS, 0 WARN, 1 FAIL"]),
    ("fail_check_mode", PASS3[:2] + [FAIL_TOF], [], ["--check"], True,
     ["localhost: 2 PASS, 0 WARN, 1 FAIL", "check mode: FAIL does not fail the play"]),
])
def test_exit_code(tmp_path, name, results, skipped, args, rc_ok, expect):
    result = run_playbook(tmp_path, name, summary_play(results, skipped), *args)
    output = result.stdout + result.stderr
    assert (result.returncode == 0) is rc_ok, output
    assert not rc_ok or "changed=0" in output
    for text in expect:
        assert text in output
    if rc_ok and "not implemented yet" not in expect[-1]:
        assert "not implemented yet" not in output
