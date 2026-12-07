"""track E: U5 - the UWB knobs of swarm-comm: defaults = contract §5, ranges, guard < slot / 2, and the `esp32` role renders the same values."""

import dataclasses
import pathlib

import pytest
import yaml
from test_comm_role import ROOT, load_env, render_env  # noqa: F401  (the role rendering helpers; skipped when ansible is missing)

from swarm.comm import settings

# docs/contracts/uwb_ranging.md §5, written out again here on purpose: a change of a default must change this test too
CONTRACT_DEFAULTS = {
    "enable": True, "channel": 9, "slot_ms": 10, "guard_ms": 2, "sched_ms": 1000, "reply_delay_us": 1500, "ant_delay": 16385,
    "filter_n": 5, "gate_m": 1.0, "max_range_m": 60, "report_hz": 5,
}  # fmt: skip
CONTRACT_RANGES = {
    "channel": (5, 9), "slot_ms": (5, 50), "guard_ms": (1, 10), "sched_ms": (200, 5000), "reply_delay_us": (500, 5000),
    "ant_delay": (15000, 17500), "filter_n": (1, 15), "gate_m": (0.1, 10), "max_range_m": (5, 60), "report_hz": (1, 5),
}  # fmt: skip
ENV_OF = {name: env for env, name, _r in (*settings.UWB_INT_KNOBS, *settings.UWB_FLOAT_KNOBS)}


@pytest.fixture
def files(tmp_path):
    def make(drone="", esp32=""):
        d, e = tmp_path / "drone.env", tmp_path / "esp32.env"
        d.write_text(drone)
        e.write_text(esp32)
        return {"SWARM_ENV_FILE": str(d), "ESP32_ENV_FILE": str(e)}

    return make


def test_the_built_in_defaults_are_the_contract_defaults(files):
    s = settings.load(files())
    assert s.uwb.as_fields() == CONTRACT_DEFAULTS and settings.UwbConfig().as_fields() == CONTRACT_DEFAULTS
    assert s.uwb_require is False and s.problems == () and s.send_uwb_config


def test_every_knob_is_read_from_the_environment(files):
    env = {"ESP32_UWB_ENABLE": "false", "ESP32_UWB_CHANNEL": "5", "ESP32_UWB_SLOT_MS": "20", "ESP32_UWB_GUARD_MS": "3", "ESP32_UWB_SCHED_MS": "500",
           "ESP32_UWB_REPLY_DELAY_US": "2000", "ESP32_UWB_ANT_DELAY": "16000", "ESP32_UWB_FILTER_N": "7", "ESP32_UWB_GATE_M": "0.5",
           "ESP32_UWB_MAX_RANGE_M": "30.5", "ESP32_UWB_REPORT_HZ": "2", "ESP32_UWB_REQUIRE": "true"}  # fmt: skip
    s = settings.load({**files(), **env})
    assert s.uwb.as_fields() == {"enable": False, "channel": 5, "slot_ms": 20, "guard_ms": 3, "sched_ms": 500, "reply_delay_us": 2000, "ant_delay": 16000,
                                 "filter_n": 7, "gate_m": 0.5, "max_range_m": 30.5, "report_hz": 2}  # fmt: skip
    assert s.uwb_require is True and s.problems == ()


def test_the_precedence_is_the_one_of_the_mesh_knobs(files):
    env = files(drone="ESP32_UWB_CHANNEL=5\n", esp32="ESP32_UWB_CHANNEL=9\nESP32_UWB_FILTER_N=3\n")
    assert settings.load(env).uwb.channel == 9 and settings.load(env).uwb.filter_n == 3
    assert settings.load({**env, "ESP32_UWB_CHANNEL": "5"}).uwb.channel == 5


@pytest.mark.parametrize("name", sorted(CONTRACT_RANGES))
def test_each_range_edge_is_accepted_and_one_step_outside_is_a_problem(files, name):
    low, high = CONTRACT_RANGES[name]
    if name == "channel":
        inside, outside = [5, 9], [4, 6, 10]
    else:
        inside, outside = [low, high], [low - (0.01 if isinstance(low, float) else 1), high + (0.01 if isinstance(high, float) else 1)]
    base = settings.UwbConfig(slot_ms=50)  # a long slot: the guard edge (10 ms) stays below slot_ms / 2
    for value in inside:
        cfg = dataclasses.replace(base, **{name: value})
        assert cfg.problems() == [], (name, value)
    for value in outside:
        cfg = dataclasses.replace(base, **{name: value})
        assert any(ENV_OF[name] in p for p in cfg.problems()), (name, value)


def test_a_bad_value_is_a_problem_that_stops_uwb_config_only(files):
    s = settings.load({**files(), "ESP32_UWB_SLOT_MS": "100"})
    assert not s.send_uwb_config and s.send_mesh_config  # the mesh does not care
    assert len(s.problems) == 1 and s.problems[0].startswith("uwb settings:") and "ESP32_UWB_SLOT_MS" in s.problems[0]


@pytest.mark.parametrize("slot,guard,ok", [(10, 4, True), (10, 5, False), (10, 6, False), (5, 2, True), (5, 3, False), (50, 10, True)])
def test_guard_ms_must_be_below_half_a_slot(slot, guard, ok):
    problems = settings.UwbConfig(slot_ms=slot, guard_ms=guard).problems()
    assert (problems == []) is ok
    assert ok or any("slot_ms / 2" in p for p in problems)


@pytest.mark.parametrize("name,value", [("ESP32_UWB_CHANNEL", "nine"), ("ESP32_UWB_GATE_M", "far"), ("ESP32_UWB_GATE_M", "nan"), ("ESP32_UWB_ENABLE", "maybe"),
                                        ("ESP32_UWB_REQUIRE", "2"), ("ESP32_UWB_REPORT_HZ", "2.5")])
def test_an_unparsable_value_is_a_settings_error(files, name, value):
    with pytest.raises(settings.SettingsError, match=name):
        settings.load({**files(), name: value})


@pytest.mark.parametrize("text", ["1", "TRUE", "yes", "On"])
def test_booleans_may_be_spelled_several_ways(files, text):
    assert settings.load({**files(), "ESP32_UWB_REQUIRE": text}).uwb_require is True


def test_the_contract_ranges_are_the_ranges_of_the_service():
    assert {name: r for _e, name, r in (*settings.UWB_INT_KNOBS, *settings.UWB_FLOAT_KNOBS)} == CONTRACT_RANGES


# ---- the role ------------------------------------------------------------------------------------------------------


def role_defaults():
    return yaml.safe_load((ROOT / "roles/esp32/defaults/main.yml").read_text())


def test_the_role_defaults_are_the_service_defaults():
    defaults = role_defaults()
    uwb = {name.removeprefix("esp32_uwb_"): value for name, value in defaults.items() if name.startswith("esp32_uwb_")}
    ranges = uwb.pop("ranges")
    require = uwb.pop("require")
    uwb.pop("verify_listen_s")
    assert uwb == settings.UwbConfig().as_fields() == CONTRACT_DEFAULTS
    assert require is False
    assert {name: tuple(r) for name, r in ranges.items()} == CONTRACT_RANGES


def test_the_rendered_env_passes_the_service_loader_and_carries_every_knob(tmp_path):
    text = render_env(tmp_path)
    loaded = load_env(tmp_path, text)
    assert loaded.uwb == settings.UwbConfig() and loaded.uwb_require is False and loaded.problems == ()
    for env_name in ("ESP32_UWB_ENABLE=true", "ESP32_UWB_CHANNEL=9", "ESP32_UWB_ANT_DELAY=16385", "ESP32_UWB_GATE_M=1.0", "ESP32_UWB_REQUIRE=false"):
        assert env_name in text.splitlines()


def test_a_changed_inventory_value_reaches_the_service(tmp_path):
    knobs = {"esp32_uwb_enable": False, "esp32_uwb_channel": 5, "esp32_uwb_ant_delay": 16100, "esp32_uwb_gate_m": 0.75, "esp32_uwb_require": True,
             "esp32_uwb_report_hz": 3}  # fmt: skip
    loaded = load_env(tmp_path, render_env(tmp_path, knobs))
    assert (loaded.uwb.enable, loaded.uwb.channel, loaded.uwb.ant_delay, loaded.uwb.gate_m, loaded.uwb.report_hz, loaded.uwb_require) == (False, 5, 16100, 0.75, 3, True)


# ---- the asserts of the role (tasks/uwb_checks.yml) ------------------------------------------------------------------------


def assert_uwb(tmp_path, extra):
    from test_comm_role import ANSIBLE_PLAYBOOK, run, variables

    checks = yaml.safe_load((ROOT / "roles/esp32/tasks/uwb_checks.yml").read_text())
    playbook = tmp_path / "uwb_check.yml"
    playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "connection": "local", "tasks": checks}]))
    return run([ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)] + variables(extra, "roles/esp32/defaults/main.yml"), tmp_path)


def test_the_role_accepts_the_uwb_defaults_and_good_overrides(tmp_path):
    assert assert_uwb(tmp_path, None).returncode == 0
    assert assert_uwb(tmp_path, {"esp32_uwb_gate_m": 0.5, "esp32_uwb_max_range_m": 30.5, "esp32_uwb_channel": 5, "esp32_uwb_ant_delay": 16100}).returncode == 0


@pytest.mark.parametrize("name,value", [("channel", 6), ("slot_ms", 4), ("guard_ms", 11), ("sched_ms", 100), ("reply_delay_us", 6000), ("ant_delay", 14999),
                                        ("filter_n", 16), ("gate_m", 10.5), ("max_range_m", 61), ("report_hz", 6), ("report_hz", 2.5), ("channel", True),
                                        ("slot_ms", "10")])  # fmt: skip
def test_the_role_refuses_a_uwb_value_the_firmware_would_refuse(tmp_path, name, value):
    done = assert_uwb(tmp_path, {f"esp32_uwb_{name}": value})
    assert done.returncode != 0 and f"esp32_uwb_{name}" in done.stdout + done.stderr


def test_the_role_refuses_a_guard_that_is_not_below_half_a_slot_and_non_boolean_flags(tmp_path):
    assert assert_uwb(tmp_path, {"esp32_uwb_guard_ms": 5}).returncode != 0
    assert assert_uwb(tmp_path, {"esp32_uwb_guard_ms": 4}).returncode == 0
    assert assert_uwb(tmp_path, {"esp32_uwb_require": "maybe"}).returncode != 0
