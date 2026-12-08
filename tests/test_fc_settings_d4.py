"""The D4 knobs of swarm.fc.settings: defaults, accepted range, rejection of bad values (the service exits 2 on SettingsError)."""

import pytest

from swarm.fc import settings
from tests.fake_fc_stream import make_settings

KNOBS = {
    "FC_SETPOINT_TIMEOUT_S": ("setpoint_timeout_s", 0.5, 0.2, 1.0),
    "FC_SETPOINT_RATE_HZ": ("setpoint_rate_hz", 10.0, 2.0, 50.0),
    "FC_LEASE_TTL_DEFAULT_S": ("lease_ttl_default_s", 1.0, 0.2, 2.0),
    "FC_GRIPPER_ACK_TIMEOUT_S": ("gripper_ack_timeout_s", 2.0, 0.1, 2.0),
}


def test_defaults():
    st = make_settings()
    assert (st.setpoint_timeout_s, st.setpoint_rate_hz, st.lease_ttl_default_s, st.alt_kp, st.gripper_ack_timeout_s) == (
        0.5, 10.0, 1.0, 0.8, 2.0)


@pytest.mark.parametrize("name", KNOBS)
def test_the_bounds_and_a_middle_value_are_accepted(name):
    attr, _, low, high = KNOBS[name]
    for value in (low, high, (low + high) / 2):
        assert getattr(make_settings(**{name: str(value)}), attr) == value


@pytest.mark.parametrize("name", KNOBS)
def test_values_outside_the_range_are_rejected_with_the_variable_name(name):
    _, _, low, high = KNOBS[name]
    for value in (low - 0.01, high + 0.01, 0, -1, 1000):
        with pytest.raises(settings.SettingsError, match=name):
            make_settings(**{name: str(value)})


@pytest.mark.parametrize("name", [*KNOBS, "FC_ALT_KP"])
@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "true", "True", "fast"])
def test_nan_inf_and_text_are_rejected(name, value):
    with pytest.raises(settings.SettingsError, match=name):
        make_settings(**{name: value})


def test_alt_kp_must_be_above_zero_and_at_most_five():
    assert make_settings(FC_ALT_KP="5").alt_kp == 5.0
    assert make_settings(FC_ALT_KP="0.01").alt_kp == 0.01
    for value in ("0", "-0.5", "5.01", "100"):
        with pytest.raises(settings.SettingsError, match="FC_ALT_KP"):
            make_settings(FC_ALT_KP=value)


def test_the_knobs_are_read_from_the_env_file(tmp_path):
    path = tmp_path / "fc.env"
    path.write_text("FC_SETPOINT_TIMEOUT_S=0.8\nFC_ALT_KP=1.5\n")
    st = settings.resolve({"FC_ENV_FILE": str(path), "SWARM_ENV_FILE": "/nonexistent", "FC_SYSID": "1"})
    assert (st.setpoint_timeout_s, st.alt_kp) == (0.8, 1.5)
