"""swarm-linkmon: avahi name self-heal logic.

Renders the REAL roles/common/templates/swarm-linkmon.j2 with the role defaults and runs it under bash with fake
busctl/hostname/logger/systemctl/... binaries in front of PATH. No Pi, no network, no systemd involved.
"""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

jinja2 = pytest.importorskip("jinja2")

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/common"

# Fakes for every external command the script calls. `logger` and `systemctl` append their arguments to a log file.
FAKES = {
    "busctl": 'if [ -n "${FAKE_BUSCTL_FAIL:-}" ]; then exit 1; fi\necho "s \\"${FAKE_MDNS_NAME}\\""',
    "hostname": 'echo "${FAKE_HOSTNAME}"',
    "logger": 'echo "$*" >> "${FAKE_LOG}"',
    "systemctl": 'echo "systemctl $*" >> "${FAKE_LOG}"\n[ -z "${FAKE_SYSTEMCTL_FAIL:-}" ]',
    "iw": 'echo "Not connected."',
    "ping": "exit 1",
    "ip": "exit 0",
    "vcgencmd": 'echo "throttled=0x0"',
}


def render(tmp_path, **overrides):
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    ctx = {k: v for k, v in defaults.items() if k.startswith("common_linkmon_") or k in (
        "common_wifi_interface", "common_avahi_dbus_name", "common_avahi_hostname_suffix", "common_avahi_service")}
    fakes = tmp_path / "bin"
    fakes.mkdir(exist_ok=True)
    # the system dirs stay behind the fakes so bash, sed, awk, tr, timeout, date... are the real ones
    ctx["common_linkmon_path"] = f"{fakes}:/usr/bin:/bin"
    ctx["common_linkmon_avahi_state_file"] = str(tmp_path / "avahi-restart")
    ctx.update(overrides)
    env = jinja2.Environment(keep_trailing_newline=True, trim_blocks=True, undefined=jinja2.StrictUndefined)
    env.filters["bool"] = bool
    script = tmp_path / "swarm-linkmon"
    script.write_text(env.from_string((ROLE / "templates/swarm-linkmon.j2").read_text()).render(ansible_managed="test", **ctx))
    for name, body in FAKES.items():
        f = fakes / name
        f.write_text(f"#!/bin/sh\n{body}\n")
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    return script


def run(tmp_path, mdns, hostname="drone1", script=None, **extra_env):
    script = script or render(tmp_path)
    log = tmp_path / "calls.log"
    env = {"PATH": "/usr/bin:/bin", "FAKE_MDNS_NAME": mdns, "FAKE_HOSTNAME": hostname, "FAKE_LOG": str(log), **extra_env}
    proc = subprocess.run(["bash", str(script), "--stdout"], env=env, capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip(), (log.read_text().splitlines() if log.exists() else [])


def test_rendered_script_is_valid_bash(tmp_path):
    subprocess.run(["bash", "-n", str(render(tmp_path))], check=True)


def test_matching_name_is_reported_and_nothing_restarts(tmp_path):
    line, calls = run(tmp_path, "drone1.local")
    assert line.endswith("mdns=drone1.local")
    assert not [c for c in calls if c.startswith("systemctl")]
    assert not (tmp_path / "avahi-restart").exists()


def test_name_comparison_ignores_case(tmp_path):
    _, calls = run(tmp_path, "Drone1.local", hostname="drone1")
    assert not [c for c in calls if c.startswith("systemctl")]


def test_renamed_host_restarts_avahi_and_logs_clear_text(tmp_path):
    line, calls = run(tmp_path, "drone1-2.local")
    assert line.endswith("mdns=drone1-2.local")
    assert "systemctl restart avahi-daemon.service" in calls
    assert any("avahi name drone1-2.local != drone1.local, restarting avahi-daemon" in c for c in calls)
    assert any("-t swarm-linkmon" in c for c in calls)
    assert (tmp_path / "avahi-restart").read_text().strip().isdigit()


def test_restart_is_rate_limited(tmp_path):
    script = render(tmp_path)
    run(tmp_path, "drone1-2.local", script=script)
    _, calls = run(tmp_path, "drone1-2.local", script=script)
    assert len([c for c in calls if c.startswith("systemctl")]) == 1       # the second run only logs the heartbeat


def test_restart_allowed_again_after_the_gap(tmp_path):
    script = render(tmp_path, common_linkmon_avahi_restart_gap_s=300)
    # last restart far in the past of this boot's uptime counter: stored value 0 means "uptime seconds ago"
    (tmp_path / "avahi-restart").write_text("0\n")
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    if uptime < 300:
        pytest.skip("host booted less than the restart gap ago")
    _, calls = run(tmp_path, "drone1-2.local", script=script)
    assert "systemctl restart avahi-daemon.service" in calls


def test_garbage_state_file_does_not_block_the_restart(tmp_path):
    (tmp_path / "avahi-restart").write_text("not-a-number\n")
    _, calls = run(tmp_path, "drone1-2.local")
    assert "systemctl restart avahi-daemon.service" in calls


def test_unreadable_avahi_means_no_restart(tmp_path):
    line, calls = run(tmp_path, "", FAKE_BUSCTL_FAIL="1")
    assert line.endswith("mdns=n/a")
    assert not [c for c in calls if c.startswith("systemctl")]


def test_failed_restart_is_logged(tmp_path):
    _, calls = run(tmp_path, "drone1-2.local", FAKE_SYSTEMCTL_FAIL="1")
    assert any("avahi-daemon restart failed" in c for c in calls)


def test_selfheal_knob_off_only_reports_the_name(tmp_path):
    script = render(tmp_path, common_linkmon_avahi_selfheal=False)
    line, calls = run(tmp_path, "drone1-2.local", script=script)
    assert line.endswith("mdns=drone1-2.local")
    assert not [c for c in calls if c.startswith("systemctl")]
    assert not re.search(r"AVAHI_STATE_FILE", script.read_text())
