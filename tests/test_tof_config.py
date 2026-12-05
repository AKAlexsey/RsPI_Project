"""swarm.tof.config: the tof.yaml loader and validator (plan N4 §2, §4)."""

import copy
import math

import pytest
import yaml

from swarm.tof import config as cfg


def sensor(name="front", channel=0, **over):
    base = {
        "name": name, "channel": channel, "enabled": True, "pos_m": [0.05, 0.0, 0.0], "yaw_deg": 0, "pitch_deg": 0, "roll_deg": 0,
        "res": 4, "hz": 15, "fov_deg": [61, 61], "max_range_m": 4.0, "min_range_m": 0.02,
    }  # fmt: skip
    base.update(over)
    return base


def good(**over):
    data = {
        "version": 1, "i2c_bus": 1, "mux_addr": "0x70", "obstacle_band_m": 0.5, "obstacles_hz": 10, "retry_s": 30,
        "init_timeout_s": 30, "init_attempts": 2, "max_i2c_errors": 5,
        "sensors": [sensor("front", 0), sensor("right", 1, yaw_deg=90), sensor("bottom", 5, enabled=False, pitch_deg=-90)],
    }  # fmt: skip
    data.update(over)
    return data


def problems(data):
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.validate(data)
    return exc.value.problems


def test_valid_config_is_parsed_into_typed_values():
    config = cfg.validate(good())
    assert (config.i2c_bus, config.mux_addr, config.obstacles_hz, config.retry_s) == (1, 0x70, 10, 30)
    front = config.sensors[0]
    assert (front.name, front.channel, front.pos_m, front.fov_deg, front.res, front.hz) == ("front", 0, (0.05, 0.0, 0.0), (61.0, 61.0), 4, 15)


def test_disabled_sensors_keep_their_index_and_are_not_in_enabled_sensors():
    config = cfg.validate(good(sensors=[sensor("a", 0), sensor("b", 1, enabled=False), sensor("c", 2)]))
    assert [(s.index, s.name) for s in config.sensors] == [(0, "a"), (1, "b"), (2, "c")]
    assert [(s.index, s.name) for s in config.enabled_sensors] == [(0, "a"), (2, "c")]


def test_mux_address_accepts_int_and_hex_string():
    assert cfg.validate(good(mux_addr=0x71)).mux_addr == 0x71
    assert cfg.validate(good(mux_addr="0x72")).mux_addr == 0x72
    assert any("mux_addr" in p for p in problems(good(mux_addr="banana")))
    assert any("mux_addr" in p for p in problems(good(mux_addr=0x200)))


def test_parse_reads_yaml_text():
    config = cfg.parse(yaml.safe_dump(good()))
    assert len(config.sensors) == 3


@pytest.mark.parametrize("res", [3, 5, 16, "4", None, 4.5])
def test_res_must_be_4_or_8(res):
    data = good()
    data["sensors"][0]["res"] = res
    assert any("res" in p for p in problems(data))


@pytest.mark.parametrize(("res", "hz", "ok"), [(4, 60, True), (4, 61, False), (8, 15, True), (8, 16, False), (4, 1, True), (4, 0, False), (8, -1, False)])
def test_hz_limits_depend_on_the_resolution(res, hz, ok):
    data = good()
    data["sensors"][0].update(res=res, hz=hz)
    if ok:
        assert cfg.validate(data).sensors[0].hz == hz
    else:
        assert any("hz" in p for p in problems(data))


def test_channels_must_be_unique_across_enabled_and_disabled_sensors():
    data = good(sensors=[sensor("a", 2), sensor("b", 2, enabled=False)])
    assert any("channel 2 is already used by a" in p for p in problems(data))


@pytest.mark.parametrize("channel", [-1, 8, 1.5, "0", True])
def test_channel_range(channel):
    data = good()
    data["sensors"][0]["channel"] = channel
    assert any("channel" in p for p in problems(data))


def test_names_must_be_unique_and_non_empty():
    assert any("name 'a' is already used" in p for p in problems(good(sensors=[sensor("a", 0), sensor("a", 1)])))
    assert any("name" in p for p in problems(good(sensors=[sensor("", 0)])))


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, "x", None])
def test_angles_must_be_finite_numbers(value):
    for key in ("yaw_deg", "pitch_deg", "roll_deg"):
        data = good()
        data["sensors"][0][key] = value
        assert any(key in p for p in problems(data))


def test_pose_ranges():
    for key, value in (("yaw_deg", 181), ("yaw_deg", -181), ("pitch_deg", 91), ("pitch_deg", -91)):
        data = good()
        data["sensors"][0][key] = value
        assert any(key in p for p in problems(data))
    data = good()
    data["sensors"][0].update(yaw_deg=-180, pitch_deg=90, roll_deg=720)
    assert cfg.validate(data).sensors[0].pitch_deg == 90


@pytest.mark.parametrize("pos", [[0, 0], [0, 0, 0, 0], "front", [0, 0, math.nan], [0, 0, "x"], None])
def test_pos_m_is_three_finite_numbers(pos):
    data = good()
    data["sensors"][0]["pos_m"] = pos
    assert any("pos_m" in p for p in problems(data))


@pytest.mark.parametrize("fov", [[61], [61, 61, 61], [0, 61], [61, 181], [-5, 61], [math.nan, 61], 61, None])
def test_fov_is_two_values_in_0_to_180(fov):
    data = good()
    data["sensors"][0]["fov_deg"] = fov
    assert any("fov_deg" in p for p in problems(data))


def test_range_limits():
    for key, value in (("max_range_m", 0), ("max_range_m", -1), ("max_range_m", math.inf), ("min_range_m", -0.1)):
        data = good()
        data["sensors"][0][key] = value
        assert any(key in p for p in problems(data))
    data = good()
    data["sensors"][0].update(min_range_m=5, max_range_m=4)
    assert any("min_range_m" in p and "below" in p for p in problems(data))


def test_unknown_keys_are_rejected_at_every_level():
    assert any("unknown key 'colour'" in p for p in problems(good(colour="red")))
    data = good()
    data["sensors"][1]["yaw"] = 90  # a typo for yaw_deg must not be ignored
    found = problems(data)
    assert any("unknown key 'yaw'" in p for p in found)


def test_missing_keys_are_reported_by_name():
    data = good()
    del data["sensors"][0]["roll_deg"]
    del data["retry_s"]
    found = problems(data)
    assert any("missing key 'roll_deg'" in p for p in found)
    assert any("missing key 'retry_s'" in p for p in found)


def test_all_problems_are_reported_at_once():
    data = good()
    data["sensors"][0]["res"] = 5
    data["sensors"][1]["hz"] = 99
    data["obstacle_band_m"] = -1
    assert len(problems(data)) >= 3


@pytest.mark.parametrize(
    ("key", "value"),
    [("version", 2), ("version", True), ("i2c_bus", -1), ("obstacle_band_m", 0), ("obstacles_hz", 0), ("obstacles_hz", 61), ("retry_s", 0),
     ("init_timeout_s", 0), ("init_attempts", 0), ("init_attempts", 9), ("max_i2c_errors", 0), ("sensors", "x"), ("sensors", None)],
)  # fmt: skip
def test_top_level_values(key, value):
    assert any(key in p for p in problems(good(**{key: value})))


def test_top_level_must_be_a_mapping_and_yaml_must_parse():
    assert problems([1, 2])[0].startswith("top level must be a mapping")
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.parse("sensors: [unclosed")
    assert "not valid YAML" in exc.value.problems[0]
    with pytest.raises(cfg.ConfigError):
        cfg.parse("")


def test_no_enabled_sensor_is_a_valid_config():
    assert cfg.validate(good(sensors=[sensor("a", 0, enabled=False)])).enabled_sensors == ()


def test_the_input_is_not_modified():
    data = good()
    before = copy.deepcopy(data)
    cfg.validate(data)
    assert data == before


def test_load_missing_file_names_the_path(tmp_path):
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.load(tmp_path / "nope.yaml")
    assert "nope.yaml" in exc.value.problems[0] and "does not exist" in exc.value.problems[0]


def test_cli_exit_codes_and_output(tmp_path, capsys):
    path = tmp_path / "tof.yaml"
    path.write_text(yaml.safe_dump(good()))
    assert cfg.main(["--file", str(path)]) == 0
    out = capsys.readouterr().out
    assert "valid:" in out and "3 sensors, 2 enabled" in out and "bottom" in out and "NO" in out
    assert cfg.main(["--file", str(path), "--quiet"]) == 0
    assert capsys.readouterr().out == ""
    bad = good()
    bad["sensors"][0]["res"] = 5
    path.write_text(yaml.safe_dump(bad))
    assert cfg.main(["--file", str(path)]) == 1
    assert "res" in capsys.readouterr().err
    assert cfg.main(["--file", str(tmp_path / "missing.yaml")]) == 1


def test_default_path_follows_the_environment(monkeypatch):
    monkeypatch.delenv("TOF_CONFIG", raising=False)
    assert cfg.default_path() == "/etc/swarm/tof.yaml"
    monkeypatch.setenv("TOF_CONFIG", "/tmp/x.yaml")
    assert cfg.default_path() == "/tmp/x.yaml"
