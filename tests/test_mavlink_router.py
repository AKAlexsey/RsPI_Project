"""mavlink_router role on the laptop: render main.conf and the unit with the real templates, run the real
verification decisions (the `Derive`/`Record` steps) against probe fixtures, and the endpoint validation.

The probes (systemctl, ss, the pymavlink one-shot, slurp) are replaced by their registered results, so the
PASS/WARN/FAIL decisions run unchanged without a drone.
"""

import base64
import copy
import os
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/mavlink_router"
ENDPOINTS = [{"name": "swarm", "port": 14551}, {"name": "guard", "port": 14552}, {"name": "tools", "port": 14553}]
SHARED = {
    "fc_device_symlink": "/dev/fc", "fc_baud": 115200, "mavlink_router_endpoints": ENDPOINTS,
    "swarm_user": "akalexsey", "swarm_state": "/var/lib/swarm", "swarm_venv": "/opt/swarm/venv", "swarm_app_dir": "/opt/swarm/app",
}
CONF = "[General]\nTcpServerPort = 0\nReportStats = false\n\n[UartEndpoint fc]\nDevice = /dev/fc\nBaud = 115200\n"
UDP_OK = (
    "UNCONN 0      0          127.0.0.1:14551      0.0.0.0:*\n"
    "UNCONN 0      0          127.0.0.1:14552      0.0.0.0:*\n"
    "UNCONN 0      0          127.0.0.1:14553      0.0.0.0:*\n"
    "UNCONN 0      0       127.0.0.53%lo:53         0.0.0.0:*\n"
)
TCP_OK = "LISTEN 0      128          0.0.0.0:22         0.0.0.0:*\n"
HB_OK = "HB ok=1 type=2 autopilot=3 armed=0\n"
HB_NONE = "HB ok=0 error=no-heartbeat\n"


def _b64(text):
    return base64.b64encode(text.encode()).decode()


def _ansible(tmp_path, plays, name="mavlink-router.yml", expect_ok=True):
    path = tmp_path / name
    path.write_text(yaml.safe_dump(plays, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    result = subprocess.run(
        [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local", str(path)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=120,
    )
    if expect_ok:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "failed=0" in result.stdout and "unreachable=0" in result.stdout
    return result


def _render(tmp_path, template, variables=None):
    out = tmp_path / template.removesuffix(".j2")
    play = [{
        "hosts": "localhost", "gather_facts": False,
        "vars_files": [str(ROLE / "defaults/main.yml")],
        "vars": {**SHARED, **(variables or {})},
        "tasks": [{"ansible.builtin.template": {"src": str(ROLE / "templates" / template), "dest": str(out), "mode": "0644"}}],
    }]
    _ansible(tmp_path, play, name=f"render-{template}.yml")
    return out.read_text()


def _lines(text):
    return [line for line in text.splitlines() if line and not line.startswith("#")]


# ---- templates ----

def test_main_conf_renders_endpoints_and_no_tcp_server(tmp_path):
    lines = _lines(_render(tmp_path, "main.conf.j2"))
    assert lines[:3] == ["[General]", "TcpServerPort = 0", "ReportStats = false"]
    assert lines[3:6] == ["[UartEndpoint fc]", "Device = /dev/fc", "Baud = 115200"]
    sections = lines[6:]
    assert sections == [
        line for name, port in [("swarm", 14551), ("guard", 14552), ("tools", 14553)]
        for line in (f"[UdpEndpoint {name}]", "Mode = Server", "Address = 127.0.0.1", f"Port = {port}")
    ]
    assert "0.0.0.0" not in "".join(lines)


def test_main_conf_follows_the_shared_variables(tmp_path):
    text = _render(tmp_path, "main.conf.j2", {
        "fc_device_symlink": "/dev/serial/fc0", "fc_baud": 921600, "mavlink_router_endpoints": [{"name": "only", "port": 15000}],
    })
    lines = _lines(text)
    assert "Device = /dev/serial/fc0" in lines and "Baud = 921600" in lines
    assert [line for line in lines if line.startswith("[UdpEndpoint")] == ["[UdpEndpoint only]"]
    assert "Port = 15000" in lines and "Port = 14551" not in lines
    assert "TcpServerPort = 0" in lines


def test_unit_survives_an_fc_replug_and_runs_unprivileged(tmp_path):
    text = _render(tmp_path, "mavlink-router.service.j2")
    lines = _lines(text)
    assert "After=dev-fc.device" in lines
    assert not [line for line in lines if line.startswith(("BindsTo=", "Requires=", "PartOf="))]
    assert "Restart=always" in lines and "RestartSec=2" in lines and "StartLimitIntervalSec=0" in lines
    assert "User=akalexsey" in lines and "SupplementaryGroups=dialout" in lines
    assert "ExecStart=/usr/local/bin/mavlink-routerd --conf-file /etc/mavlink-router/main.conf" in lines
    assert {"NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes"} <= set(lines)
    assert "WantedBy=multi-user.target" in lines
    # PrivateDevices would hide /dev/fc
    assert not [line for line in lines if line.startswith("PrivateDevices")]


def test_device_unit_name_follows_the_symlink(tmp_path):
    text = _render(tmp_path, "mavlink-router.service.j2", {"fc_device_symlink": "/dev/serial/fc0"})
    assert "After=dev-serial-fc0.device" in _lines(text)


# ---- endpoint validation (first task of tasks/main.yml) ----

def test_endpoint_validation(tmp_path):
    task = copy.deepcopy(yaml.safe_load((ROLE / "tasks/main.yml").read_text())[0])
    assert task["name"] == "Check the mavlink_router_endpoints list"

    def run(endpoints):
        play = [{
            "hosts": "localhost", "gather_facts": False,
            "vars_files": [str(ROLE / "defaults/main.yml")],
            "vars": {**SHARED, "mavlink_router_endpoints": endpoints},
            "tasks": [task],
        }]
        return _ansible(tmp_path, play, name="endpoints.yml", expect_ok=False).returncode == 0

    assert run(ENDPOINTS)
    assert run([{"name": "a-b_1", "port": 1}, {"name": "b", "port": 65535}])
    assert not run([])
    assert not run("swarm")
    assert not run([{"name": "swarm", "port": 14551}, {"name": "swarm", "port": 14552}])   # duplicate name
    assert not run([{"name": "a", "port": 14551}, {"name": "b", "port": 14551}])           # duplicate port
    assert not run([{"name": "has blank", "port": 14551}])                                  # blank breaks the section name
    assert not run([{"name": "fc", "port": 14551}])                                         # clashes with the UART section
    assert not run([{"name": "a", "port": 0}])
    assert not run([{"name": "a", "port": 70000}])
    assert not run(["14551"])


# ---- verify decisions ----

def _case(state=("loaded", "active", "enabled", "0"), binary_exists=True, version_out="mavlink-router version v4\n", conf=CONF,
          udp=UDP_OK, tcp=TCP_OK, device=True, heartbeat=HB_OK, require=False, endpoints=None, version="v4"):
    load, active, enabled, restarts = state
    return {
        "mavlink_router_version": version,
        "mavlink_router_verify_unit": {"stdout_lines": [
            f"LoadState={load}", f"ActiveState={active}", f"UnitFileState={enabled}", f"NRestarts={restarts}"]},
        "mavlink_router_verify_binary_stat": {"stat": {"exists": binary_exists}},
        "mavlink_router_verify_binary": {"stdout": version_out} if binary_exists else {"skipped": True},
        "mavlink_router_verify_conf": {"content": _b64(conf)} if conf is not None else {"msg": "missing", "failed": True},
        "mavlink_router_verify_udp": {"stdout": udp},
        "mavlink_router_verify_tcp": {"stdout": tcp},
        "mavlink_router_verify_device": {"stat": {"exists": device}},
        "mavlink_router_verify_heartbeat": {"stdout": heartbeat},
        "fc_require": require,
        **({"mavlink_router_endpoints": endpoints} if endpoints else {}),
    }


def _tasks():
    tasks = yaml.safe_load((ROLE / "tasks/verify.yml").read_text())
    return [copy.deepcopy(t) for t in tasks if t["name"].startswith(("Derive", "Record"))]


def _run(tmp_path, cases):
    """Every case is its own play; it asserts the recorded statuses in the order of verify.yml."""
    plays = []
    for name, variables, expected in cases:
        plays.append({
            "name": name, "hosts": "localhost", "gather_facts": False,
            "vars": {**SHARED},
            # Role defaults first, then the case on top. set_fact persists across plays on the same host: reset the table.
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
    _ansible(tmp_path, plays, name="verify.yml")


def test_verify_decisions(tmp_path):
    # service, version, tcp, udp 14551, udp 14552, udp 14553, heartbeat
    ok = ["PASS"] * 7
    cases = [
        ("everything fine", _case(), ok),
        ("FC unplugged, no heartbeat", _case(device=False, heartbeat=HB_NONE), ok[:-1] + ["WARN"]),
        ("FC unplugged and required", _case(device=False, heartbeat=HB_NONE, require=True), ok[:-1] + ["FAIL"]),
        ("FC plugged in, router silent", _case(heartbeat=HB_NONE), ok[:-1] + ["FAIL"]),
        ("service inactive", _case(state=("loaded", "inactive", "enabled", "0")), ["FAIL"] + ok[1:]),
        ("service missing", _case(state=("not-found", "inactive", "", "")), ["FAIL"] + ok[1:]),
        ("binary is another version", _case(version_out="mavlink-router version v3\n"), ["PASS", "FAIL"] + ok[2:]),
        ("dirty build", _case(version_out="mavlink-router version v4+\n"), ["PASS", "FAIL"] + ok[2:]),
        ("binary missing", _case(binary_exists=False), ["PASS", "FAIL"] + ok[2:]),
        ("conf missing", _case(conf=None), ["PASS", "PASS", "FAIL"] + ok[3:]),
        ("TCP server enabled in the file", _case(conf=CONF.replace("TcpServerPort = 0", "TcpServerPort = 5760")), ["PASS", "PASS", "FAIL"] + ok[3:]),
        ("TcpServerPort = 05 is not 0", _case(conf=CONF.replace("TcpServerPort = 0", "TcpServerPort = 05")), ["PASS", "PASS", "FAIL"] + ok[3:]),
        ("TCP 5760 listening", _case(tcp=TCP_OK + "LISTEN 0      4            0.0.0.0:5760       0.0.0.0:*\n"), ["PASS", "PASS", "FAIL"] + ok[3:]),
        ("TCP 5760 listening on IPv6", _case(tcp=TCP_OK + "LISTEN 0      4               [::]:5760          [::]:*\n"),
         ["PASS", "PASS", "FAIL"] + ok[3:]),
        ("port 15760 is not 5760", _case(tcp=TCP_OK + "LISTEN 0      4            0.0.0.0:15760      0.0.0.0:*\n"), ok),
        ("UDP 14552 on every interface", _case(udp=UDP_OK.replace("127.0.0.1:14552", "0.0.0.0:14552")),
         ["PASS", "PASS", "PASS", "PASS", "FAIL", "PASS", "PASS"]),
        ("UDP 14551 on IPv6 any", _case(udp=UDP_OK.replace("127.0.0.1:14551", "[::]:14551")),
         ["PASS", "PASS", "PASS", "FAIL", "PASS", "PASS", "PASS"]),
        ("UDP 14553 on loopback and on every interface", _case(udp=UDP_OK + "UNCONN 0      0            0.0.0.0:14553      0.0.0.0:*\n"),
         ["PASS", "PASS", "PASS", "PASS", "PASS", "FAIL", "PASS"]),
        ("UDP 14553 not listening", _case(udp=UDP_OK.replace("UNCONN 0      0          127.0.0.1:14553      0.0.0.0:*\n", "")),
         ["PASS", "PASS", "PASS", "PASS", "PASS", "FAIL", "PASS"]),
        ("a longer port number is not a match (114553)", _case(udp="UNCONN 0      0          127.0.0.1:114553     0.0.0.0:*\n"),
         ["PASS", "PASS", "PASS", "FAIL", "FAIL", "FAIL", "PASS"]),
        ("one endpoint only", _case(endpoints=[{"name": "x", "port": 14551}]), ["PASS"] * 5),
    ]
    _run(tmp_path, cases)


def test_verify_never_fails_on_empty_or_odd_probes(tmp_path):
    empty = {
        "mavlink_router_verify_unit": {"stdout_lines": []},
        "mavlink_router_verify_binary_stat": {"stat": {"exists": False}},
        "mavlink_router_verify_binary": {"skipped": True},
        "mavlink_router_verify_conf": {"msg": "no such file", "failed": True},
        "mavlink_router_verify_udp": {"stdout": ""},
        "mavlink_router_verify_tcp": {},
        "mavlink_router_verify_device": {"stat": {"exists": False}},
        "mavlink_router_verify_heartbeat": {"msg": "no such file or directory", "rc": 2},
    }
    odd = {
        **empty,
        "mavlink_router_verify_unit": {"stdout_lines": ["garbage", "=", "ActiveState", "NRestarts=", "ActiveState=active=1"]},
        "mavlink_router_verify_binary_stat": {"stat": {"exists": True}},
        "mavlink_router_verify_binary": {"stdout": "Segmentation fault", "rc": 139},
        "mavlink_router_verify_conf": {"content": _b64("\x00\x01 not a config \n")},
        "mavlink_router_verify_udp": {"stdout": "UNCONN\n:\n:14551\n127.0.0.1:\n"},
        "mavlink_router_verify_heartbeat": {"stdout": "Traceback (most recent call last):\n  ImportError\n"},
    }
    # service FAIL, version FAIL, tcp FAIL, 3x UDP FAIL, heartbeat WARN (no FC, not required)
    rows = ["FAIL", "FAIL", "FAIL", "FAIL", "FAIL", "FAIL", "WARN"]
    _run(tmp_path, [
        ("everything empty", {"fc_require": False, **empty}, rows),
        ("odd probe output", {"fc_require": False, **odd}, rows),
        ("odd output, fc_require undefined", odd, rows),
    ])
