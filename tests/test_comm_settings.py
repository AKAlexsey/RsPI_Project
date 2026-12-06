"""swarm.comm.settings: env > esp32.env > drone.env > default, mesh knobs validated like the firmware does (contract §8.1)."""

import pytest

from swarm.comm import settings

KNOB_ENV = {
    "ESP32_MESH_CHANNEL": "6", "ESP32_MESH_TX_POWER_DBM": "12", "ESP32_MESH_STATE_HZ": "8", "ESP32_MESH_STATE_MAX_AGE_MS": "400",
    "ESP32_MESH_PEER_TIMEOUT_MS": "4000", "ESP32_MESH_ANNOUNCE_MS": "1500",
}  # fmt: skip


@pytest.fixture
def files(tmp_path):
    def make(drone="", esp32=""):
        d, e = tmp_path / "drone.env", tmp_path / "esp32.env"
        d.write_text(drone)
        e.write_text(esp32)
        return {"SWARM_ENV_FILE": str(d), "ESP32_ENV_FILE": str(e)}

    return make


def test_the_built_in_defaults_are_the_firmware_defaults(files):
    s = settings.load(files())
    assert s.mesh == settings.MeshConfig(channel=1, tx_power_dbm=8, state_hz=5, state_max_age_ms=500, peer_timeout_ms=3000, announce_ms=1000)
    assert (s.port, s.baud, s.drone_id, s.problems, s.send_mesh_config) == ("/dev/serial0", 115200, None, (), True)


def test_precedence_is_environment_then_esp32_env_then_drone_env(files):
    env = files(drone="ESP32_PORT=/dev/drone\nDRONE_ID=DRONE_4\nESP32_BAUD=57600\n", esp32="ESP32_PORT=/dev/esp32\nESP32_MESH_CHANNEL=3\n")
    s = settings.load(env)
    assert (s.port, s.baud, s.drone_id, s.mesh.channel) == ("/dev/esp32", 57600, "DRONE_4", 3)
    s = settings.load({**env, "ESP32_PORT": "/dev/env", "ESP32_MESH_CHANNEL": "9"})
    assert (s.port, s.mesh.channel) == ("/dev/env", 9)


def test_every_knob_is_read(files):
    s = settings.load({**files(), **KNOB_ENV})
    assert s.mesh.as_fields() == {"channel": 6, "tx_power_dbm": 12, "state_hz": 8, "state_max_age_ms": 400, "peer_timeout_ms": 4000, "announce_ms": 1500}
    assert s.problems == () and s.send_mesh_config


def test_the_env_file_syntax_of_the_role_is_understood(files):
    s = settings.load(files(esp32='# comment\nESP32_MESH_CHANNEL="11"\nESP32_MESH_STATE_HZ=10\n'))
    assert (s.mesh.channel, s.mesh.state_hz) == (11, 10)


@pytest.mark.parametrize("name,value", [("ESP32_MESH_CHANNEL", "x"), ("ESP32_MESH_STATE_HZ", "2.5"), ("ESP32_BAUD", "fast"), ("ESP32_BAUD", "0")])
def test_an_unparsable_value_is_a_settings_error(files, name, value):
    with pytest.raises(settings.SettingsError) as exc:
        settings.load({**files(), name: value})
    assert name in str(exc.value)


@pytest.mark.parametrize("name,value", [
    ("ESP32_MESH_CHANNEL", "14"), ("ESP32_MESH_CHANNEL", "0"), ("ESP32_MESH_TX_POWER_DBM", "21"), ("ESP32_MESH_TX_POWER_DBM", "1"),
    ("ESP32_MESH_STATE_HZ", "11"), ("ESP32_MESH_STATE_MAX_AGE_MS", "99"), ("ESP32_MESH_PEER_TIMEOUT_MS", "10001"), ("ESP32_MESH_ANNOUNCE_MS", "199"),
])  # fmt: skip
def test_an_out_of_range_knob_is_a_problem_and_mesh_config_is_not_sent(files, name, value):
    s = settings.load({**files(), name: value})
    assert not s.send_mesh_config
    assert any(name in p for p in s.problems)


def test_peer_timeout_must_be_at_least_twice_the_announce_period(files):
    ok = settings.load({**files(), "ESP32_MESH_PEER_TIMEOUT_MS": "2000", "ESP32_MESH_ANNOUNCE_MS": "1000"})
    assert ok.send_mesh_config and ok.problems == ()  # exactly 2 x is allowed (firmware: >=)
    bad = settings.load({**files(), "ESP32_MESH_PEER_TIMEOUT_MS": "1999", "ESP32_MESH_ANNOUNCE_MS": "1000"})
    assert not bad.send_mesh_config and "2 x announce_ms" in bad.problems[0]


def test_an_invalid_drone_id_is_a_problem(files):
    s = settings.load({**files(), "DRONE_ID": "drone 1"})
    assert any("DRONE_ID" in p for p in s.problems)
    assert s.send_mesh_config  # the mesh itself is fine
