"""Exercise the real avahi verification tasks of the common role against fixtures.

The verify role must never abort: an empty or missing busctl/avahi result is
recorded as WARN/FAIL, not as a templating error.
"""

import base64
import copy
import os
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONF_OK = "[server]\nuse-ipv6=no\n\n[publish]\npublish-aaaa-on-ipv4 = no\n"
CONF_BAD = "[server]\nuse-ipv6=yes\n\n[publish]\n"
OPTIONS = [
    {"section": "server", "option": "use-ipv6", "value": "no"},
    {"section": "publish", "option": "publish-aaaa-on-ipv4", "value": "no"},
]


def _b64(text):
    return base64.b64encode(text.encode()).decode()


def _tasks(*names):
    tasks = yaml.safe_load((ROOT / "roles/common/tasks/verify.yml").read_text())
    by_name = {task["name"]: task for task in tasks}
    return [copy.deepcopy(by_name[name]) for name in names]


def _run(tmp_path, cases, task_names):
    """Run every case as its own play; each play asserts the recorded rows."""
    plays = []
    for name, variables, expected in cases:
        plays.append({
            "name": name, "hosts": "localhost", "gather_facts": False,
            "vars": {
                "ansible_facts": {"hostname": "drone1"},
                "common_avahi_manage": True,
                "common_avahi_conf": "/etc/avahi/avahi-daemon.conf",
                "common_avahi_options": OPTIONS,
                "common_avahi_dbus_name": "org.freedesktop.Avahi",
                "common_avahi_hostname_suffix": ".local",
                **variables,
            },
            # set_fact persists across plays on the same host: start every case from an empty table
            "tasks": [{"ansible.builtin.set_fact": {"verify_results": []}}] + _tasks(*task_names) + [{
                "name": "Require the expected rows",
                "ansible.builtin.assert": {
                    "that": ["verify_results | map(attribute='status') | list == " + repr(expected["status"])]
                            + [f"verify_results[0].detail is search({d!r})" for d in expected.get("detail", [])],
                    "fail_msg": "Unexpected rows: {{ verify_results | to_json }}",
                    "quiet": True,
                },
            }],
        })
    path = tmp_path / "avahi-verify.yml"
    path.write_text(yaml.safe_dump(plays, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    result = subprocess.run(
        [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local", str(path)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout and "unreachable=0" in result.stdout


def test_published_mdns_name_never_errors(tmp_path):
    published = lambda stdout: {"common_verify_avahi_name": stdout}  # noqa: E731
    cases = [
        ("matching name", published({"stdout": 's "drone1.local"', "rc": 0}),
         {"status": ["PASS"], "detail": ["^published drone1.local$"]}),
        ("renamed by avahi collision", published({"stdout": 's "drone1-2.local"', "rc": 0}),
         {"status": ["WARN"], "detail": ["published drone1-2.local", "self-heal"]}),
        ("empty stdout (avahi down)", published({"stdout": "", "rc": 1}),
         {"status": ["WARN"], "detail": ["n/a"]}),
        ("garbage stdout", published({"stdout": "Failed to connect to bus", "rc": 1}),
         {"status": ["WARN"], "detail": ["n/a"]}),
        ("skipped busctl task has no stdout", published({"skipped": True}),
         {"status": ["WARN"], "detail": ["n/a"]}),
    ]
    _run(tmp_path, cases, ["Record the published mDNS name check"])


def test_avahi_option_checks_never_error(tmp_path):
    conf = lambda **result: {"common_verify_avahi_conf": result}  # noqa: E731
    cases = [
        ("both options set", conf(content=_b64(CONF_OK)), {"status": ["PASS", "PASS"]}),
        ("wrong and missing options", conf(content=_b64(CONF_BAD)), {"status": ["FAIL", "FAIL"]}),
        ("empty file", conf(content=_b64("")), {"status": ["FAIL", "FAIL"]}),
        ("file missing or unreadable", conf(failed=True, msg="file not found"),
         {"status": ["FAIL", "FAIL"]}),
    ]
    _run(tmp_path, cases, ["Record the avahi option checks"])
