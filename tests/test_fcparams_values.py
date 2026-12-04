"""fc-params building blocks: value types and the exact comparison, the .param text, backups, settings, the pure plan logic."""

import json
import math
import random
import struct
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from swarm.fcparams import backup, engine, settings, values
from swarm.fcparams.client import Param
from swarm.fcparams.errors import Refused, UsageError

INT8, UINT8, INT16, INT32, UINT32, REAL32, REAL64 = 2, 1, 4, 6, 5, 9, 10


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


# ---- values ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [(5, 5), (5.5, 5.5), ("7", 7), (" 7 ", 7), ("1.5", 1.5), ("-3", -3), ("1e-3", 0.001)])
def test_parse_number(raw, expected):
    assert values.parse_number(raw) == expected


@pytest.mark.parametrize("raw", [True, False, None, "abc", "", "nan", "inf", float("nan"), float("inf"), [1], {"a": 1}, b"1"])
def test_parse_number_rejects(raw):
    with pytest.raises(values.InvalidValue):
        values.parse_number(raw)


def test_normalise_by_type():
    assert values.normalise(INT8, 50.0) == 50 and isinstance(values.normalise(INT8, 50.0), int)
    assert values.normalise(INT8, "-128") == -128
    assert values.normalise(REAL32, 0.1) == f32(0.1) != 0.1
    assert values.normalise(REAL64, 0.1) == 0.1
    for bad in (1.5, 128, -129):
        with pytest.raises(values.InvalidValue):
            values.normalise(INT8, bad)
    with pytest.raises(values.InvalidValue):
        values.normalise(UINT8, -1)
    with pytest.raises(values.InvalidValue):
        values.normalise(REAL32, 1e39)
    with pytest.raises(values.InvalidValue):
        values.normalise(99, 1)


def test_values_equal_per_type():
    assert values.values_equal(INT16, 2.0, 2) and not values.values_equal(INT16, 3.0, 2)
    assert values.values_equal(INT16, float("inf"), 2) is False
    assert values.values_equal(REAL32, f32(0.1), values.normalise(REAL32, 0.1))
    assert not values.values_equal(REAL32, 0.1 + 1e-7, values.normalise(REAL32, 0.1))
    assert values.values_equal(REAL32, f32(0.1), 0.1)  # also with a wanted value that was not rounded yet
    assert values.values_equal(REAL32, float("nan"), float("nan"))
    assert values.values_equal(REAL64, 0.1, 0.1) and not values.values_equal(REAL64, f32(0.1), 0.1)


def _random_floats(count=2000):
    rng = random.Random(20261204)
    for _ in range(count):
        yield rng.choice([rng.uniform(-1, 1), rng.uniform(-1e4, 1e4), rng.uniform(-3e38, 3e38), rng.randint(-10**6, 10**6) / 100])


def test_a_float32_parameter_always_compares_equal_to_what_the_fc_stores():
    for wanted in _random_floats():
        stored = f32(wanted)  # what the FC reports back after the write
        assert values.values_equal(REAL32, stored, values.normalise(REAL32, wanted)), wanted


def test_an_int32_parameter_compares_exactly():
    rng = random.Random(7)
    for _ in range(2000):
        wanted = rng.randint(-(2**24), 2**24)  # float32 carries these exactly
        assert values.values_equal(INT32, float(wanted), values.normalise(INT32, wanted))
        assert not values.values_equal(INT32, float(wanted) + 1, values.normalise(INT32, wanted))


@pytest.mark.parametrize("ptype,value,text", [
    (REAL32, 0.1, "0.1"), (REAL32, 1.5, "1.5"), (REAL32, 50.0, "50"), (REAL32, 0.0, "0"), (REAL32, -0.25, "-0.25"),
    (REAL32, 1e-5, "0.00001"), (REAL32, 1e10, "10000000000"), (REAL32, 100.0, "100"), (REAL32, 16777216.0, "16777216"),
    (REAL32, float("nan"), "nan"), (REAL32, float("inf"), "inf"),
    (INT16, 1.0, "1"), (INT32, -70000.0, "-70000"), (UINT32, 4e9, "4000000000"), (REAL64, 0.1, "0.1"),
])
def test_format_value(ptype, value, text):
    assert values.format_value(ptype, value if ptype != REAL32 or math.isnan(value) or math.isinf(value) else f32(value)) == text


def test_format_value_round_trips_through_float32():
    for value in _random_floats():
        shown = f32(value)
        assert f32(float(values.format_value(REAL32, shown))) == shown, value


def test_json_value_types():
    assert values.json_value(INT8, 2.0) == 2 and isinstance(values.json_value(INT8, 2.0), int)
    assert values.json_value(REAL32, f32(0.1)) == 0.1
    assert values.json_value(REAL32, float("nan")) == "nan"


def test_parse_param_text():
    text = "# comment\n\nA_B,1\nC_D 2.5\nE=3\n  F_G , 4  \n"
    assert values.parse_param_text(text) == {"A_B": "1", "C_D": "2.5", "E": "3", "F_G": "4"}
    for bad in ("only_a_name\n", "A,1\nA,2\n", ",1\n"):
        with pytest.raises(values.InvalidValue):
            values.parse_param_text(bad)


def test_check_name():
    assert values.check_name("EK3_SRC1_POSXY") == "EK3_SRC1_POSXY"
    for bad in ("", "has space", "a" * 17, "semi;colon", "ünï"):
        with pytest.raises(values.InvalidValue):
            values.check_name(bad)


# ---- engine ----------------------------------------------------------------------------------------------------------

def fc_params():
    return {
        "A": Param("A", 1.0, INT8, 0), "B": Param("B", f32(0.5), REAL32, 1), "SYSID_THISMAV": Param("SYSID_THISMAV", 1.0, INT16, 2),
        "SERIAL3_PROTOCOL": Param("SERIAL3_PROTOCOL", 2.0, INT8, 3),
    }


def test_parse_wanted_json_and_text():
    assert engine.parse_wanted('{"A": 1, "B": "0.5"}') == {"A": 1, "B": "0.5"}
    assert engine.parse_wanted("A,1\nB,0.5\n") == {"A": "1", "B": "0.5"}
    assert engine.parse_wanted("") == {}
    for bad in ("{broken", "{}x", "[1]", "A one two\n"):
        with pytest.raises(UsageError):
            engine.parse_wanted(bad)


def test_plan_compares_by_the_fcs_type():
    entries = engine.plan({"A": 1, "B": 0.5}, fc_params())
    assert [e.in_sync for e in entries] == [True, True]
    entries = engine.plan({"A": 2, "B": 0.25}, fc_params())
    assert [(e.name, e.in_sync) for e in entries] == [("A", False), ("B", False)]
    assert entries[1].as_dict() == {"name": "B", "type": "REAL32", "fc": 0.5, "wanted": 0.25}


def test_plan_refuses_unknown_names_and_bad_values_as_a_whole():
    with pytest.raises(Refused) as exc:
        engine.plan({"A": 2, "NOPE": 1, "ALSO_NOPE": 1}, fc_params())
    assert exc.value.reason == "unknown_parameter" and exc.value.extra["unknown"] == ["ALSO_NOPE", "NOPE"]
    with pytest.raises(Refused) as exc:
        engine.plan({"A": 1.5, "B": 1}, fc_params())
    assert exc.value.reason == "invalid_value" and "A:" in str(exc.value)
    with pytest.raises(Refused):
        engine.plan({"A": "x"}, fc_params())


def test_write_order_puts_mav_sysid_last():
    params = {"A": Param("A", 1.0, INT8, 0), "MAV_SYSID": Param("MAV_SYSID", 1.0, INT16, 1), "B": Param("B", 1.0, INT8, 2)}
    entries = engine.plan({"A": 5, "MAV_SYSID": 4, "B": 9}, params)
    assert [e.name for e in engine.write_order(entries)] == ["A", "B", "MAV_SYSID"]


def test_write_order_puts_sysid_last():
    entries = engine.plan({"A": 5, "SYSID_THISMAV": 4, "B": 9}, fc_params())
    assert [e.name for e in engine.write_order(entries)] == ["A", "B", "SYSID_THISMAV"]


def test_reboot_required_uses_the_patterns():
    names = ["SERIAL3_PROTOCOL", "SERIAL3_OPTIONS", "FENCE_ALT_MAX", "RNGFND1_TYPE", "RNGFND1_MIN_CM", "EK3_SRC1_VELXY", "EK3_ENABLE",
             "PRX1_TYPE", "GRIP_ENABLE", "GRIP_TYPE", "FLOW_TYPE", "SYSID_THISMAV", "SERIAL1_BAUD", "serial1_baud"]
    assert engine.reboot_required(names, settings.DEFAULT_REBOOT_PATTERNS) == sorted([
        "SERIAL3_PROTOCOL", "RNGFND1_TYPE", "EK3_SRC1_VELXY", "PRX1_TYPE", "GRIP_ENABLE", "FLOW_TYPE", "SYSID_THISMAV", "SERIAL1_BAUD"])
    assert engine.reboot_required(names, []) == []


def test_format_dump_is_sorted_name_value():
    assert engine.format_dump(fc_params()) == "A,1\nB,0.5\nSERIAL3_PROTOCOL,2\nSYSID_THISMAV,1\n"


# ---- backups ---------------------------------------------------------------------------------------------------------

def at(second, micro=0):
    return datetime(2026, 12, 4, 10, 0, second, micro, tzinfo=UTC)


def test_backup_name_and_content(tmp_path):
    path = backup.write_backup(tmp_path / "b", "drone1", "A,1\n", 5, at(1, 123456))
    assert path.name == "drone1-20261204T100001123Z.param" and path.read_text() == "A,1\n" and path.stat().st_mode & 0o777 == 0o644
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]  # no temp file left


def test_backup_never_overwrites_the_same_millisecond(tmp_path):
    first = backup.write_backup(tmp_path, "drone1", "one\n", 5, at(1))
    second = backup.write_backup(tmp_path, "drone1", "two\n", 5, at(1))
    assert first != second and first.read_text() == "one\n" and second.read_text() == "two\n"


def test_backup_rotation_is_per_host_and_ignores_other_files(tmp_path):
    for second in range(5):
        backup.write_backup(tmp_path, "drone1", f"{second}\n", 3, at(second))
    (tmp_path / "drone2-20200101T000000000Z.param").write_text("x")
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "drone1-manual.param").write_text("x")
    backup.write_backup(tmp_path, "drone1", "5\n", 3, at(6))
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["drone1-20261204T100003000Z.param", "drone1-20261204T100004000Z.param", "drone1-20261204T100006000Z.param",
                    "drone1-manual.param", "drone2-20200101T000000000Z.param", "notes.txt"]


def test_backup_host_name_is_made_safe(tmp_path):
    assert backup.write_backup(tmp_path, "my host/../x", "A,1\n", 3, at(1)).name.startswith("my_host_.._x-")


# ---- settings --------------------------------------------------------------------------------------------------------

def test_defaults_without_any_source():
    st_ = settings.resolve({}, environ={"SWARM_ENV_FILE": "/nonexistent", "FC_PARAMS_ENV_FILE": "/nonexistent"})
    assert (st_.host, st_.port, st_.sysid) == ("127.0.0.1", 14554, 1)
    assert st_.backup_dir == "/var/lib/swarm/fc-params/backups" and st_.backup_keep == 20 and st_.reboot_patterns == settings.DEFAULT_REBOOT_PATTERNS


def test_precedence_flag_environment_tool_env_drone_env(tmp_path):
    (tmp_path / "drone.env").write_text("FC_SYSID=4\nFC_PARAMS_PORT=1\nFC_PARAMS_RETRIES=1\nFC_PARAMS_BACKUP_KEEP=1\n")
    (tmp_path / "tool.env").write_text("FC_PARAMS_PORT=2\nFC_PARAMS_RETRIES=2\nFC_PARAMS_REBOOT_PATTERNS=A_*, B_*\n")
    environ = {"SWARM_ENV_FILE": str(tmp_path / "drone.env"), "FC_PARAMS_ENV_FILE": str(tmp_path / "tool.env"), "FC_PARAMS_RETRIES": "3"}
    got = settings.resolve({}, environ)
    assert (got.sysid, got.port, got.retries, got.backup_keep, got.reboot_patterns) == (4, 2, 3, 1, ("A_*", "B_*"))
    got = settings.resolve({"port": 9, "reboot_pattern": ["X*"], "json": True}, environ)
    assert got.port == 9 and got.reboot_patterns == ("X*",) and got.json is True


@pytest.mark.parametrize("flags", [{"port": 0}, {"port": 65536}, {"sysid": 0}, {"sysid": 255}, {"retries": 0}, {"backup_keep": 0},
                                   {"connect_timeout": 0}, {"read_timeout": -1}, {"heartbeat_max_age": 0}])
def test_invalid_settings(flags):
    with pytest.raises(settings.SettingsError):
        settings.resolve(flags, environ={"SWARM_ENV_FILE": "/nonexistent", "FC_PARAMS_ENV_FILE": "/nonexistent"})


def test_not_a_number_in_the_environment():
    with pytest.raises(settings.SettingsError, match="FC_PARAMS_PORT"):
        settings.resolve({}, environ={"FC_PARAMS_PORT": "x", "SWARM_ENV_FILE": "/nonexistent", "FC_PARAMS_ENV_FILE": "/nonexistent"})


def test_namespace_noise_is_ignored():
    flags = vars(SimpleNamespace(command="diff", names=["A"], port=None, wanted="/x.json"))
    got = settings.resolve(flags, environ={"SWARM_ENV_FILE": "/nonexistent", "FC_PARAMS_ENV_FILE": "/nonexistent"})
    assert got.port == 14554 and got.wanted == "/x.json"


# Bitwise equality also checks signed zero; sample exponents the old uniform samples missed.
@pytest.mark.parametrize("bits", [0, 0x80000000, 1, 0x80000001, 0x00800000, 0x80800000,
                                   0x7f7fffff, 0xff7fffff, 0x33d6bf95, 0xb3d6bf95, 0x374f2040])
def test_finite_float32_dump_and_json_round_trip(bits):
    value = struct.unpack("<f", struct.pack("<I", bits))[0]
    params = {"VALUE": Param("VALUE", value, REAL32, 0)}
    restored = engine.plan(engine.parse_wanted(engine.format_dump(params)), params)[0].wanted
    assert struct.pack("<f", restored) == struct.pack("<I", bits)
    report = json.loads(json.dumps(engine.Entry("VALUE", REAL32, value, value).as_dict()))
    for key in ("fc", "wanted"):
        assert struct.pack("<f", report[key]) == struct.pack("<I", bits)


def test_deterministic_float32_bit_patterns_round_trip():
    rng = random.Random(20261204)
    for _ in range(4000):
        bits = rng.getrandbits(32)
        value = struct.unpack("<f", struct.pack("<I", bits))[0]
        if not math.isfinite(value):
            continue
        text = values.format_value(REAL32, value)
        assert struct.pack("<f", values.parse_number(text)) == struct.pack("<I", bits), hex(bits)
        assert struct.pack("<f", json.loads(json.dumps(values.json_value(REAL32, value)))) == struct.pack("<I", bits)
