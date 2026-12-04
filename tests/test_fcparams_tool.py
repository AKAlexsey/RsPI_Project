"""fc-params (swarm.fcparams.cli) against a simulated FC: dump, get, diff, apply, set, the exit codes and the safety rules.

The FC is `fake_fc.FakeFC` behind the pymavlink-shaped connection `FakeConn`; time is fake, so nothing here sleeps. The rules of
task D1 section 3 are proven by the tests named in the RULE table at the end of this module's docstring.

RULE 1 disarmed only          test_apply_refuses_an_armed_fc, test_armed_during_the_apply_stops_before_the_next_write,
                              test_stale_heartbeat_refuses_the_write, test_set_is_refused_while_armed
RULE 2 unknown names          test_unknown_name_refuses_the_whole_apply, test_set_unknown_name_is_refused
RULE 3 backup before write    test_backup_exists_before_the_first_write, test_backup_rotation_keeps_the_newest, test_failing_backup_writes_nothing
RULE 4 read-back              test_readback_mismatch_in_the_echo, test_readback_mismatch_in_the_explicit_read,
                              test_every_write_is_followed_by_an_explicit_read
RULE 5 comparison/idempotency test_apply_then_diff_is_empty
RULE 6 reboot_required        test_reboot_required_is_listed_and_nothing_reboots, test_reboot_flag_*
RULE 7 never arms             test_no_scenario_ever_sends_arm_mode_or_override, test_the_source_has_no_arm_mode_or_override_code
RULE 8 read-only when armed   test_read_only_commands_work_while_armed
"""

import io
import json
import os
import re
import subprocess
import struct
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_fc import INT16, REAL32, FakeClock, FakeFC, build_link, float32, standard_params

from swarm.fcparams import cli, client, link

ROOT = Path(__file__).resolve().parent.parent
BACKUP_NAME = re.compile(r"^drone1-\d{8}T\d{9}Z\.param$")
ALLOWED_SENDS = {
    "heartbeat_send", "param_request_list_send", "param_request_read_send", "param_set_send", "command_long_send",
}


@pytest.fixture
def env(monkeypatch, tmp_path):
    clock = FakeClock()
    monkeypatch.setattr(client, "CLOCK", clock)
    for name in [n for n in os.environ if n.startswith("FC_PARAMS_") or n == "FC_SYSID"]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("SWARM_ENV_FILE", str(tmp_path / "no-drone.env"))
    monkeypatch.setenv("FC_PARAMS_ENV_FILE", str(tmp_path / "no-fc_params.env"))
    monkeypatch.setenv("FC_PARAMS_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(cli, "hostname", lambda: "drone1")
    start = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
    ticks = iter(range(10_000))
    monkeypatch.setattr(cli, "utc_now", lambda: start + timedelta(seconds=next(ticks)))
    return SimpleNamespace(clock=clock, backups=tmp_path / "backups", tmp=tmp_path)


@pytest.fixture
def make_fc(env, monkeypatch):
    def make(params=None, **kwargs):
        fc = FakeFC(env.clock, params if params is not None else standard_params(), **kwargs)
        monkeypatch.setattr(link, "open_link", lambda st: build_link(fc))
        return fc

    return make


@pytest.fixture
def run(env, capsys):
    def call(*args):
        rc = cli.main([str(a) for a in args])
        captured = capsys.readouterr()
        return rc, captured.out, captured.err

    return call


@pytest.fixture
def run_json(run):
    def call(*args):
        rc, out, err = run("--json", *args)
        doc = json.loads(out)  # exactly one JSON document on stdout
        assert doc["exit"] == rc
        return rc, doc, err

    return call


@pytest.fixture
def wanted(env):
    def write(content, name="wanted.json"):
        path = env.tmp / name
        path.write_text(json.dumps(content) if isinstance(content, dict) else content)
        return str(path)

    return write


def backups(env):
    return sorted(p.name for p in env.backups.glob("*.param")) if env.backups.exists() else []


# ---- dump ---------------------------------------------------------------------------------------------------------------

def test_dump_prints_sorted_mission_planner_text(make_fc, run):
    fc = make_fc()
    rc, out, _ = run("dump")
    lines = out.splitlines()
    names = [line.split(",")[0] for line in lines]
    assert rc == 0 and names == sorted(names) and len(lines) == len(fc.names)
    assert {"SYSID_THISMAV,1", "FENCE_ALT_MAX,100", "TEST_REAL,0.5", "TEST_I32,-70000", "TEST_U32,4000000000", "FILL0003,0.75"} <= set(lines)


def test_dump_recovers_lost_indices_one_by_one(make_fc, run):
    fc = make_fc()
    fc.list_drop = {3, 50, 299}
    rc, out, _ = run("dump")
    assert rc == 0 and len(out.splitlines()) == len(fc.names)
    by_index = [args[3] for name, args in fc.sent if name == "param_request_read_send"]
    assert by_index == [3, 50, 299]


def test_dump_retries_a_lost_index_read(make_fc, run):
    fc = make_fc()
    fc.list_drop = {50}
    fc.read_drops = {("i", 50): 2}
    rc, out, _ = run("dump")
    assert rc == 0 and len(out.splitlines()) == len(fc.names)
    assert [args[3] for name, args in fc.sent if name == "param_request_read_send"] == [50, 50, 50]


def test_dump_retries_a_lost_list_request(make_fc, run):
    fc = make_fc()
    fc.list_requests_ignored = 2
    rc, out, _ = run("dump")
    assert rc == 0 and len(out.splitlines()) == len(fc.names)
    assert fc.names_sent().count("param_request_list_send") == 3


def test_dump_with_an_index_that_never_arrives_is_an_error(make_fc, run_json):
    fc = make_fc()
    fc.list_drop = {7}
    fc.never_answer_index = {7}
    rc, doc, err = run_json("dump")
    assert rc == 2 and doc["result"] == "error" and doc["reason"] == "timeout" and "incomplete" in doc["error"]
    assert "incomplete" in err


def test_dump_stops_at_the_total_timeout(make_fc, run_json):
    fc = make_fc()
    fc.list_drop = {7, 8}
    fc.never_answer_index = {7, 8}
    rc, doc, _ = run_json("dump", "--dump-timeout", "3")
    assert rc == 2 and doc["reason"] == "timeout" and "timed out" in doc["error"]


def test_dump_without_any_answer_to_the_list_request(make_fc, run_json):
    fc = make_fc()
    fc.list_requests_ignored = 99
    rc, doc, _ = run_json("dump")
    assert rc == 2 and doc["reason"] == "timeout"
    assert fc.names_sent().count("param_request_list_send") == 5  # --retries


def test_dump_out_file_and_json(make_fc, run, run_json, env):
    fc = make_fc()
    target = env.tmp / "out.param"
    rc, out, _ = run("dump", "--out", target)
    assert rc == 0 and out.strip() == f"{len(fc.names)} parameters written to {target}"
    assert len(target.read_text().splitlines()) == len(fc.names) and not list(env.tmp.glob(".*.tmp"))
    rc, doc, _ = run_json("dump")
    assert rc == 0 and doc["count"] == len(fc.names) and doc["params"]["SYSID_THISMAV"] == 1 and doc["params"]["TEST_REAL"] == 0.5
    assert doc["params"]["FENCE_ALT_MAX"] == 100.0 and isinstance(doc["params"]["TEST_U8"], int)


def test_dump_out_in_a_missing_directory_is_an_error(make_fc, run_json, env):
    make_fc()
    rc, doc, _ = run_json("dump", "--out", env.tmp / "no" / "such" / "out.param")
    assert rc == 2 and doc["reason"] == "write_failed"


# ---- the link ----------------------------------------------------------------------------------------------------------

def test_no_heartbeat_means_the_fc_is_unreachable(make_fc, run_json, wanted):
    fc = make_fc()
    fc.heartbeats = False
    for command in (["dump"], ["get", "SYSID_THISMAV"], ["diff", wanted({"WPNAV_SPEED": 300})], ["set", "WPNAV_SPEED", "300"]):
        rc, doc, _ = run_json(*command)
        assert rc == 2 and doc["reason"] == "unreachable" and "udp 127.0.0.1:14554" in doc["error"]
    assert fc.sets() == []


def test_heartbeat_from_another_sysid_is_not_ours(make_fc, run_json):
    fc = make_fc(sysid=3)
    rc, doc, _ = run_json("dump")
    assert rc == 2 and doc["reason"] == "unreachable" and "[3]" in doc["error"]
    rc, doc, _ = run_json("dump", "--sysid", "3")
    assert rc == 0 and doc["count"] == len(fc.names)


def test_the_gcs_and_onboard_heartbeats_are_ignored(make_fc, run_json):
    fc = make_fc()

    def foreign() -> None:  # the router also forwards other clients' heartbeats: type 18 (onboard), type 6 (GCS), autopilot INVALID
        for mav_type, autopilot in ((18, 8), (6, 8), (2, 8)):
            fc.emit("HEARTBEAT", type=mav_type, autopilot=autopilot, base_mode=81, custom_mode=0, system_status=3, mavlink_version=3)

    fc.heartbeat = foreign  # type: ignore[method-assign]
    rc, doc, _ = run_json("dump")
    assert rc == 2 and doc["reason"] == "unreachable"


def test_the_tool_registers_itself_with_a_heartbeat(make_fc, run):
    fc = make_fc()
    run("dump")
    assert fc.names_sent()[0] == "heartbeat_send"


def test_the_link_is_closed(make_fc, run, monkeypatch):
    fc = make_fc()
    made = []
    real = link.open_link
    monkeypatch.setattr(link, "open_link", lambda st: made.append(build_link(fc)) or made[-1])
    assert real is not None
    run("dump")
    assert made and made[0].conn.closed


# ---- get ---------------------------------------------------------------------------------------------------------------

def test_get_reads_named_values(make_fc, run, run_json):
    make_fc()
    rc, out, _ = run("get", "SYSID_THISMAV", "FENCE_ALT_MAX", "TEST_REAL")
    assert rc == 0 and out.splitlines() == ["SYSID_THISMAV,1", "FENCE_ALT_MAX,100", "TEST_REAL,0.5"]
    rc, doc, _ = run_json("get", "WPNAV_SPEED")
    assert rc == 0 and doc["params"] == {"WPNAV_SPEED": 500.0}


def test_get_of_an_unknown_name_is_refused_and_still_returns_the_known(make_fc, run_json):
    make_fc()
    rc, doc, _ = run_json("get", "SYSID_THISMAV", "NOT_A_PARAM")
    assert rc == 4 and doc["reason"] == "unknown_parameter" and doc["unknown"] == ["NOT_A_PARAM"] and doc["params"] == {"SYSID_THISMAV": 1}


def test_get_of_an_invalid_name_is_refused(make_fc, run_json):
    make_fc()
    rc, doc, _ = run_json("get", "bad name")
    assert rc == 4 and doc["reason"] == "invalid_value"


# ---- rule 8: read-only commands while armed ---------------------------------------------------------------------------

def test_read_only_commands_work_while_armed(make_fc, run, run_json, wanted):
    fc = make_fc(armed=True)
    assert run("dump")[0] == 0
    assert run("get", "SYSID_THISMAV")[0] == 0
    rc, doc, _ = run_json("diff", wanted({"WPNAV_SPEED": 300}))
    assert rc == 3 and doc["count"] == 1
    assert rc == 3 and fc.sets() == [] and fc.commands() == []


# ---- diff and rule 5: the comparison -------------------------------------------------------------------------------

def test_diff_reports_the_parameters_that_differ_and_writes_nothing(make_fc, run, run_json, wanted):
    fc = make_fc()
    path = wanted({"FENCE_ALT_MAX": 1.5, "WPNAV_SPEED": 500, "SYSID_THISMAV": 1, "FLOW_TYPE": 7})
    rc, doc, _ = run_json("diff", path)
    assert rc == 3 and doc["result"] == "diff" and doc["in_sync"] is False and doc["checked"] == 4 and doc["count"] == 2
    assert doc["differences"] == [
        {"name": "FENCE_ALT_MAX", "type": "REAL32", "fc": 100.0, "wanted": 1.5},
        {"name": "FLOW_TYPE", "type": "INT8", "fc": 0, "wanted": 7},
    ]
    assert doc["reboot_required"] == ["FLOW_TYPE"]
    rc, out, _ = run("diff", path)
    assert rc == 3 and out.splitlines() == ["FENCE_ALT_MAX: FC 100, wanted 1.5", "FLOW_TYPE: FC 0, wanted 7", "2 of 4 wanted parameters differ"]
    assert fc.sets() == [] and backups_empty(fc)


def backups_empty(fc):
    return "param_set_send" not in fc.names_sent() and "command_long_send" not in fc.names_sent()


def test_diff_in_sync_exits_zero(make_fc, run_json, wanted):
    make_fc()
    rc, doc, _ = run_json("diff", wanted({"WPNAV_SPEED": 500, "TEST_REAL": 0.5, "TEST_U8": 7}))
    assert rc == 0 and doc["result"] == "ok" and doc["in_sync"] is True and doc["differences"] == []


def test_diff_reads_param_text_and_stdin(make_fc, run_json, wanted, monkeypatch):
    make_fc()
    text = "# from a dump\nWPNAV_SPEED,300\nFLOW_TYPE 1\n\nTEST_REAL=0.25\n"
    rc, doc, _ = run_json("diff", wanted(text, "wanted.param"))
    assert rc == 3 and [d["name"] for d in doc["differences"]] == ["FLOW_TYPE", "TEST_REAL", "WPNAV_SPEED"]
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"WPNAV_SPEED": 300})))
    rc, doc, _ = run_json("diff", "-")
    assert rc == 3 and [d["name"] for d in doc["differences"]] == ["WPNAV_SPEED"]


def test_wanted_file_errors_are_exit_2(make_fc, run_json, wanted, env):
    fc = make_fc()
    for target in (str(env.tmp / "missing.json"), wanted("{not json", "bad.json"), wanted("[1, 2]", "list.json"), wanted("NAME one two three\n", "bad.param"),
                   wanted("TEST_REAL,1\nTEST_REAL,2\n", "dup.param")):
        rc, doc, _ = run_json("diff", target)
        assert rc == 2 and doc["reason"] == "usage", target
    rc, doc, _ = run_json("diff")  # neither an argument nor FC_PARAMS_WANTED
    assert rc == 2 and "no WANTED" in doc["error"]
    assert fc.sets() == []


def test_wanted_default_comes_from_the_settings(make_fc, run_json, wanted, monkeypatch):
    make_fc()
    monkeypatch.setenv("FC_PARAMS_WANTED", wanted({"WPNAV_SPEED": 300}))
    rc, doc, _ = run_json("diff")
    assert rc == 3 and doc["count"] == 1


@pytest.mark.parametrize("name,fc_value,fc_type,wanted_value", [
    ("TEST_REAL", 0.5, REAL32, 0.1),          # 0.1 is not a float32: the FC answers 0.10000000149011612
    ("FENCE_ALT_MAX", 100.0, REAL32, 1.5),
    ("WPNAV_SPEED", 500.0, REAL32, 50),
    ("SYSID_THISMAV", 1, 4, 2),
    ("FILL0001", 0.25, REAL32, "0.7"),         # a numeric string
    ("TEST_U32", 4000000000, 5, 3999999999),
    ("TEST_I32", -70000, 6, -2147483648),
    ("TEST_REAL", 0.5, REAL32, 16777217),     # beyond float32 integer precision: both sides are rounded the same way
])
def test_apply_then_diff_is_empty(make_fc, run, run_json, wanted, monkeypatch, name, fc_value, fc_type, wanted_value):
    fc = make_fc()
    path = wanted({name: wanted_value})
    rc, doc, _ = run_json("apply", path)
    assert rc == 0 and doc["changed"] is True and [w["name"] for w in doc["written"]] == [name]
    assert fc.values[name] == (float32(float(wanted_value)) if fc_type == REAL32 else float(int(wanted_value)))
    if name == "SYSID_THISMAV":  # the drone's FC_SYSID follows the vehicle id (fc_sysid in the inventory)
        monkeypatch.setenv("FC_SYSID", str(wanted_value))
    rc, doc, _ = run_json("diff", path)
    assert rc == 0 and doc["in_sync"] is True, doc
    sets_before = len(fc.sets())
    rc, doc, _ = run_json("apply", path)  # the second apply: nothing to do
    assert rc == 0 and doc["changed"] is False and doc["written"] == [] and doc["backup"] is None
    assert len(fc.sets()) == sets_before


def test_a_value_one_float32_step_away_is_a_difference(make_fc, run_json, wanted):
    fc = make_fc()
    fc.values["TEST_REAL"] = float32(0.1)
    assert run_json("diff", wanted({"TEST_REAL": 0.1}))[0] == 0
    assert run_json("diff", wanted({"TEST_REAL": 0.10000001}))[0] == 3
    assert run_json("diff", wanted({"TEST_REAL": 0.1000001}))[0] == 3


# ---- rule 2 and the value checks ----------------------------------------------------------------------------------

def test_unknown_name_refuses_the_whole_apply(make_fc, run_json, wanted, env):
    fc = make_fc()
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300, "FENCE_ALT_MIN": 1, "NOPE_ZZ": 2}))
    assert rc == 4 and doc["result"] == "refused" and doc["reason"] == "unknown_parameter" and doc["unknown"] == ["FENCE_ALT_MIN", "NOPE_ZZ"]
    assert fc.sets() == [] and backups(env) == [] and fc.values["WPNAV_SPEED"] == 500.0
    rc, doc, _ = run_json("diff", wanted({"NOPE_ZZ": 2}))
    assert rc == 4 and doc["reason"] == "unknown_parameter"


def test_set_unknown_name_is_refused(make_fc, run_json):
    fc = make_fc()
    rc, doc, _ = run_json("set", "NOPE_ZZ", "1")
    assert rc == 4 and doc["unknown"] == ["NOPE_ZZ"] and fc.sets() == []


@pytest.mark.parametrize("name,value", [
    ("FLOW_TYPE", 1.5),               # INT8 with a fraction
    ("FLOW_TYPE", 300),               # INT8 range
    ("TEST_U8", -1),                  # UINT8 range
    ("TEST_REAL", "abc"),
    ("TEST_REAL", True),
    ("TEST_REAL", None),
    ("TEST_REAL", "nan"),
    ("TEST_REAL", 1e300),             # does not fit a float32
    ("bad name", 1),
    ("WAY_TOO_LONG_NAME_X", 1),
])
def test_invalid_values_are_refused_before_any_write(make_fc, run_json, wanted, env, name, value):
    fc = make_fc()
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300, name: value}))
    assert rc == 4 and doc["reason"] == "invalid_value", doc
    assert fc.sets() == [] and backups(env) == []


def test_set_with_an_invalid_value_is_refused(make_fc, run_json):
    fc = make_fc()
    rc, doc, _ = run_json("set", "FLOW_TYPE", "1.5")
    assert rc == 4 and doc["reason"] == "invalid_value" and fc.sets() == []


# ---- rule 1: disarmed only ---------------------------------------------------------------------------------------------

def test_apply_refuses_an_armed_fc(make_fc, run_json, run, wanted, env):
    fc = make_fc(armed=True)
    path = wanted({"WPNAV_SPEED": 300, "FENCE_ALT_MAX": 1.5})
    rc, doc, err = run_json("apply", path)
    assert rc == 4 and doc["result"] == "refused" and doc["reason"] == "armed" and doc["written"] == []
    assert "armed" in err and fc.sets() == [] and backups(env) == []
    assert run("apply", path)[0] == 4
    assert fc.sets() == [] and fc.values["WPNAV_SPEED"] == 500.0 and fc.commands() == []


def test_set_is_refused_while_armed(make_fc, run_json, env):
    fc = make_fc(armed=True)
    rc, doc, _ = run_json("set", "WPNAV_SPEED", "300")
    assert rc == 4 and doc["reason"] == "armed" and fc.sets() == [] and backups(env) == []


def test_armed_during_the_apply_stops_before_the_next_write(make_fc, run_json, wanted):
    fc = make_fc()
    seen = []

    def arm_after_two(fc_, name):
        seen.append(name)
        if len(seen) == 2:
            fc_.arm()

    fc.after_set = arm_after_two
    rc, doc, _ = run_json("apply", wanted({"AVOID_MARGIN": 1, "FENCE_ALT_MAX": 1.5, "TEST_REAL": 9, "WPNAV_SPEED": 300}))
    assert rc == 4 and doc["reason"] == "armed"
    assert [w["name"] for w in doc["written"]] == ["AVOID_MARGIN", "FENCE_ALT_MAX"]
    assert fc.set_names() == ["AVOID_MARGIN", "FENCE_ALT_MAX"]  # the third PARAM_SET was never sent
    assert fc.values["TEST_REAL"] == 0.5 and fc.values["WPNAV_SPEED"] == 500.0


def test_stale_heartbeat_refuses_the_write(make_fc, run_json, wanted, env):
    fc = make_fc()

    def stall(fc_):  # the FC (or the link) goes quiet during the dump
        fc_.heartbeats = False
        fc_.clock.t += 10

    fc.on_list = stall
    rc, doc, err = run_json("apply", wanted({"WPNAV_SPEED": 300}))
    assert rc == 4 and doc["reason"] == "stale_heartbeat" and "no fresh heartbeat" in err
    assert fc.sets() == []


def test_stale_heartbeat_between_two_writes(make_fc, run_json, wanted):
    fc = make_fc()

    def stall(fc_, name):
        fc_.heartbeats = False
        fc_.clock.t += 10

    fc.after_set = stall
    rc, doc, _ = run_json("apply", wanted({"AVOID_MARGIN": 1, "WPNAV_SPEED": 300}))
    assert rc == 4 and doc["reason"] == "stale_heartbeat" and [w["name"] for w in doc["written"]] == ["AVOID_MARGIN"]
    assert fc.set_names() == ["AVOID_MARGIN"]


def test_heartbeat_age_limit_is_a_knob(make_fc, run_json, wanted):
    fc = make_fc()
    fc.on_list = lambda fc_: (setattr(fc_, "heartbeats", False), setattr(fc_.clock, "t", fc_.clock.t + 4))
    assert run_json("apply", wanted({"WPNAV_SPEED": 300}), "--heartbeat-max-age", "2")[0] == 4
    fc.heartbeats = True
    fc.next_beat = fc.clock.t
    fc.on_list = lambda fc_: (setattr(fc_, "heartbeats", False), setattr(fc_.clock, "t", fc_.clock.t + 4))
    # with a 10 s limit the same 4 s silence is fine
    assert run_json("apply", wanted({"WPNAV_SPEED": 300}), "--heartbeat-max-age", "10")[0] == 0


# ---- apply: the write path and rule 4 -----------------------------------------------------------------------------

def test_apply_writes_and_reads_every_value_back(make_fc, run, run_json, wanted):
    fc = make_fc()
    path = wanted({"WPNAV_SPEED": 300, "FENCE_ALT_MAX": 1.5, "AVOID_MARGIN": 1.0, "TEST_U8": 7})
    rc, doc, err = run_json("apply", path)
    assert rc == 0 and doc["result"] == "ok" and doc["changed"] is True and doc["checked"] == 4
    assert doc["written"] == [
        {"name": "AVOID_MARGIN", "from": 2.0, "to": 1.0, "type": "REAL32"},
        {"name": "FENCE_ALT_MAX", "from": 100.0, "to": 1.5, "type": "REAL32"},
        {"name": "WPNAV_SPEED", "from": 500.0, "to": 300.0, "type": "REAL32"},
    ]
    assert doc["reboot_required"] == [] and doc["rebooted"] is False and "backup:" in err
    assert fc.values["WPNAV_SPEED"] == 300.0 and fc.values["FENCE_ALT_MAX"] == 1.5
    # the human form
    fc.values["WPNAV_SPEED"] = 500.0
    rc, out, _ = run("apply", path)
    assert rc == 0 and out.splitlines() == ["wrote WPNAV_SPEED: 500 -> 300 (read back ok)"]


def test_every_write_is_followed_by_an_explicit_read(make_fc, run_json, wanted):
    fc = make_fc()
    run_json("apply", wanted({"WPNAV_SPEED": 300, "FENCE_ALT_MAX": 1.5}))
    calls = [(name, (args[2].decode() if name == "param_set_send" else args[2].decode()))
             for name, args in fc.sent if name in ("param_set_send",) or (name == "param_request_read_send" and args[2])]
    assert calls == [("param_set_send", "FENCE_ALT_MAX"), ("param_request_read_send", "FENCE_ALT_MAX"),
                     ("param_set_send", "WPNAV_SPEED"), ("param_request_read_send", "WPNAV_SPEED")]
    types = {args[2].decode(): args[4] for args in fc.sets()}
    assert types == {"FENCE_ALT_MAX": REAL32, "WPNAV_SPEED": REAL32}  # the FC's own type goes back out


def test_readback_mismatch_in_the_echo(make_fc, run_json, wanted):
    fc = make_fc()
    fc.set_echo = {"FENCE_ALT_MAX": 90.0}
    rc, doc, err = run_json("apply", wanted({"FENCE_ALT_MAX": 1.5, "WPNAV_SPEED": 300}))
    assert rc == 2 and doc["result"] == "error" and doc["reason"] == "readback_mismatch" and doc["parameter"] == "FENCE_ALT_MAX"
    assert "FENCE_ALT_MAX" in doc["error"] and "FENCE_ALT_MAX" in err
    assert fc.set_names() == ["FENCE_ALT_MAX"]  # stops at the first mismatch


def test_readback_mismatch_in_the_explicit_read(make_fc, run_json, wanted):
    fc = make_fc()
    fc.after_set = lambda fc_, name: fc_.values.__setitem__(name, 1.0) if name == "WPNAV_SPEED" else None  # echo fine, then it changes
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300}))
    assert rc == 2 and doc["reason"] == "readback_mismatch" and doc["parameter"] == "WPNAV_SPEED" and "read-back is 1" in doc["error"]


def test_a_missing_read_back_answer_is_an_error(make_fc, run_json, wanted):
    fc = make_fc()
    fc.after_set = lambda fc_, name: fc_.read_drops.update({name: 99})
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300}))
    assert rc == 2 and doc["reason"] == "timeout" and doc["parameter"] == "WPNAV_SPEED" and "read-back" in doc["error"]


def test_a_lost_echo_is_retried_through_the_safety_check(make_fc, run_json, wanted):
    fc = make_fc()
    fc.set_drops = {"WPNAV_SPEED": 1}
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300}))
    assert rc == 0 and fc.set_names() == ["WPNAV_SPEED", "WPNAV_SPEED"] and doc["written"][0]["to"] == 300.0


def test_no_echo_at_all_is_an_error_after_the_retries(make_fc, run_json, wanted):
    fc = make_fc()
    fc.set_drops = {"WPNAV_SPEED": 99}
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300}))
    assert rc == 2 and doc["reason"] == "timeout" and doc["parameter"] == "WPNAV_SPEED"
    assert len(fc.sets()) == 5  # --retries


def test_set_goes_through_the_same_path(make_fc, run_json, run, env):
    fc = make_fc()
    rc, doc, _ = run_json("set", "WPNAV_SPEED", "300")
    assert rc == 0 and doc["written"] == [{"name": "WPNAV_SPEED", "from": 500.0, "to": 300.0, "type": "REAL32"}]
    assert len(backups(env)) == 1 and fc.values["WPNAV_SPEED"] == 300.0
    rc, doc, _ = run_json("set", "WPNAV_SPEED", "300")  # already there: no write, no backup
    assert rc == 0 and doc["changed"] is False and len(backups(env)) == 1 and len(fc.sets()) == 1


def test_changing_sysid_this_mav_is_written_last_and_read_back_from_the_new_id(make_fc, run_json, wanted):
    fc = make_fc()
    rc, doc, _ = run_json("apply", wanted({"SYSID_THISMAV": 3, "WPNAV_SPEED": 300, "FENCE_ALT_MAX": 1.5, "AVOID_MARGIN": 1}))
    assert rc == 0, doc
    assert fc.set_names() == ["AVOID_MARGIN", "FENCE_ALT_MAX", "WPNAV_SPEED", "SYSID_THISMAV"] and fc.sysid == 3
    reads = [args for name, args in fc.sent if name == "param_request_read_send" and args[2] == b"SYSID_THISMAV"]
    assert reads and reads[-1][0] == 3
    # afterwards the FC is reachable as sysid 3 only
    assert run_json("diff", wanted({"SYSID_THISMAV": 3}))[0] == 2
    assert run_json("diff", wanted({"SYSID_THISMAV": 3}), "--sysid", "3")[0] == 0


# ---- rule 3: backups ----------------------------------------------------------------------------------------------------

def test_backup_exists_before_the_first_write(make_fc, run_json, wanted, env):
    fc = make_fc()
    seen = {}

    def first_write(fc_, name):
        seen.setdefault("files", backups(env))
        seen.setdefault("text", (env.backups / backups(env)[0]).read_text() if backups(env) else None)

    fc.on_set = first_write
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300}))
    assert rc == 0 and len(seen["files"]) == 1 and BACKUP_NAME.match(seen["files"][0])
    assert doc["backup"] == str(env.backups / seen["files"][0])
    lines = seen["text"].splitlines()
    assert len(lines) == len(fc.names) and "WPNAV_SPEED,500" in lines  # the dump from before the write
    assert (env.backups / seen["files"][0]).stat().st_mode & 0o777 == 0o644


def test_backup_rotation_keeps_the_newest(make_fc, run_json, wanted, env):
    make_fc()
    for i in range(6):
        assert run_json("apply", wanted({"WPNAV_SPEED": 300 + i}), "--backup-keep", "3")[0] == 0
    files = backups(env)
    assert len(files) == 3 and files == sorted(files)
    assert [f.split("-")[1][:15] for f in files] == ["20261204T100003", "20261204T100004", "20261204T100005"]
    other = env.backups / "drone2-20200101T000000000Z.param"
    other.write_text("X,1\n")  # another host's files are not touched
    assert run_json("apply", wanted({"WPNAV_SPEED": 400}), "--backup-keep", "3")[0] == 0 and other.exists()


def test_failing_backup_writes_nothing(make_fc, run_json, wanted, env, monkeypatch):
    fc = make_fc()
    blocker = env.tmp / "blocker"
    blocker.write_text("a file, not a directory")
    monkeypatch.setenv("FC_PARAMS_BACKUP_DIR", str(blocker / "sub"))
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300}))
    assert rc == 2 and doc["reason"] == "backup_failed" and "nothing was written" in doc["error"]
    assert fc.sets() == [] and fc.values["WPNAV_SPEED"] == 500.0


def test_no_backup_when_nothing_differs(make_fc, run_json, wanted, env):
    make_fc()
    assert run_json("apply", wanted({"WPNAV_SPEED": 500}))[0] == 0
    assert backups(env) == []


# ---- rule 6: reboot ----------------------------------------------------------------------------------------------------

def test_reboot_required_is_listed_and_nothing_reboots(make_fc, run_json, run, wanted):
    fc = make_fc()
    path = wanted({"FLOW_TYPE": 7, "SERIAL2_PROTOCOL": 32, "WPNAV_SPEED": 300, "EK3_SRC1_POSXY": 0})
    rc, doc, err = run_json("apply", path)
    assert rc == 0 and doc["reboot_required"] == ["EK3_SRC1_POSXY", "FLOW_TYPE", "SERIAL2_PROTOCOL"] and doc["rebooted"] is False
    assert fc.commands() == [] and "need an FC reboot" in err and "EK3_SRC1_POSXY, FLOW_TYPE, SERIAL2_PROTOCOL" in err
    assert "command_long_send" not in fc.names_sent()


def test_reboot_flag_sends_only_the_reboot_command(make_fc, run_json, wanted):
    fc = make_fc()
    rc, doc, _ = run_json("apply", wanted({"FLOW_TYPE": 7, "WPNAV_SPEED": 300}), "--reboot")
    assert rc == 0 and doc["rebooted"] is True and doc["reboot_ack"] == 0 and doc["reboot_required"] == ["FLOW_TYPE"]
    assert fc.commands() == [246] and fc.rebooted
    args = [a for n, a in fc.sent if n == "command_long_send"][0]
    assert args[1] == 1 and args[3] == 0 and args[4] == 1 and set(args[5:]) == {0}  # autopilot comp, p1 = 1 (reboot autopilot)
    assert fc.names_sent().index("command_long_send") > max(i for i, n in enumerate(fc.names_sent()) if n == "param_set_send")


def test_reboot_flag_does_nothing_when_no_written_parameter_needs_it(make_fc, run_json, wanted):
    fc = make_fc()
    rc, doc, _ = run_json("apply", wanted({"WPNAV_SPEED": 300}), "--reboot")
    assert rc == 0 and doc["rebooted"] is False and fc.commands() == []


def test_reboot_flag_does_nothing_when_nothing_was_written(make_fc, run_json, wanted):
    fc = make_fc()
    fc.values["FLOW_TYPE"] = 7.0
    rc, doc, _ = run_json("apply", wanted({"FLOW_TYPE": 7}), "--reboot")
    assert rc == 0 and doc["changed"] is False and doc["rebooted"] is False and fc.commands() == []


def test_reboot_flag_is_refused_when_the_fc_got_armed(make_fc, run_json, wanted):
    fc = make_fc()
    fc.after_set = lambda fc_, name: fc_.arm()
    rc, doc, _ = run_json("apply", wanted({"FLOW_TYPE": 7}), "--reboot")
    assert rc == 4 and doc["reason"] == "armed" and [w["name"] for w in doc["written"]] == ["FLOW_TYPE"]
    assert fc.commands() == []


def test_reboot_rejected_and_unacknowledged(make_fc, run_json, wanted):
    fc = make_fc()
    fc.ack_result = 4
    rc, doc, _ = run_json("apply", wanted({"FLOW_TYPE": 7}), "--reboot")
    assert rc == 2 and doc["reason"] == "reboot_rejected" and [w["name"] for w in doc["written"]] == ["FLOW_TYPE"]
    fc = make_fc()
    fc.ack_result = None  # the FC reboots before its ACK goes out
    rc, doc, _ = run_json("apply", wanted({"FLOW_TYPE": 7}), "--reboot")
    assert rc == 0 and doc["rebooted"] is True and doc["reboot_ack"] is None


def test_the_role_never_passes_reboot_and_set_has_no_such_flag(make_fc, run):
    make_fc()
    with pytest.raises(SystemExit) as exc:
        cli.main(["set", "FLOW_TYPE", "7", "--reboot"])
    assert exc.value.code == 2


def test_reboot_patterns_are_a_knob(make_fc, run_json, wanted, monkeypatch):
    make_fc()
    path = wanted({"WPNAV_SPEED": 300, "FLOW_TYPE": 7})
    assert run_json("diff", path)[1]["reboot_required"] == ["FLOW_TYPE"]
    monkeypatch.setenv("FC_PARAMS_REBOOT_PATTERNS", "WPNAV_*, NOTHING")
    assert run_json("diff", path)[1]["reboot_required"] == ["WPNAV_SPEED"]
    assert run_json("diff", path, "--reboot-pattern", "FLOW_*", "--reboot-pattern", "WPNAV_S*")[1]["reboot_required"] == ["FLOW_TYPE", "WPNAV_SPEED"]


# ---- rule 7: never arms --------------------------------------------------------------------------------------------------

def _scenarios(make_fc, wanted):
    """Each scenario runs some commands against a differently misbehaving FC."""
    def plain(fc):
        return [["dump"], ["get", "SYSID_THISMAV"], ["diff", wanted({"WPNAV_SPEED": 300})], ["set", "WPNAV_SPEED", "300"],
                ["apply", wanted({"FLOW_TYPE": 7, "FENCE_ALT_MAX": 1.5}), "--reboot"]]

    def armed(fc):
        fc.armed = True
        return plain(fc)

    def mismatch(fc):
        fc.set_echo = {"WPNAV_SPEED": 1.0}
        return plain(fc)

    def arm_midway(fc):
        fc.after_set = lambda fc_, name: fc_.arm()
        return plain(fc)

    def silent(fc):
        fc.heartbeats = False
        return plain(fc)

    def lossy(fc):
        fc.list_drop = {1, 2, 3}
        fc.set_drops = {"WPNAV_SPEED": 2}
        return plain(fc)

    return {"plain": plain, "armed": armed, "mismatch": mismatch, "arm_midway": arm_midway, "silent": silent, "lossy": lossy}


@pytest.mark.parametrize("scenario", ["plain", "armed", "mismatch", "arm_midway", "silent", "lossy"])
def test_no_scenario_ever_sends_arm_mode_or_override(scenario, make_fc, run, wanted):
    fc = make_fc()
    for command in _scenarios(make_fc, wanted)[scenario](fc):
        run(*command)
        fc.armed = fc.armed if scenario in ("armed", "arm_midway") else False
    names = set(fc.names_sent())
    assert names <= ALLOWED_SENDS, names - ALLOWED_SENDS
    for forbidden in ("set_mode_send", "rc_channels_override_send", "manual_control_send", "mission_item_send", "set_position_target_local_ned_send"):
        assert forbidden not in names
    # the only command ever sent is the reboot (--reboot was given on the last command), never with an armed or silent FC
    assert set(fc.commands()) <= {246}
    assert 400 not in fc.commands() and 176 not in fc.commands()  # MAV_CMD_COMPONENT_ARM_DISARM, MAV_CMD_DO_SET_MODE
    if scenario in ("armed", "arm_midway", "silent"):
        assert fc.commands() == []


def test_the_source_has_no_arm_mode_or_override_code():
    text = "\n".join(path.read_text() for path in (ROOT / "app/swarm/fcparams").glob("*.py"))
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    for token in ("ARM_DISARM", "arm_disarm", "set_mode", "SET_MODE", "rc_channels_override", "RC_CHANNELS_OVERRIDE", "manual_control", "arducopter_arm"):
        assert token not in code, token
    sends = set(re.findall(r"\.mav\.(\w+)\(", code))
    assert sends <= ALLOWED_SENDS, sends


# ---- command line ------------------------------------------------------------------------------------------------------

def test_options_work_before_and_after_the_command(make_fc, run):
    make_fc()
    for args in (("--json", "get", "SYSID_THISMAV"), ("get", "SYSID_THISMAV", "--json"), ("--port", "14554", "get", "--json", "SYSID_THISMAV")):
        rc, out, _ = run(*args)
        assert rc == 0 and json.loads(out)["params"] == {"SYSID_THISMAV": 1}


def test_a_command_is_required_and_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    assert "Exit codes" in capsys.readouterr().out


def test_settings_errors_are_exit_2(make_fc, run_json):
    make_fc()
    for flags in (["--port", "70000"], ["--sysid", "255"], ["--sysid", "0"], ["--retries", "0"], ["--dump-timeout", "0"]):
        rc, doc, _ = run_json(*flags, "get", "SYSID_THISMAV")
        assert rc == 2 and doc["reason"] == "usage", flags


def test_the_flag_wins_over_the_environment_and_the_env_files(make_fc, run, env, monkeypatch):
    seen = {}

    def spy(st):
        seen["port"], seen["sysid"] = st.port, st.sysid
        raise RuntimeError("stop")

    make_fc()
    monkeypatch.setattr(link, "open_link", spy)
    (env.tmp / "drone.env").write_text("FC_SYSID=4\nFC_PARAMS_PORT=14000\n")
    (env.tmp / "fc_params.env").write_text("FC_PARAMS_PORT=14100\n")
    monkeypatch.setenv("SWARM_ENV_FILE", str(env.tmp / "drone.env"))
    monkeypatch.setenv("FC_PARAMS_ENV_FILE", str(env.tmp / "fc_params.env"))
    for args, expected in ((("get", "X"), (14100, 4)), (("--port", "14200", "get", "X"), (14200, 4))):
        with pytest.raises(RuntimeError):
            run(*args)
        assert (seen["port"], seen["sysid"]) == expected
    monkeypatch.setenv("FC_PARAMS_PORT", "14300")
    with pytest.raises(RuntimeError):
        run("get", "X")
    assert seen["port"] == 14300


def test_python_dash_m_runs_without_pymavlink():
    result = subprocess.run([sys.executable, "-m", "swarm.fcparams", "--help"], cwd=ROOT, text=True, capture_output=True,
                            env={**os.environ, "PYTHONPATH": str(ROOT / "app")}, timeout=60)
    assert result.returncode == 0 and "fc-params" in result.stdout


def test_the_default_reboot_patterns_are_the_documented_list():
    from swarm.fcparams import settings

    assert settings.DEFAULT_REBOOT_PATTERNS == (
        "SERIAL*_PROTOCOL", "SERIAL*_BAUD", "FLOW_TYPE", "RNGFND*_TYPE", "PRX*_TYPE", "GRIP_ENABLE", "EK3_SRC*", "MAV_SYSID",
        "SYSID_THISMAV")


def test_link_factory_uses_the_b4_api_with_component_194(monkeypatch):
    calls = {}
    fake = SimpleNamespace(
        COMPONENT_PARAMS=194,
        connect=lambda mode, host, port, **kwargs: calls.update(mode=mode, host=host, port=port, **kwargs) or "CONN",
        send_heartbeat=lambda conn: calls.update(beat=conn),
        is_autopilot_heartbeat=lambda msg: True,
    )
    monkeypatch.setitem(sys.modules, "swarm.mavlink_link", fake)
    monkeypatch.setattr("swarm.mavlink_link", fake, raising=False)
    from swarm.fcparams import settings

    st = settings.resolve({"port": 14554}, environ={})
    opened = link.open_link(st)
    assert calls == {"mode": "udpout", "host": "127.0.0.1", "port": 14554, "component": 194, "source_system": st.sysid}
    opened.send_heartbeat()
    assert calls["beat"] == "CONN" and opened.is_autopilot_heartbeat(object())


def test_arducopter_4_7_names_the_vehicle_id_mav_sysid(make_fc, run_json, wanted):
    """drone1 runs 4.7.3: the id is MAV_SYSID (SYSID_THISMAV is gone). Same rules: written last, read back from the new id, reboot flagged."""
    params = standard_params()
    del params["SYSID_THISMAV"]
    params["MAV_SYSID"] = (1, INT16)
    fc = make_fc(params)
    rc, doc, _ = run_json("apply", wanted({"MAV_SYSID": 3, "FENCE_ALT_MAX": 1.5, "AVOID_MARGIN": 1}))
    assert rc == 0, doc
    assert fc.set_names() == ["AVOID_MARGIN", "FENCE_ALT_MAX", "MAV_SYSID"] and fc.sysid == 3
    assert doc["reboot_required"] == ["MAV_SYSID"]
    reads = [args for name, args in fc.sent if name == "param_request_read_send" and args[2] == b"MAV_SYSID"]
    assert reads and reads[-1][0] == 3
    assert run_json("diff", wanted({"MAV_SYSID": 3}), "--sysid", "3")[0] == 0


def test_the_old_sysid_name_is_refused_on_a_4_7_fc(make_fc, run_json, wanted):
    params = standard_params()
    del params["SYSID_THISMAV"]
    params["MAV_SYSID"] = (1, INT16)
    fc = make_fc(params)
    rc, doc, _ = run_json("apply", wanted({"SYSID_THISMAV": 1}))
    assert rc == 4 and doc["reason"] == "unknown_parameter" and doc["unknown"] == ["SYSID_THISMAV"] and fc.set_names() == []


@pytest.mark.parametrize("value", [1e-7, -1e-7, 1.234567e-5, -1.234567e-5, 2**-149, -2**-149,
                                   2**-126, -2**-126, 3.4028234663852886e38, -3.4028234663852886e38, -0.0])
def test_backup_restores_exact_float32(make_fc, run_json, value):
    original = float32(value)
    fc = make_fc({"VALUE": (original, REAL32)})
    rc, dump, _ = run_json("dump")
    assert rc == 0
    assert struct.pack("<f", dump["params"]["VALUE"]) == struct.pack("<f", original)
    rc, changed, _ = run_json("set", "VALUE", "2")
    assert rc == 0 and fc.values["VALUE"] == 2
    assert struct.pack("<f", changed["written"][0]["from"]) == struct.pack("<f", original)
    rc, restored, _ = run_json("apply", changed["backup"])
    assert rc == 0 and restored["changed"] is True
    assert struct.pack("<f", fc.values["VALUE"]) == struct.pack("<f", original)
    assert run_json("diff", changed["backup"])[0] == 0


@pytest.mark.parametrize("param_name", ["MAV_SYSID", "SYSID_THISMAV"])
@pytest.mark.parametrize("bad", [0, 255, -1, 256])
@pytest.mark.parametrize("command", ["set", "apply"])
def test_invalid_vehicle_id_refuses_before_any_write(make_fc, run_json, wanted, env, param_name, bad, command):
    fc = make_fc({"A": (0.5, REAL32), param_name: (1, INT16)})
    args = ("set", param_name, bad) if command == "set" else ("apply", wanted({"A": 1.5, param_name: bad}))
    rc, doc, _ = run_json(*args)
    assert rc == 4 and doc["reason"] == "invalid_value" and "1..254" in doc["error"]
    assert fc.sets() == [] and backups(env) == [] and fc.sysid == 1 and fc.values["A"] == 0.5
