"""fc_params role on the laptop (N2a phase 1): the real tasks, templates and verify decisions run against fixtures, no drone.

* the wanted file: merge order sets -> enabled -> host, MAV_SYSID only from fc_sysid, byte-identical rendering;
* the flow (compare / apply / backups) runs the real tasks with a fake `fc-params` wrapper that logs its calls;
* the verify decisions (the `Derive` / `Record` steps) run against registered probe results;
* the shared files: params endpoint 14554, features, site.yml, verify_roles, .gitignore.
"""

import copy
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from swarm.fcparams import settings

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/fc_params"
GROUP_VARS = ROOT / "inventory/group_vars/drones"
PLAYBOOK = Path(sys.executable).with_name("ansible-playbook")


def _load(path):
    return yaml.safe_load(Path(path).read_text())


def _task(name, file="main.yml"):
    for task in _load(ROLE / "tasks" / file):
        if task["name"] == name:
            return copy.deepcopy(task)
    raise KeyError(name)


def _tasks_from(first, file="main.yml"):
    tasks = _load(ROLE / "tasks" / file)
    names = [t["name"] for t in tasks]
    return [copy.deepcopy(t) for t in tasks[names.index(first):]]


def _ansible(tmp_path, tasks, variables, name="play.yml", check=False, expect_ok=True, include_inventory=False):
    """One play on localhost: role defaults (and optionally the inventory's own files), then `variables` as extra vars."""
    files = [str(ROLE / "defaults/main.yml")]
    if include_inventory:
        files += [str(GROUP_VARS / "main.yml"), str(GROUP_VARS / "fc_params.yml")]
    play = [{"name": "case", "hosts": "localhost", "gather_facts": False, "tasks": [
        {"name": "Load the variables", "ansible.builtin.include_vars": {"file": f}} for f in files
    ] + tasks}]
    (tmp_path / name).write_text(yaml.safe_dump(play, sort_keys=False))
    (tmp_path / "extra.json").write_text(json.dumps(variables))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1", ANSIBLE_STDOUT_CALLBACK="default")
    cmd = [str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / name), "-e", f"@{tmp_path / 'extra.json'}"]
    if check:
        cmd.append("--check")
    result = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True, timeout=180)
    if expect_ok:
        assert result.returncode == 0, result.stdout + result.stderr
    return result


def _recap(result):
    match = re.search(r"localhost\s*:\s*ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)", result.stdout)
    assert match, result.stdout + result.stderr
    return dict(zip(("ok", "changed", "unreachable", "failed"), map(int, match.groups())))


ENDPOINTS = [{"name": "swarm", "port": 14551}, {"name": "guard", "port": 14552}, {"name": "tools", "port": 14553},
             {"name": "params", "port": 14554}]
SHARED = {"swarm_user": "akalexsey", "swarm_etc": "/etc/swarm", "swarm_state": "/var/lib/swarm", "swarm_venv": "/opt/swarm/venv",
          "swarm_app_dir": "/opt/swarm/app", "mavlink_router_endpoints": ENDPOINTS}

# ------------------------------------------------------------------------------------------------------------------------
# the wanted file
# ------------------------------------------------------------------------------------------------------------------------

WANTED_TASKS = ["Check the vehicle id and the params endpoint", "Check that fc_sysid is unique across the drones of this play",
                "Check the Matek serial port when the flow_matek set is enabled", "Check the parameter sets", "Merge the wanted parameter values", "Render the wanted parameter file"]


def _wanted_tasks(out):
    tasks = [_task(n) for n in WANTED_TASKS]
    for key in ("owner", "group"):           # the tests do not run as root
        tasks[-1]["ansible.builtin.copy"].pop(key)
    tasks[-1]["register"] = "render"
    return tasks + [{"name": "Render it a second time", "ansible.builtin.copy": copy.deepcopy(tasks[-1]["ansible.builtin.copy"]),
                     "register": "render_again"}] + [{
        "name": "Record the outcome", "ansible.builtin.copy": {
            "dest": str(out) + ".result",
            "content": "{{ {'wanted': fc_params_wanted, 'second_changed': render_again.changed} | to_json }}",
            "mode": "0600"}}]


def _wanted(tmp_path, variables, **kw):
    out = tmp_path / "fc_params.json"
    result = _ansible(tmp_path, _wanted_tasks(out), {**SHARED, "fc_sysid": 1, "fc_params_wanted_path": str(out), **variables}, **kw)
    if result.returncode != 0:
        return result, None, None
    return result, json.loads(out.read_text()), json.loads(Path(str(out) + ".result").read_text())


def test_the_wanted_file_merges_sets_then_enabled_order_then_host(tmp_path):
    variables = {
        "fc_sysid": 3,
        "fc_params_sets": {
            "one": {"A": 1, "B": 1, "C": 1},
            "two": {"B": 2, "D": 2},
            "unused": {"Z": 9},
        },
        "fc_params_enabled_sets": ["one", "two"],
        "fc_params_host": {"C": 30, "E": 5},
    }
    _, text, info = _wanted(tmp_path, variables)
    # a later set wins over an earlier one, the host wins over every set, a set that is not enabled is not in the file
    assert text == {"A": 1, "B": 2, "C": 30, "D": 2, "E": 5, "MAV_SYSID": 3}
    assert info["wanted"] == text


def test_the_order_of_the_enabled_list_decides(tmp_path):
    sets = {"one": {"B": 1}, "two": {"B": 2}}
    assert _wanted(tmp_path, {"fc_params_sets": sets, "fc_params_enabled_sets": ["one", "two"]})[1]["B"] == 2
    assert _wanted(tmp_path, {"fc_params_sets": sets, "fc_params_enabled_sets": ["two", "one"]})[1]["B"] == 1


def test_sysid_this_mav_comes_from_fc_sysid(tmp_path):
    assert _wanted(tmp_path, {"fc_sysid": 7})[1] == {"MAV_SYSID": 7}
    assert _wanted(tmp_path, {"fc_sysid": "7"})[1] == {"MAV_SYSID": 7}   # an int in the file even from a string


def test_a_missing_fc_sysid_fails_and_never_becomes_one(tmp_path):
    """No `default(1)`: a drone without an id must not silently get ArduPilot's default and clash with another drone."""
    out = tmp_path / "fc_params.json"
    variables = {**SHARED, "fc_params_wanted_path": str(out)}              # no fc_sysid at all
    result = _ansible(tmp_path, _wanted_tasks(out), variables, expect_ok=False)
    assert result.returncode != 0 and "fc_sysid must be set" in result.stdout
    assert not out.exists()


@pytest.mark.parametrize("sysid", [0, 255, "", "x", -1], ids=["zero", "gcs", "empty", "text", "negative"])
def test_an_unusable_fc_sysid_fails(tmp_path, sysid):
    result, text, _ = _wanted(tmp_path, {"fc_sysid": sysid}, expect_ok=False)
    assert result.returncode != 0 and text is None


def test_the_params_endpoint_must_exist_exactly_once(tmp_path):
    without = [e for e in ENDPOINTS if e["name"] != "params"]
    twice = ENDPOINTS + [{"name": "params", "port": 14559}]
    for endpoints in (without, twice):
        result, text, _ = _wanted(tmp_path, {"mavlink_router_endpoints": endpoints}, expect_ok=False)
        assert result.returncode != 0 and "endpoint named params" in result.stdout and text is None


def _multi_host(tmp_path, sysids):
    """The two assertions on several hosts in one play (local connection, one fc_sysid per host)."""
    hosts = {name: {"ansible_connection": "local", **({} if sysid is None else {"fc_sysid": sysid})} for name, sysid in sysids.items()}
    (tmp_path / "inventory.yml").write_text(yaml.safe_dump({"all": {"hosts": hosts}}))
    play = [{"name": "case", "hosts": "all", "gather_facts": False,
             "vars": {"mavlink_router_endpoints": ENDPOINTS},
             "tasks": [{"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")},
                       _task(WANTED_TASKS[0]), _task(WANTED_TASKS[1])]}]
    (tmp_path / "multi.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1", ANSIBLE_STDOUT_CALLBACK="default")
    return subprocess.run([str(PLAYBOOK), "-i", str(tmp_path / "inventory.yml"), str(tmp_path / "multi.yml")], cwd=ROOT, env=env,
                          text=True, capture_output=True, timeout=180)


def test_distinct_fc_sysids_across_the_play_hosts_pass(tmp_path):
    result = _multi_host(tmp_path, {"drone1": 1, "drone2": 2, "drone3": "3"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout


def test_a_duplicate_fc_sysid_across_the_play_hosts_fails_and_names_the_drones(tmp_path):
    result = _multi_host(tmp_path, {"drone1": 1, "drone2": 2, "drone3": 2})
    assert result.returncode != 0
    assert "must be unique" in result.stdout and "drone2=2" in result.stdout and "drone3=2" in result.stdout
    assert result.stdout.count("must be unique") >= 1


def test_a_duplicate_is_found_even_when_the_string_and_the_int_differ(tmp_path):
    assert _multi_host(tmp_path, {"drone1": 2, "drone2": "2"}).returncode != 0


def test_the_uniqueness_check_runs_once_for_the_whole_play(tmp_path):
    result = _multi_host(tmp_path, {"drone1": 1, "drone2": 2, "drone3": 3})
    assert result.stdout.count("Check that fc_sysid is unique across the drones of this play") == 1


def test_one_drone_without_fc_sysid_fails_that_drone(tmp_path):
    result = _multi_host(tmp_path, {"drone1": 1, "drone2": None})
    assert result.returncode != 0 and "fc_sysid must be set" in result.stdout


@pytest.mark.parametrize("variables", [
    {"fc_params_sets": {"s": {"MAV_SYSID": 9}}, "fc_params_enabled_sets": ["s"], "fc_sysid": 1},
    {"fc_params_host": {"MAV_SYSID": 9}, "fc_sysid": 1},
    {"fc_params_enabled_sets": ["missing"]},
    {"fc_params_sets": {"s": "not a mapping"}, "fc_params_enabled_sets": ["s"]},
    {"fc_params_host": ["not", "a", "mapping"]},
    {"fc_sysid": "one"},
], ids=["sysid-in-a-set", "sysid-in-the-host-overrides", "unknown-set", "set-not-a-mapping", "host-not-a-mapping", "sysid-not-a-number"])
def test_invalid_parameter_data_fails_before_any_file_is_written(tmp_path, variables):
    result, text, _ = _wanted(tmp_path, variables, expect_ok=False)
    assert result.returncode != 0 and text is None
    assert not (tmp_path / "fc_params.json").exists()


def test_the_same_sysid_in_a_set_is_accepted(tmp_path):
    """Asking for the value fc_sysid already gives is not a second source."""
    assert _wanted(tmp_path, {"fc_params_sets": {"s": {"MAV_SYSID": 2}}, "fc_params_enabled_sets": ["s"], "fc_sysid": 2})[1] == {
        "MAV_SYSID": 2}


def test_rendering_is_byte_identical_and_a_second_render_changes_nothing(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    sets_a = {"s": {"WP_SPD": 50, "FENCE_ALT_MAX": 1.5, "AAA": 0.1}}
    sets_b = {"s": {"AAA": 0.1, "FENCE_ALT_MAX": 1.5, "WP_SPD": 50}}     # same data, another key order
    _, _, info_a = _wanted(a, {"fc_params_sets": sets_a, "fc_params_enabled_sets": ["s"]})
    _, _, info_b = _wanted(b, {"fc_params_sets": sets_b, "fc_params_enabled_sets": ["s"]})
    assert (a / "fc_params.json").read_bytes() == (b / "fc_params.json").read_bytes()
    assert info_a["second_changed"] is False and info_b["second_changed"] is False
    raw = (a / "fc_params.json").read_text()
    assert raw.endswith("}\n") and list(json.loads(raw)) == sorted(json.loads(raw))   # sorted keys, trailing newline


def test_the_inventory_gives_the_indoor_limits_from_the_two_variables(tmp_path):
    _, text, _ = _wanted(tmp_path, {"fc_sysid": 1}, include_inventory=True)
    assert text == {"FENCE_ALT_MAX": 1.5, "MAV_SYSID": 1, "WP_SPD": 0.5}
    _, text, _ = _wanted(tmp_path, {"fc_max_alt_m": 2.0, "fc_max_speed_mps": 0.8}, include_inventory=True)
    assert text["FENCE_ALT_MAX"] == 2.0 and text["WP_SPD"] == 0.8


def test_the_inventory_has_no_n2b_parameters():
    """D1 section 5: FENCE_ENABLE/TYPE/ACTION, LOIT_* and every N2b parameter are not in the file, not even as comments."""
    text = (GROUP_VARS / "fc_params.yml").read_text()
    for forbidden in ("FENCE_ENABLE", "FENCE_TYPE", "FENCE_ACTION", "LOIT_", "GRIP_", "SERVO", "EK3_", "PRX", "AVOID_"):
        assert forbidden not in text
    data = _load(GROUP_VARS / "fc_params.yml")
    assert data["fc_params_enabled_sets"] == ["base", "limits_indoor"]
    assert set(data["fc_params_sets"]["limits_indoor"]) == {"FENCE_ALT_MAX", "WP_SPD"}
    assert data["fc_params_host"] == {}
    limits = data["fc_params_sets"]["limits_indoor"]      # derived from the two variables (100 is only cm per m)
    assert "fc_max_alt_m" in limits["FENCE_ALT_MAX"] and "fc_max_speed_mps" in limits["WP_SPD"]
    assert not isinstance(limits["FENCE_ALT_MAX"], int | float) and not isinstance(limits["WP_SPD"], int | float)


# ------------------------------------------------------------------------------------------------------------------------
# templates
# ------------------------------------------------------------------------------------------------------------------------

def _render(tmp_path, template, variables=None):
    out = tmp_path / template.removesuffix(".j2")
    task = {"name": "Render", "ansible.builtin.template": {"src": str(ROLE / "templates" / template), "dest": str(out), "mode": "0755"}}
    _ansible(tmp_path, [task], {**SHARED, **(variables or {})}, name=f"render-{template}.yml")
    return out


def test_env_file_carries_every_knob_and_matches_what_the_tool_reads(tmp_path):
    text = _render(tmp_path, "fc_params.env.j2", {"mavlink_router_endpoints": ENDPOINTS}).read_text()
    env = dict(line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#"))
    defaults = _load(ROLE / "defaults/main.yml")
    fields = {name for _, name, _ in settings.FIELDS if name != "FC_SYSID"} | {settings.REBOOT_PATTERNS_ENV}
    assert set(env) == fields                                    # every setting of the tool, nothing the tool ignores
    assert env["FC_PARAMS_PORT"] == "14554" and env["FC_PARAMS_HOST"] == "127.0.0.1"
    assert env["FC_PARAMS_WANTED"] == "/etc/swarm/fc_params.json"
    assert env["FC_PARAMS_BACKUP_DIR"] == "/var/lib/swarm/fc-params/backups"
    assert env["FC_PARAMS_BACKUP_KEEP"] == str(defaults["fc_params_backup_keep"])
    assert tuple(env["FC_PARAMS_REBOOT_PATTERNS"].split(",")) == settings.DEFAULT_REBOOT_PATTERNS
    assert "FC_SYSID" not in env                                  # one source: drone.env
    assert text.startswith("# ")


def test_the_role_defaults_equal_the_tool_defaults():
    defaults = _load(ROLE / "defaults/main.yml")
    assert tuple(defaults["fc_params_reboot_patterns"]) == settings.DEFAULT_REBOOT_PATTERNS
    built_in = {name: default for _, name, default in settings.FIELDS}
    inventory = _load(GROUP_VARS / "main.yml")["mavlink_router_endpoints"]
    assert [e["port"] for e in inventory if e["name"] == defaults["fc_params_endpoint_name"]] == [built_in["FC_PARAMS_PORT"]] == [14554]
    assert not isinstance(defaults["fc_params_port"], int)            # no second copy of the number: derived from the endpoints
    assert "mavlink_router_endpoints" in defaults["fc_params_port"]
    assert defaults["fc_params_retries"] == built_in["FC_PARAMS_RETRIES"]
    assert defaults["fc_params_backup_keep"] == built_in["FC_PARAMS_BACKUP_KEEP"]
    assert defaults["fc_params_require_fc"] is False


def test_wrapper_is_valid_bash_runs_the_venv_python_and_refuses_root(tmp_path):
    wrapper = _render(tmp_path, "fc-params.j2")
    assert subprocess.run(["bash", "-n", str(wrapper)]).returncode == 0
    text = wrapper.read_text()
    assert 'exec "${SWARM_VENV}/bin/python" -m swarm.fcparams "$@"' in text
    assert 'SWARM_VENV="/opt/swarm/venv"' in text and "id -u" in text
    assert "--break-system-packages" not in text


def test_wrapper_runs_the_module_with_the_env_files(tmp_path):
    """The wrapper with a fake venv python: PYTHONPATH, the env files and the arguments reach the module."""
    app = tmp_path / "app/swarm/fcparams"
    app.mkdir(parents=True)
    (app / "cli.py").write_text("")
    venv = tmp_path / "venv/bin"
    venv.mkdir(parents=True)
    fake = venv / "python"
    fake.write_text('#!/bin/sh\necho "args=$*"\necho "pp=$PYTHONPATH"\necho "port=$FC_PARAMS_PORT sysid=$FC_SYSID"\n')
    fake.chmod(0o755)
    (tmp_path / "drone.env").write_text("FC_SYSID=4\n")
    (tmp_path / "tool.env").write_text("# comment\nFC_PARAMS_PORT=14554\nFC_SYSID=99\n")
    wrapper = _render(tmp_path, "fc-params.j2", {"swarm_venv": str(tmp_path / "venv"), "swarm_app_dir": str(tmp_path / "app"),
                                                  "fc_params_drone_env_path": str(tmp_path / "drone.env"),
                                                  "fc_params_env_path": str(tmp_path / "tool.env")})
    if os.getuid() == 0:
        pytest.skip("the wrapper refuses root")
    out = subprocess.run([str(wrapper), "diff", "W", "--json"], capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
    assert out.returncode == 0, out.stderr
    assert "args=-m swarm.fcparams diff W --json" in out.stdout
    assert f"pp={tmp_path / 'app'}" in out.stdout
    assert "port=14554 sysid=4" in out.stdout                    # drone.env is loaded first and is not overridden


def test_wrapper_without_the_venv_or_the_tool_exits_2_with_a_hint(tmp_path):
    if os.getuid() == 0:
        pytest.skip("the wrapper refuses root")
    wrapper = _render(tmp_path, "fc-params.j2", {"swarm_venv": str(tmp_path / "no-venv"), "swarm_app_dir": str(tmp_path / "no-app")})
    out = subprocess.run([str(wrapper), "dump"], capture_output=True, text=True)
    assert out.returncode == 2 and "make setup" in out.stderr


# ------------------------------------------------------------------------------------------------------------------------
# the flow, with a fake wrapper
# ------------------------------------------------------------------------------------------------------------------------

DIFF_3 = {"result": "diff", "in_sync": False, "checked": 3, "count": 2, "reboot_required": ["MAV_SYSID"], "exit": 3,
          "differences": [{"name": "FENCE_ALT_MAX", "type": "REAL32", "fc": 1.0, "wanted": 1.5},
                          {"name": "MAV_SYSID", "type": "INT8", "fc": 1, "wanted": 2}]}
DIFF_0 = {"result": "ok", "in_sync": True, "checked": 3, "count": 0, "differences": [], "reboot_required": [], "exit": 0}
APPLY_OK = {"result": "ok", "changed": True, "checked": 3, "reboot_required": ["MAV_SYSID"], "rebooted": False, "exit": 0,
            "backup": "/x/h-1.param", "written": [{"name": "FENCE_ALT_MAX", "from": 1.0, "to": 1.5, "type": "REAL32"},
                                                  {"name": "MAV_SYSID", "from": 1, "to": 2, "type": "INT8"}]}


class Flow:
    """A fake `fc-params` wrapper: logs every call and answers with the fixture files of the case."""

    def __init__(self, tmp_path):
        self.dir = tmp_path
        self.log = tmp_path / "calls.log"
        self.wrapper = tmp_path / "fake-fc-params"
        self.backups = tmp_path / "drone-backups"
        self.fetch = tmp_path / "laptop"
        (tmp_path / "app/swarm/fcparams").mkdir(parents=True)
        (tmp_path / "app/swarm/fcparams/cli.py").write_text("")
        (tmp_path / "venv/bin").mkdir(parents=True)
        (tmp_path / "venv/bin/python").write_text("")
        self.backups.mkdir()
        self.wrapper.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> "{self.log}"\n'
            'cmd="$1"\n'
            f'if [ "$cmd" = diff ]; then cat > "{tmp_path}/diff.stdin"; fi\n'
            f'cat "{tmp_path}/$cmd.out" 2>/dev/null\n'
            f'cat "{tmp_path}/$cmd.err" >&2 2>/dev/null\n'
            f'exit "$(cat "{tmp_path}/$cmd.rc" 2>/dev/null || echo 0)"\n'
        )
        self.wrapper.chmod(0o755)
        self.log.write_text("")

    def answer(self, command, doc=None, rc=0, stderr=""):
        (self.dir / f"{command}.out").write_text(json.dumps(doc) if doc is not None else "")
        (self.dir / f"{command}.rc").write_text(str(rc))
        (self.dir / f"{command}.err").write_text(stderr)

    def backup(self, name="h-20261204T101500123Z.param"):
        (self.backups / name).write_text("MAV_SYSID,1\n")

    def calls(self):
        return [line.split() for line in self.log.read_text().splitlines()]

    def variables(self, **extra):
        return {**SHARED, "fc_params_wrapper_path": str(self.wrapper), "fc_params_wanted_path": str(self.dir / "wanted.json"),
                "swarm_venv": str(self.dir / "venv"), "swarm_app_dir": str(self.dir / "app"),
                "fc_params_backup_dir": str(self.backups), "fc_params_fetch_dir": str(self.fetch),
                "fc_params_wanted": {"MAV_SYSID": 2, "FENCE_ALT_MAX": 1.5, "WP_SPD": 50}, **extra}

    def run(self, check=False, expect_ok=True, **extra):
        tasks = _tasks_from("Check that the fc-params tool can run")
        return _ansible(self.dir, tasks, self.variables(**extra), check=check, expect_ok=expect_ok)


@pytest.fixture
def flow(tmp_path):
    return Flow(tmp_path)


def test_a_real_run_applies_once_warns_about_the_reboot_and_fetches_the_backup(flow):
    flow.answer("diff", DIFF_3, rc=3)
    flow.answer("apply", APPLY_OK)
    flow.backup()
    first = flow.run()
    calls = flow.calls()
    assert [c[0] for c in calls] == ["diff", "apply"]
    assert calls[0] == ["diff", "-", "--json"]
    assert calls[1] == ["apply", str(flow.dir / "wanted.json"), "--json"]
    assert not any("--reboot" in c for c in calls)
    assert json.loads((flow.dir / "diff.stdin").read_text()) == {"FENCE_ALT_MAX": 1.5, "MAV_SYSID": 2, "WP_SPD": 50}
    assert "MAV_SYSID" in first.stdout and "NOT rebooted" in first.stdout
    assert (flow.fetch / "localhost/h-20261204T101500123Z.param").read_text() == "MAV_SYSID,1\n"
    assert _recap(first)["changed"] == 2                          # the apply and the new backup

    # the second run: nothing differs -> no apply, nothing changed, the backup is not fetched again
    flow.answer("diff", DIFF_0)
    flow.log.write_text("")
    second = flow.run()
    assert [c[0] for c in flow.calls()] == ["diff"]
    assert _recap(second)["changed"] == 0


def test_a_new_backup_is_the_only_thing_a_later_run_fetches(flow):
    flow.answer("diff", DIFF_0)
    flow.backup()
    flow.run()
    flow.backup("h-20261204T111500123Z.param")
    again = flow.run()
    assert _recap(again)["changed"] == 1
    assert sorted(p.name for p in (flow.fetch / "localhost").iterdir()) == ["h-20261204T101500123Z.param", "h-20261204T111500123Z.param"]


def test_check_mode_reports_the_differences_and_never_applies_or_fetches(flow):
    flow.answer("diff", DIFF_3, rc=3)
    flow.answer("apply", APPLY_OK)
    flow.backup()
    result = flow.run(check=True)
    assert [c[0] for c in flow.calls()] == ["diff"]
    assert "FENCE_ALT_MAX: FC 1.0, wanted 1.5" in result.stdout and "MAV_SYSID: FC 1, wanted 2" in result.stdout
    assert "MAV_SYSID. The role never reboots" in result.stdout.replace("\n", " ") or "never reboots" in result.stdout
    assert _recap(result)["changed"] == 1
    assert not flow.fetch.exists()


def test_check_mode_with_no_difference_changes_nothing(flow):
    flow.answer("diff", DIFF_0)
    result = flow.run(check=True)
    assert _recap(result)["changed"] == 0 and [c[0] for c in flow.calls()] == ["diff"]


def test_an_armed_fc_fails_the_run_with_a_clear_message(flow):
    flow.answer("diff", DIFF_3, rc=3)
    flow.answer("apply", {"result": "refused", "reason": "armed", "error": "the FC is armed: parameter writes are refused", "exit": 4,
                          "written": []}, rc=4)
    result = flow.run(expect_ok=False)
    assert result.returncode != 0
    text = result.stdout.replace("\n", " ")
    assert "REFUSED" in text and "the FC is armed" in text and "disarm it" in text and "Written before the stop: nothing" in text


def test_a_failure_after_some_writes_names_them(flow):
    flow.answer("diff", DIFF_3, rc=3)
    flow.answer("apply", {"result": "error", "reason": "readback_mismatch", "error": "WP_SPD: wrote 50, the read-back is 40", "exit": 2,
                          "written": [{"name": "FENCE_ALT_MAX"}], "parameter": "WP_SPD"}, rc=2)
    result = flow.run(expect_ok=False)
    text = result.stdout.replace("\n", " ")
    assert "ERROR" in text and "WP_SPD: wrote 50" in text and "FENCE_ALT_MAX" in text


UNREACHABLE = {"result": "error", "reason": "unreachable", "error": "no autopilot heartbeat from sysid 1", "exit": 2}


def test_an_fc_that_does_not_answer_is_a_warning_and_the_run_goes_on(flow):
    flow.answer("diff", UNREACHABLE, rc=2)
    flow.backup()
    result = flow.run()
    assert [c[0] for c in flow.calls()] == ["diff"]
    assert "the parameters were not compared" in result.stdout and "no autopilot heartbeat" in result.stdout
    assert _recap(result)["changed"] == 1                         # only the fetched backup


def test_an_fc_that_does_not_answer_fails_when_it_is_required(flow):
    flow.answer("diff", UNREACHABLE, rc=2)
    result = flow.run(expect_ok=False, fc_params_require_fc=True)
    assert result.returncode != 0 and "fc_params_require_fc is true" in result.stdout.replace("\n", " ")


def test_unknown_parameter_names_fail_the_run_and_are_listed(flow):
    flow.answer("diff", {"result": "refused", "reason": "unknown_parameter", "unknown": ["FENCE_ALT_MAXX"], "exit": 4,
                         "error": "the FC has no parameter FENCE_ALT_MAXX: nothing is written"}, rc=4)
    result = flow.run(expect_ok=False)
    text = result.stdout.replace("\n", " ")
    assert result.returncode != 0 and "FENCE_ALT_MAXX" in text and [c[0] for c in flow.calls()] == ["diff"]


def test_another_tool_error_fails_a_real_run_but_not_a_check(flow):
    flow.answer("diff", {"result": "error", "reason": "timeout", "error": "dump timed out", "exit": 2}, rc=2)
    assert flow.run(expect_ok=False).returncode != 0
    checked = flow.run(check=True)
    assert "dump timed out" in checked.stdout and _recap(checked)["failed"] == 0


def test_without_the_deployed_tool_nothing_is_run(flow):
    flow.answer("diff", DIFF_3, rc=3)
    (flow.dir / "app/swarm/fcparams/cli.py").unlink()
    result = flow.run(check=True)
    assert flow.calls() == [] and "cannot run yet" in result.stdout and _recap(result)["failed"] == 0


def test_the_role_never_passes_reboot():
    for path in (ROLE / "tasks").glob("*.yml"):
        assert "--reboot" not in re.sub(r"(?m)^\s*#.*$|`[^`]*`", "", path.read_text()), path.name   # comments and `quoted hints` only


def test_every_command_task_of_the_role_runs_unprivileged_or_reads_only():
    tasks = _load(ROLE / "tasks/main.yml") + _load(ROLE / "tasks/verify.yml")
    for task in tasks:
        command = task.get("ansible.builtin.command")
        if command and "fc_params_wrapper_path" in json.dumps(command):
            assert task["become"] is False                       # the wrapper refuses root
            if "diff" in command["argv"]:
                assert task["changed_when"] is False and task["check_mode"] is False
            if "apply" in command["argv"]:
                assert "not ansible_check_mode" in task["when"]


# ------------------------------------------------------------------------------------------------------------------------
# verify decisions
# ------------------------------------------------------------------------------------------------------------------------

def _verify_case(files=(True, True), rc=0, doc=None, stderr="", backups=1, require=False):
    stat_results = [{"stat": {"exists": files[0], "size": 10}}, {"stat": {"exists": files[1], "size": 120}}]
    case = {
        "fc_params_verify_stat": {"results": stat_results},
        "fc_params_verify_backups": {"files": [{"path": f"/b/{i}.param"} for i in range(backups)]},
        "fc_params_require_fc": require,
    }
    if all(files):
        case["fc_params_verify_diff"] = {"rc": rc, "stdout": json.dumps(doc) if doc is not None else "", "stderr": stderr}
    else:
        case["fc_params_verify_diff"] = {"skipped": True}
    return case


VERIFY_TASKS = ["Derive the verify facts", "Derive the reachability and the drift", "Record the files check",
                "Record the FC reachability check", "Record the drift check", "Record the backup check"]


def _verify(tmp_path, cases):
    """Every case is its own play; the recorded rows are written out and compared in Python."""
    plays = []
    for index, (name, case) in enumerate(cases):
        plays.append({
            "name": name, "hosts": "localhost", "gather_facts": False,
            "vars": dict(SHARED),
            "tasks": [
                {"ansible.builtin.include_vars": str(ROLE / "defaults/main.yml")},
                {"ansible.builtin.set_fact": {"verify_results": [], **case}},
                *[_task(n, "verify.yml") for n in VERIFY_TASKS],
                {"ansible.builtin.copy": {"dest": str(tmp_path / f"rows-{index}.json"), "content": "{{ verify_results | to_json }}", "mode": "0600"}},
            ],
        })
    (tmp_path / "verify.yml").write_text(yaml.safe_dump(plays, sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "ansible-local"), ANSIBLE_NOCOLOR="1")
    result = subprocess.run([str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / "verify.yml")], cwd=ROOT, env=env,
                            text=True, capture_output=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    return [json.loads((tmp_path / f"rows-{i}.json").read_text()) for i in range(len(cases))]


def test_verify_decisions(tmp_path):
    in_sync = {"result": "ok", "checked": 3, "differences": [], "reboot_required": []}
    drift = {"result": "diff", "checked": 3, "differences": [{"name": "WP_SPD"}, {"name": "FENCE_ALT_MAX"}]}
    unknown = {"result": "refused", "reason": "unknown_parameter", "error": "the FC has no parameter FOO", "unknown": ["FOO"]}
    gone = {"result": "error", "reason": "unreachable", "error": "no autopilot heartbeat from sysid 1 compid 1"}
    cases = [
        ("all fine", _verify_case(rc=0, doc=in_sync)),
        ("drift", _verify_case(rc=3, doc=drift)),
        ("unknown name", _verify_case(rc=4, doc=unknown)),
        ("no FC", _verify_case(rc=2, doc=gone)),
        ("no FC but required", _verify_case(rc=2, doc=gone, require=True)),
        ("tool crashed without JSON", _verify_case(rc=1, doc=None, stderr="Traceback ...")),
        ("wrapper missing", _verify_case(files=(False, True))),
        ("wanted file missing", _verify_case(files=(True, False))),
        ("no backup", _verify_case(rc=0, doc=in_sync, backups=0)),
        ("empty everything", {"fc_params_verify_stat": {"results": [{"stat": {"exists": False}}] * 2}, "fc_params_verify_diff": {"skipped": True},
                              "fc_params_verify_backups": {"msg": "no such dir", "files": []}}),
    ]
    rows = _verify(tmp_path, cases)
    statuses = [[r["status"] for r in group] for group in rows]
    assert statuses == [
        ["PASS", "PASS", "PASS", "PASS"],
        ["PASS", "PASS", "FAIL", "PASS"],
        ["PASS", "PASS", "FAIL", "PASS"],
        ["PASS", "WARN", "WARN", "PASS"],
        ["PASS", "FAIL", "FAIL", "PASS"],
        ["PASS", "WARN", "WARN", "PASS"],
        ["FAIL", "WARN", "WARN", "PASS"],
        ["FAIL", "WARN", "WARN", "PASS"],
        ["PASS", "PASS", "PASS", "WARN"],
        ["FAIL", "WARN", "WARN", "WARN"],
    ]
    assert {r["role"] for group in rows for r in group} == {"fc_params"}
    assert "WP_SPD" in rows[1][2]["detail"] and "FENCE_ALT_MAX" in rows[1][2]["detail"] and "2 of 3" in rows[1][2]["detail"]
    assert "FOO" in rows[2][2]["detail"]
    assert "no autopilot heartbeat" in rows[3][1]["detail"] and "fc_params_require_fc is false" in rows[3][1]["detail"]
    assert "wrapper or wanted file missing" in rows[6][1]["detail"] and "/usr/local/bin/fc-params missing" in rows[6][0]["detail"]
    assert "/etc/swarm/fc_params.json missing" in rows[7][0]["detail"]
    assert [r["check"] for r in rows[0]][1].endswith("udp 127.0.0.1:14554 (endpoint params)")


def test_verify_never_fails_the_play_and_runs_the_probe_unprivileged():
    for task in _load(ROLE / "tasks/verify.yml"):
        for module in ("ansible.builtin.command", "ansible.builtin.stat", "ansible.builtin.find"):
            if module in task:
                assert task.get("check_mode") is False
        if "ansible.builtin.command" in task:
            assert task["become"] is False and task["changed_when"] is False and task["failed_when"] is False


# ------------------------------------------------------------------------------------------------------------------------
# the shared files
# ------------------------------------------------------------------------------------------------------------------------

def test_params_endpoint_is_in_the_inventory_and_the_router_config(tmp_path):
    endpoints = _load(GROUP_VARS / "main.yml")["mavlink_router_endpoints"]
    assert endpoints == [{"name": "swarm", "port": 14551}, {"name": "guard", "port": 14552},
                         {"name": "tools", "port": 14553}, {"name": "params", "port": 14554}]
    router = ROOT / "roles/mavlink_router"
    out = tmp_path / "main.conf"
    task = {"name": "Render", "ansible.builtin.template": {"src": str(router / "templates/main.conf.j2"), "dest": str(out), "mode": "0644"}}
    play = [{"hosts": "localhost", "gather_facts": False, "vars_files": [str(router / "defaults/main.yml")],
             "vars": {**SHARED, "fc_device_symlink": "/dev/fc", "fc_baud": 115200, "mavlink_router_endpoints": endpoints}, "tasks": [task]}]
    (tmp_path / "r.yml").write_text(yaml.safe_dump(play))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "al"), ANSIBLE_NOCOLOR="1")
    done = subprocess.run([str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / "r.yml")], cwd=ROOT, env=env, text=True,
                          capture_output=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    conf = out.read_text()
    assert "[UdpEndpoint params]\nMode = Server\nAddress = 127.0.0.1\nPort = 14554\n" in conf
    assert conf.count("[UdpEndpoint ") == 4 and "0.0.0.0" not in conf


def test_the_endpoint_validation_of_the_router_accepts_the_four_endpoints(tmp_path):
    task = _load(ROOT / "roles/mavlink_router/tasks/main.yml")[0]
    endpoints = _load(GROUP_VARS / "main.yml")["mavlink_router_endpoints"]
    play = [{"hosts": "localhost", "gather_facts": False, "vars_files": [str(ROOT / "roles/mavlink_router/defaults/main.yml")],
             "vars": {**SHARED, "fc_device_symlink": "/dev/fc", "fc_baud": 115200, "mavlink_router_endpoints": endpoints}, "tasks": [task]}]
    (tmp_path / "v.yml").write_text(yaml.safe_dump(play))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / "al"), ANSIBLE_NOCOLOR="1")
    done = subprocess.run([str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / "v.yml")], cwd=ROOT, env=env, text=True,
                          capture_output=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_role_is_wired_into_site_verify_and_gitignore():
    assert _load(GROUP_VARS / "main.yml")["features"]["fc_params"] is True
    site = _load(ROOT / "site.yml")[0]["tasks"]
    names = [t.get("name", "") for t in site]
    entry = site[names.index("Apply role fc_params")]
    assert entry["when"] == "features.fc_params | default(false)" and entry["tags"] == ["fc_params"]
    assert entry["ansible.builtin.import_role"] == {"name": "fc_params"}
    assert names.index("Apply role app_deploy") < names.index("Apply role fc_params") < names.index("Apply role esp32")
    registered = [r for r in _load(ROOT / "roles/verify/defaults/main.yml")["verify_roles"] if r["name"] == "fc_params"]
    assert registered == [{"name": "fc_params", "feature": "fc_params"}]
    assert "backups/" in (ROOT / ".gitignore").read_text().splitlines()
    assert (ROLE / "tasks/verify.yml").is_file() and (ROLE / "meta/main.yml").is_file()


def test_the_wrapper_is_executable_after_rendering(tmp_path):
    wrapper = _render(tmp_path, "fc-params.j2")
    assert wrapper.stat().st_mode & stat.S_IXUSR


def test_the_port_follows_the_params_endpoint_of_the_inventory(tmp_path):
    moved = [{**e, "port": 15000} if e["name"] == "params" else e for e in ENDPOINTS]
    text = _render(tmp_path, "fc_params.env.j2", {"mavlink_router_endpoints": moved}).read_text()
    assert "FC_PARAMS_PORT=15000" in text


# ------------------------------------------------------------------------------------------------------------------------
# the flow_matek set (D2 step 3): defined, not enabled, needs the serial port
# ------------------------------------------------------------------------------------------------------------------------

MATEK = {"SERIAL{matek}_PROTOCOL": 32, "SERIAL{matek}_BAUD": 115, "FLOW_TYPE": 7, "RNGFND1_TYPE": 32}


def test_the_flow_matek_set_is_defined_but_not_enabled():
    data = _load(GROUP_VARS / "fc_params.yml")
    assert data["fc_params_sets"]["flow_matek"] == MATEK
    assert "flow_matek" not in data["fc_params_enabled_sets"]
    assert _load(ROLE / "defaults/main.yml")["fc_params_matek_serial"] is None
    # nothing else of N2b came with it
    assert set(data["fc_params_sets"]) == {"base", "limits_indoor", "flow_matek"}


def test_the_inventory_wanted_file_has_no_matek_parameter(tmp_path):
    _, text, _ = _wanted(tmp_path, {}, include_inventory=True)
    assert not [name for name in text if name.startswith(("SERIAL", "FLOW", "RNGFND"))]


def test_enabling_flow_matek_without_the_serial_fails(tmp_path):
    variables = {"fc_params_sets": {"flow_matek": MATEK}, "fc_params_enabled_sets": ["flow_matek"]}
    result, text, _ = _wanted(tmp_path, variables, expect_ok=False)
    assert result.returncode != 0 and text is None
    assert "fc_params_matek_serial" in result.stdout and "flow_matek" in result.stdout
    assert not (tmp_path / "fc_params.json").exists()


@pytest.mark.parametrize("serial", ["x", 0, -1, 10, "", "3.5"], ids=["text", "zero", "negative", "ten", "empty", "float"])
def test_enabling_flow_matek_with_an_unusable_serial_fails(tmp_path, serial):
    variables = {"fc_params_sets": {"flow_matek": MATEK}, "fc_params_enabled_sets": ["flow_matek"], "fc_params_matek_serial": serial}
    result, text, _ = _wanted(tmp_path, variables, expect_ok=False)
    assert result.returncode != 0 and text is None


def test_enabling_flow_matek_with_a_serial_writes_that_port(tmp_path):
    variables = {"fc_params_sets": {"flow_matek": MATEK}, "fc_params_enabled_sets": ["flow_matek"], "fc_params_matek_serial": 3}
    _, text, _ = _wanted(tmp_path, variables)
    assert text == {"FLOW_TYPE": 7, "MAV_SYSID": 1, "RNGFND1_TYPE": 32, "SERIAL3_BAUD": 115, "SERIAL3_PROTOCOL": 32}


def test_a_defined_but_not_enabled_matek_set_needs_no_serial(tmp_path):
    variables = {"fc_params_sets": {"flow_matek": MATEK, "base": {}}, "fc_params_enabled_sets": ["base"]}
    assert _wanted(tmp_path, variables)[1] == {"MAV_SYSID": 1}


def test_the_flow_matek_names_exist_in_the_4_7_3_baseline_of_drone1():
    """The names the set writes (after the {matek} token) are in the real dump taken on drone1 (kept in backups/, gitignored)."""
    dumps = sorted((ROOT / "backups/fc_params/drone1").glob("baseline-*.param"))
    if not dumps:
        pytest.skip("no drone1 baseline dump on this machine")
    names = {line.split(",")[0] for line in dumps[0].read_text().splitlines()}
    for name in MATEK:
        assert name.replace("{matek}", "3") in names
    assert "MAV_SYSID" in names and "WP_SPD" in names and "FENCE_ALT_MAX" in names
    assert "WPNAV_SPEED" not in names and "SYSID_THISMAV" not in names     # why the sets use the 4.7 names
