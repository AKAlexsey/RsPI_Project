"""The wifi_guard role against fixtures: the rendered unit, settings and wrapper, the real verify tasks, the mode asserts."""

import base64
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from swarm.wifi_guard import settings

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/wifi_guard"
GROUP_VARS = ROOT / "inventory/group_vars/drones/main.yml"
MARKER = "# ANSIBLE MANAGED: wifi_guard"


def ansible(tmp_path, plays, name="wifi-guard.yml"):
    path = tmp_path / name
    path.write_text(yaml.safe_dump(plays, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    result = subprocess.run(
        [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local", str(path)],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout and "unreachable=0" in result.stdout
    return result.stdout


def role_vars(extra=None):
    """Role defaults, then the shared group_vars, then `extra` (set_fact outranks include_vars, as a -e value would)."""
    return [{"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")},
            {"ansible.builtin.include_vars": str(GROUP_VARS)},
            {"ansible.builtin.set_fact": extra or {"wifi_guard_extra_unused": True}}]


# ---- rendered files ----
def render_play(name, out, extra=None):
    tasks = role_vars(extra)
    for src, dest, mode in (("swarm-wifi-guard.service.j2", "unit", "0644"), ("wifi_guard.env.j2", "env", "0644"),
                            ("wifi-guard.j2", "wrapper", "0755")):
        tasks.append({"ansible.builtin.template": {"src": str(ROLE / "templates" / src), "dest": str(out / dest), "mode": mode}})
    return {"name": name, "hosts": "localhost", "gather_facts": False, "tasks": tasks}


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    base = tmp_path_factory.mktemp("render")
    default, custom = base / "default", base / "custom"
    default.mkdir()
    custom.mkdir()
    overrides = {
        "mavlink_router_endpoints": [{"name": "swarm", "port": 14551}, {"name": "guard", "port": 15555}, {"name": "tools", "port": 14553}],
        "wifi_guard_disarm_delay_s": 7, "wifi_guard_poll_s": 0.25, "wifi_guard_heartbeat_timeout_s": 4, "wifi_guard_gpio_chip": "gpiochip4",
        "ground_mode_gpio": 5, "swarm_venv": str(base / "venv"), "swarm_app_dir": str(base / "app"),
        "wifi_guard_hardening": ["ProtectSystem=strict", "NoNewPrivileges=yes"], "wifi_guard_capabilities": ["CAP_NET_ADMIN", "CAP_NET_RAW"],
    }
    ansible(base, [render_play("default", default), render_play("custom", custom, overrides)])
    return {"default": default, "custom": custom, "base": base}


def lines(path):
    return path.read_text().splitlines()


def test_unit_first_line_is_the_wifi_guard_marker(rendered):
    assert lines(rendered["default"] / "unit")[0] == MARKER
    # the services role deletes only units that start with ITS marker
    assert not lines(rendered["default"] / "unit")[0].startswith("# ANSIBLE MANAGED: services")


def test_unit_unblocks_on_start_and_on_every_stop(rendered):
    unit = lines(rendered["default"] / "unit")
    assert "ExecStartPre=-/usr/sbin/rfkill unblock wifi" in unit
    assert "ExecStopPost=-/usr/sbin/rfkill unblock wifi" in unit


def test_unit_is_not_part_of_swarm_target(rendered):
    unit = [line for line in lines(rendered["default"] / "unit") if not line.startswith("#")]
    assert "WantedBy=multi-user.target" in unit
    assert not any("swarm.target" in line for line in unit)  # no PartOf=, WantedBy=, Requires=, After= on the stack's target


def test_unit_ordering_restart_and_privilege(rendered):
    unit = lines(rendered["default"] / "unit")
    assert "After=network.target mavlink-router.service" in unit
    assert not any(line.startswith(("Requires=", "BindsTo=", "PartOf=")) for line in unit)
    assert {"Restart=always", "StartLimitIntervalSec=0", "User=root", "CapabilityBoundingSet=CAP_NET_ADMIN",
            "RuntimeDirectory=swarm-wifi-guard", "ProtectSystem=strict", "NoNewPrivileges=yes"} <= set(unit)
    assert not any(line.startswith("PrivateDevices") for line in unit)  # /dev/rfkill and /dev/gpiochip0 must stay visible
    assert any(line.startswith("ExecStart=/opt/swarm/venv/bin/python -m swarm.wifi_guard") for line in unit)
    assert "EnvironmentFile=/etc/swarm/wifi_guard.env" in unit and "Environment=PYTHONDONTWRITEBYTECODE=1" in unit


def test_unit_has_no_inline_comments(rendered):
    # systemd has no inline comments: "Key=value  # text" would put the text into the value
    for line in lines(rendered["default"] / "unit"):
        assert line.startswith("#") or "#" not in line, line


def test_env_file_takes_the_port_from_the_endpoint_named_guard(rendered):
    default = settings.resolve({"WIFI_GUARD_ENV_FILE": str(rendered["default"] / "env")})
    assert default.mavlink_port == 14552
    custom = settings.resolve({"WIFI_GUARD_ENV_FILE": str(rendered["custom"] / "env")})
    assert custom.mavlink_port == 15555  # not 14551 (swarm) and not 14553 (tools)


def test_env_file_round_trips_through_the_python_settings(rendered):
    s = settings.resolve({"WIFI_GUARD_ENV_FILE": str(rendered["default"] / "env")})
    assert (s.mode_file, s.state_file, s.unit) == ("/etc/swarm/wifi_guard.mode", "/run/swarm-wifi-guard/state.json", "swarm-wifi-guard.service")
    assert (s.gpio_chip, s.jumper_gpio, s.disarm_delay_s, s.heartbeat_timeout_s, s.poll_s) == ("gpiochip0", 26, 10.0, 3.0, 0.5)
    assert (s.rfkill_binary, s.rfkill_type, s.mavlink_host) == ("/usr/sbin/rfkill", "wifi", "127.0.0.1")
    c = settings.resolve({"WIFI_GUARD_ENV_FILE": str(rendered["custom"] / "env")})
    assert (c.gpio_chip, c.jumper_gpio, c.disarm_delay_s, c.heartbeat_timeout_s, c.poll_s) == ("gpiochip4", 5, 7.0, 4.0, 0.25)


def test_unit_follows_the_role_knobs(rendered):
    unit = lines(rendered["custom"] / "unit")
    assert "CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW" in unit
    assert "NoNewPrivileges=yes" in unit and "ProtectHome=yes" not in unit
    assert f"WorkingDirectory={rendered['base'] / 'app'}" in unit


def test_wrapper_is_valid_bash(rendered):
    assert subprocess.run(["bash", "-n", str(rendered["default"] / "wrapper")], check=False).returncode == 0


def make_venv(base, with_cli=True):
    venv, app = base / "venv", base / "app"
    (venv / "bin").mkdir(parents=True, exist_ok=True)
    fake = venv / "bin/python"
    fake.write_text('#!/bin/sh\necho "args:$*"\necho "env_file:$WIFI_GUARD_ENV_FILE"\necho "wrapper:$WIFI_GUARD_WRAPPER"\n'
                    'echo "pythonpath:$PYTHONPATH"\necho "nobytecode:$PYTHONDONTWRITEBYTECODE"\n')
    fake.chmod(0o755)
    if with_cli:
        (app / "swarm/wifi_guard").mkdir(parents=True, exist_ok=True)
        (app / "swarm/wifi_guard/cli.py").write_text("")
    return venv, app


def test_wrapper_runs_the_cli_with_the_venv_python(rendered):
    make_venv(rendered["base"])
    result = subprocess.run([str(rendered["custom"] / "wrapper"), "enforce"], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    out = dict(line.split(":", 1) for line in result.stdout.splitlines())
    assert out["args"] == "-m swarm.wifi_guard.cli enforce"
    assert out["env_file"] == "/etc/swarm/wifi_guard.env"
    assert out["wrapper"] == "/usr/local/bin/wifi-guard"  # what `sudo` runs again
    assert out["pythonpath"].startswith(str(rendered["base"] / "app")) and out["nobytecode"] == "1"


def test_wrapper_explains_a_missing_venv_or_app(rendered, tmp_path):
    base = rendered["base"]
    # nothing deployed yet (the module-scoped fixture dir may already hold a fake venv from the test above)
    for what in ("venv", "app"):
        target = base / what
        if target.exists():
            subprocess.run(["rm", "-rf", str(target)], check=True)
    result = subprocess.run([str(rendered["custom"] / "wrapper"), "status"], capture_output=True, text=True, check=False)
    assert result.returncode == 1 and "python_env" in result.stderr
    make_venv(base, with_cli=False)
    result = subprocess.run([str(rendered["custom"] / "wrapper"), "status"], capture_output=True, text=True, check=False)
    assert result.returncode == 1 and "make deploy" in result.stderr


# ---- the mode checks and the notice ----
def task(file, name):
    tasks = yaml.safe_load((ROLE / "tasks" / file).read_text())
    return copy.deepcopy(next(t for t in tasks if t["name"] == name))


def test_mode_asserts(tmp_path):
    endpoints_ok = [{"name": "guard", "port": 14552}]
    cases = [
        ("enforce", "enforce", endpoints_ok, True), ("monitor", "monitor", endpoints_ok, True), ("off", "off", endpoints_ok, True),
        ("unquoted off is a boolean", False, endpoints_ok, False), ("typo", "enforced", endpoints_ok, False),
        ("upper case", "ENFORCE", endpoints_ok, False), ("empty", "", endpoints_ok, False),
        ("no guard endpoint", "enforce", [{"name": "swarm", "port": 14551}], False),
        ("two guard endpoints", "enforce", endpoints_ok * 2, False),
    ]
    check = task("main.yml", "Check the Wi-Fi guard mode and the guard endpoint")
    # Only the role defaults are loaded: include_vars (and set_fact) outrank task vars, so group_vars would hide the cases.
    tasks = [{"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")}]
    for i, (_, mode, endpoints, _ok) in enumerate(cases):
        guarded = copy.deepcopy(check)
        guarded.update({"ignore_errors": True, "register": f"case_{i}",
                        "vars": {"wifi_guard_mode": mode, "mavlink_router_endpoints": endpoints}})
        tasks.append(guarded)
    tasks.append({"ansible.builtin.assert": {"that": [f"case_{i} is {'not ' if ok else ''}failed" for i, (*_, ok) in enumerate(cases)],
                                             "fail_msg": "wrong assert outcomes"}})
    ansible(tmp_path, [{"name": "mode asserts", "hosts": "localhost", "gather_facts": False, "tasks": tasks}])


def probe(content):
    return {} if content is None else {"content": base64.b64encode(content.encode()).decode()}


@pytest.mark.parametrize("current,notice", [("enforce\n", True), ("monitor", True), ("off\n", False), (None, False), ("", False)])
def test_runtime_mode_notice(tmp_path, current, notice):
    play = [{"name": "notice", "hosts": "localhost", "gather_facts": False,
             "vars": {"wifi_guard_mode": "off", "wifi_guard_mode_file": "/etc/swarm/wifi_guard.mode", "wifi_guard_mode_probe": probe(current)},
             "tasks": [task("main.yml", "Notice a runtime mode that differs from the inventory")]}]
    out = ansible(tmp_path, play)
    if notice:
        text = " ".join(out.split())
        assert "NOTICE:" in text and f"holds '{current.strip()}'" in text and "wifi_guard_mode='off'" in text
    else:
        assert "NOTICE" not in out


# ---- verify.yml ----
def files(unit=True, wrapper=True, env=True, rfkill=True):
    return {"results": [{"stat": {"exists": e}} for e in (unit, wrapper, env, rfkill)]}


def status_json(**kw):
    info = {"mode": "enforce", "service": "active", "running": True, "armed": False, "heartbeat_age_s": 0.6, "jumper": "not_fitted",
            "wifi_wanted": "on", "last_transition": None, "state_age_s": 0.4, "rfkill": "unblocked", **kw}
    return {"rc": 0, "stdout": json.dumps(info)}


def unit_props(active="active", enabled="enabled", load="loaded", restarts=0):
    return {"stdout_lines": [f"LoadState={load}", f"ActiveState={active}", f"UnitFileState={enabled}", f"NRestarts={restarts}"]}


WLAN_OK = {"stdout_lines": ["wlan unblocked unblocked", "bluetooth unblocked unblocked"]}


def restore_units(*states):
    """The registered result of the loop over wifi_guard_rfkill_restore_units; each state is one `systemctl show` UnitFileState."""
    units = ["systemd-rfkill.socket", "systemd-rfkill.service"]
    return {"results": [{"item": unit, "stdout_lines": [] if state is None else ["LoadState=loaded", f"UnitFileState={state}"]}
                        for unit, state in zip(units, states, strict=True)]}


MASKED = restore_units("masked", "masked")


def case(mode="enforce", file_mode="enforce", fs=None, props=None, rfkill=WLAN_OK, status=None, require=False, restore=MASKED,
         restore_wanted=True):
    return {
        "wifi_guard_disable_rfkill_restore": restore_wanted, "wifi_guard_verify_restore": restore,
        "wifi_guard_mode": mode, "fc_require": require,
        "wifi_guard_verify_files": fs or files(), "wifi_guard_verify_mode_file": probe(file_mode),
        "wifi_guard_verify_unit": props or unit_props(), "wifi_guard_verify_rfkill": rfkill,
        "wifi_guard_verify_status": status or status_json(),
    }


def run_verify(tmp_path, cases):
    verify_tasks = yaml.safe_load((ROLE / "tasks/verify.yml").read_text())
    derive = [copy.deepcopy(t) for t in verify_tasks if t["name"].startswith(("Derive", "Record"))]
    plays = []
    for name, variables, expected in cases:
        plays.append({
            "name": name, "hosts": "localhost", "gather_facts": False,
            "tasks": [{"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")},
                      {"ansible.builtin.include_vars": str(GROUP_VARS)},
                      {"ansible.builtin.set_fact": {"verify_results": [], **variables}}] + derive + [{
                "name": "Require the expected rows",
                "ansible.builtin.assert": {"that": ["verify_results | map(attribute='status') | list == " + repr(expected)],
                                           "fail_msg": "Unexpected rows: {{ verify_results | to_json }}", "quiet": True},
            }],
        })
    ansible(tmp_path, plays, name="wifi-guard-verify.yml")


def test_verify_decisions(tmp_path):
    # Every row below lists the first five statuses; the last (sixth) row of verify.yml is the rfkill restore check, PASS here.
    no_wlan = {"stdout_lines": ["bluetooth blocked unblocked"]}
    hb_none = status_json(armed=None, heartbeat_age_s=None)
    cases = [
        # statuses in the order of verify.yml: files, mode file, service, rfkill, runtime
        ("enforce, FC talking", case(), ["PASS"] * 5),
        ("monitor, FC talking", case("monitor", "monitor"), ["PASS"] * 5),
        ("enforce, no FC heartbeat yet", case(status=hb_none), ["PASS", "PASS", "PASS", "PASS", "WARN"]),
        ("enforce, no FC and fc_require", case(status=hb_none, require=True), ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("enforce, old heartbeat", case(status=status_json(heartbeat_age_s=60.0)), ["PASS", "PASS", "PASS", "PASS", "WARN"]),
        ("enforce, service not answering", case(status=status_json(running=False, state_age_s=None, heartbeat_age_s=None)),
         ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("enforce, stale state file", case(status=status_json(state_age_s=60.0)), ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("off, stopped and disabled", case("off", "off", props=unit_props("inactive", "disabled"), status={"rc": 1, "stdout": ""}),
         ["PASS"] * 5),
        ("off but the service is running", case("off", "off", props=unit_props("active", "enabled")), ["PASS", "PASS", "FAIL", "PASS", "PASS"]),
        ("enforce but the service is stopped", case(props=unit_props("inactive", "disabled")), ["PASS", "PASS", "FAIL", "PASS", "PASS"]),
        ("enforce but not enabled", case(props=unit_props("active", "disabled")), ["PASS", "PASS", "FAIL", "PASS", "PASS"]),
        ("unit not installed", case(fs=files(unit=False), props=unit_props("inactive", "", "not-found"), status={"rc": 1, "stdout": ""}),
         ["FAIL", "PASS", "FAIL", "PASS", "FAIL"]),
        ("wrapper missing", case(fs=files(wrapper=False), status={"rc": 1, "stdout": ""}), ["FAIL", "PASS", "PASS", "PASS", "FAIL"]),
        ("rfkill tool missing", case(fs=files(rfkill=False), rfkill={"skipped": True}), ["FAIL", "PASS", "PASS", "WARN", "PASS"]),
        # runtime override with `wifi-guard enforce` on a drone whose inventory says off: WARN, the service is judged by the file
        ("runtime override enforce over inventory off", case("off", "enforce"), ["PASS", "WARN", "PASS", "PASS", "PASS"]),
        ("runtime override off over inventory enforce", case("enforce", "off", props=unit_props("inactive", "disabled")),
         ["PASS", "WARN", "PASS", "PASS", "PASS"]),
        ("mode file missing", case(file_mode=None), ["PASS", "FAIL", "PASS", "PASS", "PASS"]),
        ("mode file garbage", case(file_mode="panic\n"), ["PASS", "FAIL", "PASS", "PASS", "PASS"]),
        ("mode file empty", case(file_mode=""), ["PASS", "FAIL", "PASS", "PASS", "PASS"]),
        ("wlan soft-blocked", case(rfkill={"stdout_lines": ["wlan blocked unblocked", "bluetooth unblocked unblocked"]}),
         ["PASS", "PASS", "PASS", "FAIL", "PASS"]),
        ("bluetooth blocked is none of our business", case(rfkill={"stdout_lines": ["wlan unblocked unblocked", "bluetooth blocked blocked"]}),
         ["PASS", "PASS", "PASS", "PASS", "PASS"]),
        ("no wlan device", case(rfkill=no_wlan), ["PASS", "PASS", "PASS", "WARN", "PASS"]),
        ("rfkill output empty", case(rfkill={"stdout_lines": []}), ["PASS", "PASS", "PASS", "WARN", "PASS"]),
        ("rfkill output odd", case(rfkill={"stdout_lines": ["", "   ", "wlan", "garbage line here that is long"]}),
         ["PASS", "PASS", "PASS", "WARN", "PASS"]),
        ("status output is not JSON", case(status={"rc": 0, "stdout": "Traceback (most recent call last):"}),
         ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("status output empty", case(status={"rc": 0, "stdout": ""}), ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("status command failed", case(status={"rc": 1, "stdout": "{}"}), ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("status command skipped", case(status={"skipped": True}), ["PASS", "PASS", "PASS", "PASS", "FAIL"]),
        ("systemctl output empty", case(props={"stdout_lines": []}), ["PASS", "PASS", "FAIL", "PASS", "PASS"]),
        ("systemctl output odd", case(props={"stdout_lines": ["", "garbage", "=", "ActiveState"]}), ["PASS", "PASS", "FAIL", "PASS", "PASS"]),
    ]
    run_verify(tmp_path, [(name, variables, expected + ["PASS"]) for name, variables, expected in cases])


def test_verify_rfkill_restore_check(tmp_path):
    ok = ["PASS"] * 5
    cases = [
        ("both units masked", case(), ok + ["PASS"]),
        ("socket static, service masked", case(restore=restore_units("static", "masked")), ok + ["FAIL"]),
        ("socket masked, service static", case(restore=restore_units("masked", "static")), ok + ["FAIL"]),
        ("both static, as shipped by the OS", case(restore=restore_units("static", "static")), ok + ["FAIL"]),
        ("enabled", case(restore=restore_units("enabled", "enabled")), ok + ["FAIL"]),
        ("masked at runtime only (lost at reboot)", case(restore=restore_units("masked-runtime", "masked-runtime")), ok + ["FAIL"]),
        ("systemctl printed nothing for one unit", case(restore=restore_units("masked", None)), ok + ["FAIL"]),
        ("systemctl printed nothing at all", case(restore=restore_units(None, None)), ok + ["FAIL"]),
        ("systemctl printed garbage", case(restore={"results": [{"item": "x", "stdout_lines": ["", "UnitFileState", "="]}]}), ok + ["FAIL"]),
        ("no results at all", case(restore={"results": []}), ok + ["FAIL"]),
        ("still FAIL in mode off", case("off", "off", props=unit_props("inactive", "disabled"), status={"rc": 1, "stdout": ""},
                                        restore=restore_units("static", "static")), ok + ["FAIL"]),
        ("PASS in mode off when masked", case("off", "off", props=unit_props("inactive", "disabled"), status={"rc": 1, "stdout": ""}),
         ok + ["PASS"]),
        ("knob off and units static: WARN", case(restore=restore_units("static", "static"), restore_wanted=False), ok + ["WARN"]),
    ]
    run_verify(tmp_path, cases)


def test_verify_rfkill_restore_names_the_risk(tmp_path):
    tasks = yaml.safe_load((ROLE / "tasks/verify.yml").read_text())
    row = copy.deepcopy(next(t for t in tasks if t["name"] == "Record the rfkill restore check"))
    out = ansible(tmp_path, [{"name": "detail", "hosts": "localhost", "gather_facts": False, "tasks": [
        {"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")},
        {"ansible.builtin.set_fact": {"verify_results": [], "wifi_guard_disable_rfkill_restore": True,
                                      "wifi_guard_verify_restore_states": ["systemd-rfkill.socket=static", "systemd-rfkill.service=masked"]}},
        row,
        {"ansible.builtin.debug": {"msg": "{{ verify_results[0].status }}|{{ verify_results[0].detail }}"}},
    ]}], name="restore-detail.yml")
    text = " ".join(out.split())
    assert "FAIL|systemd-rfkill.socket=static, systemd-rfkill.service=masked - NOT masked" in text
    assert "lock out SSH" in text and "make setup" in text


# ---- lockout protection: the mask task ----
def test_role_masks_the_rfkill_restore_units_behind_the_knob():
    tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    mask = next(t for t in tasks if t["name"].startswith("Mask systemd-rfkill"))
    assert mask["ansible.builtin.systemd_service"] == {"name": "{{ item }}", "masked": True}
    assert mask["loop"] == "{{ wifi_guard_rfkill_restore_units }}"
    assert mask["when"] == "wifi_guard_disable_rfkill_restore | bool"  # the knob, and nothing about wifi_guard_mode
    assert "wifi_guard_mode" not in json.dumps(mask)
    assert "state" not in mask["ansible.builtin.systemd_service"]  # never starts, stops or restarts anything
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["wifi_guard_disable_rfkill_restore"] is True
    assert defaults["wifi_guard_rfkill_restore_units"] == ["systemd-rfkill.socket", "systemd-rfkill.service"]


def test_mask_task_comes_before_the_mode_dependent_tasks():
    names = [t["name"] for t in yaml.safe_load((ROLE / "tasks/main.yml").read_text())]
    assert names.index("Mask systemd-rfkill so a saved Wi-Fi block is never restored at boot") < names.index("Install the rfkill tool")


def test_install_tasks_never_call_rfkill_block_or_unblock():
    # Comments are not parsed: only task bodies count. The unit's ExecStartPre/ExecStopPost do the unblocking, not Ansible.
    tasks = json.dumps(yaml.safe_load((ROLE / "tasks/main.yml").read_text()))
    assert "rfkill block" not in tasks and "unblock" not in tasks.replace("unblocked", "")


# ---- make deploy restarts a running guard ----
def test_deploy_registers_only_the_wifi_guard_handlers():
    play = yaml.safe_load((ROOT / "playbooks/deploy.yml").read_text())[0]
    assert play["gather_facts"] is False
    block = next(t for t in play["tasks"] if t["name"] == "Register the wifi_guard restart handler")
    assert block["ansible.builtin.import_role"] == {"name": "wifi_guard", "tasks_from": "handlers_only", "handlers_from": "main"}
    assert "become" not in block
    tasks = yaml.safe_load((ROLE / "tasks/handlers_only.yml").read_text())
    assert [next(iter(t.keys() - {"name"})) for t in tasks] == ["ansible.builtin.meta"]  # nothing is installed or changed
    assert tasks[0]["ansible.builtin.meta"] == "noop"


def test_guard_handlers_restart_only_an_active_guard_after_an_app_deploy():
    handlers = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
    assert all(h["listen"] == "Restart swarm target" for h in handlers)  # the topic app_deploy notifies
    probe, restart = handlers
    assert probe["ansible.builtin.command"]["argv"][:2] == ["systemctl", "is-active"] and probe["changed_when"] is False
    assert restart["ansible.builtin.systemd_service"]["state"] == "restarted"  # restarted, never started
    assert "wifi_guard_active_probe.rc | default(1) == 0" in restart["when"]  # inactive (mode off) or unknown: nothing happens
    app_handlers = yaml.safe_load((ROOT / "roles/app_deploy/handlers/main.yml").read_text())
    assert {h["listen"] for h in app_handlers} == {"Restart swarm target"}
    notifiers = [t for t in yaml.safe_load((ROOT / "roles/app_deploy/tasks/main.yml").read_text()) if "notify" in t]
    assert [t["notify"] for t in notifiers] == ["Restart swarm target"]


def run_deploy_play(tmp_path, changed, active_rc, restart_on_deploy=True):
    """The deploy.yml handler wiring with fake tasks: `changed` stands for the rsync, active_rc for `systemctl is-active`."""
    role = tmp_path / "roles/wifi_guard"
    (role / "handlers").mkdir(parents=True)
    (role / "tasks").mkdir()
    handlers = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
    probe, restart = handlers
    probe["ansible.builtin.command"] = {"argv": ["sh", "-c", f"exit {active_rc}"]}
    restart.pop("ansible.builtin.systemd_service")
    restart["ansible.builtin.debug"] = {"msg": "GUARD RESTARTED"}
    restart.pop("become")
    probe.pop("become")
    (role / "handlers/main.yml").write_text(yaml.safe_dump([probe, restart], sort_keys=False))
    (role / "tasks/handlers_only.yml").write_text((ROLE / "tasks/handlers_only.yml").read_text())
    play = {"name": "deploy", "hosts": "localhost", "gather_facts": False, "vars": {"restart_on_deploy": restart_on_deploy}, "tasks": [
        {"name": "rsync stand-in", "ansible.builtin.command": "true", "changed_when": changed, "notify": "Restart swarm target"},
        {"name": "Register the wifi_guard restart handler", "ansible.builtin.import_role": {
            "name": "wifi_guard", "tasks_from": "handlers_only", "handlers_from": "main"}},
    ]}
    path = tmp_path / "deploy-test.yml"
    path.write_text(yaml.safe_dump([play], sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1", ANSIBLE_ROLES_PATH=str(tmp_path / "roles"))
    result = subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local", str(path)],
                            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.mark.parametrize("changed,active_rc,restarted", [
    (True, 0, True),       # app changed, guard running: restart
    (True, 3, False),      # app changed, guard inactive (mode off): never started
    (False, 0, False),     # nothing changed (second make deploy): no handler, changed=0
    (False, 3, False),
])
def test_deploy_handler_wiring(tmp_path, changed, active_rc, restarted):
    out = run_deploy_play(tmp_path, changed, active_rc)
    assert ("GUARD RESTARTED" in out) is restarted, out


def test_deploy_handler_respects_restart_on_deploy_false(tmp_path):
    assert "GUARD RESTARTED" not in run_deploy_play(tmp_path, True, 0, restart_on_deploy=False)
