"""swarm.fc.safety: argument checks and clamps of set_velocity / set_altitude (contract §4.2 rule 2). Pure functions."""

import math

import pytest

from swarm.bus import BadArg
from swarm.fc import safety
from swarm.fc.safety import Limits

L = Limits(max_speed_mps=0.5, max_climb_mps=0.3, max_alt_m=1.5, max_yaw_rate_dps=45.0)


def vel(forward=0.0, right=0.0, up=0.0, alt=1.0, **extra):
    return safety.velocity({"forward": forward, "right": right, "up": up, **extra}, L, alt)


def test_limits_come_from_the_settings():
    from tests.fake_fc_stream import make_settings
    assert Limits.from_settings(make_settings(FC_MAX_SPEED_MPS="0.8")) == Limits(0.8, 0.3, 1.5, 45.0)


def test_values_inside_the_limits_pass_unchanged():
    applied, clamped = vel(0.3, -0.2, 0.1, yaw_rate=30)
    assert applied == {"forward": 0.3, "right": -0.2, "up": 0.1, "yaw_rate": 30.0} and clamped is False


def test_yaw_rate_defaults_to_zero_and_ints_are_accepted():
    applied, clamped = safety.velocity({"forward": 0, "right": 0, "up": 0}, L, 1.0)
    assert applied == {"forward": 0.0, "right": 0.0, "up": 0.0, "yaw_rate": 0.0} and not clamped
    assert all(type(v) is float for v in applied.values())


@pytest.mark.parametrize("forward,right", [(1.0, 0.0), (0.0, -2.0), (3.0, 4.0), (-0.6, 0.8), (0.4, 0.4)])
def test_the_horizontal_vector_is_scaled_and_keeps_its_direction(forward, right):
    applied, clamped = vel(forward, right)
    assert clamped is True
    assert math.hypot(applied["forward"], applied["right"]) == pytest.approx(0.5)
    assert math.atan2(applied["right"], applied["forward"]) == pytest.approx(math.atan2(right, forward))
    assert applied["forward"] * forward >= 0 and applied["right"] * right >= 0


def test_the_ratio_of_forward_to_right_is_kept():
    applied, _ = vel(3.0, 1.0)
    assert applied["forward"] / applied["right"] == pytest.approx(3.0)


def test_exactly_the_limits_are_not_clamped():
    applied, clamped = vel(0.5, 0.0, 0.3, yaw_rate=45)
    assert clamped is False and applied == {"forward": 0.5, "right": 0.0, "up": 0.3, "yaw_rate": 45.0}
    assert vel(-0.3, 0.4)[1] is False                     # 3-4-5: the norm is exactly 0.5
    assert vel(up=-0.3, yaw_rate=-45)[1] is False


def test_just_over_the_limits_is_clamped():
    assert vel(0.5001)[1] is True and vel(up=0.3001)[1] is True and vel(yaw_rate=45.01)[1] is True


@pytest.mark.parametrize("up,expected", [(1.0, 0.3), (-1.0, -0.3)])
def test_up_is_cut_with_its_sign(up, expected):
    applied, clamped = vel(up=up)
    assert applied["up"] == expected and clamped is True


@pytest.mark.parametrize("rate,expected", [(100, 45.0), (-100, -45.0)])
def test_yaw_rate_is_cut_with_its_sign(rate, expected):
    applied, clamped = vel(yaw_rate=rate)
    assert applied["yaw_rate"] == expected and clamped is True


def test_each_axis_is_clamped_independently():
    applied, clamped = vel(2.0, 0.0, 0.1, yaw_rate=10)
    assert applied == {"forward": 0.5, "right": 0.0, "up": 0.1, "yaw_rate": 10.0} and clamped is True


def test_climbing_at_or_above_the_max_altitude_is_cut_to_zero():
    for alt in (1.5, 1.6):
        applied, clamped = vel(up=0.2, alt=alt)
        assert applied["up"] == 0.0 and clamped is True
    assert vel(up=0.2, alt=1.4999) == ({"forward": 0.0, "right": 0.0, "up": 0.2, "yaw_rate": 0.0}, False)


def test_descending_at_the_max_altitude_is_allowed():
    applied, clamped = vel(up=-0.2, alt=1.5)
    assert applied["up"] == -0.2 and clamped is False


def test_a_climb_with_no_valid_altitude_is_cut_to_zero():
    for alt in (None, math.nan, math.inf):
        applied, clamped = vel(up=0.2, alt=alt)
        assert applied["up"] == 0.0 and clamped is True


def test_descent_and_level_flight_do_not_need_an_altitude():
    applied, clamped = vel(0.2, 0.0, -0.1, alt=None)
    assert applied["up"] == -0.1 and clamped is False
    assert vel(0.2, alt=None)[1] is False


@pytest.mark.parametrize("name", ["forward", "right", "up", "yaw_rate"])
@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, True, False, "0.1", [0.1], {"a": 1}, 10 ** 400])
def test_a_bad_velocity_argument_is_bad_arg_and_names_the_argument(name, bad):
    args = {"forward": 0.0, "right": 0.0, "up": 0.0, "yaw_rate": 0.0, name: bad}
    with pytest.raises(BadArg) as err:
        safety.velocity(args, L, 1.0)
    assert err.value.code == "bad_arg" and name in err.value.msg


@pytest.mark.parametrize("name", ["forward", "right", "up"])
def test_a_missing_velocity_argument_is_bad_arg(name):
    args = {"forward": 0.0, "right": 0.0, "up": 0.0}
    del args[name]
    with pytest.raises(BadArg, match=name):
        safety.velocity(args, L, 1.0)
    args[name] = None
    with pytest.raises(BadArg, match=name):
        safety.velocity(args, L, 1.0)


# ---- set_altitude ------------------------------------------------------------------------------------------------------------------------


def test_altitude_inside_the_limits():
    assert safety.altitude({"alt_m": 1.0, "climb_mps": 0.2}, L) == ({"alt_m": 1.0, "climb_mps": 0.2}, False)


def test_altitude_climb_defaults_to_the_max_climb():
    assert safety.altitude({"alt_m": 1}, L) == ({"alt_m": 1.0, "climb_mps": 0.3}, False)


def test_altitude_at_the_limits_is_not_clamped_and_zero_is_valid():
    assert safety.altitude({"alt_m": 1.5, "climb_mps": 0.3}, L)[1] is False
    assert safety.altitude({"alt_m": 0}, L) == ({"alt_m": 0.0, "climb_mps": 0.3}, False)


def test_altitude_above_the_max_is_cut():
    assert safety.altitude({"alt_m": 9.0}, L) == ({"alt_m": 1.5, "climb_mps": 0.3}, True)


def test_climb_above_the_max_is_cut():
    assert safety.altitude({"alt_m": 1.0, "climb_mps": 2.0}, L) == ({"alt_m": 1.0, "climb_mps": 0.3}, True)


@pytest.mark.parametrize("args,name", [
    ({}, "alt_m"), ({"alt_m": None}, "alt_m"), ({"alt_m": -0.01}, "alt_m"), ({"alt_m": math.nan}, "alt_m"),
    ({"alt_m": math.inf}, "alt_m"), ({"alt_m": True}, "alt_m"), ({"alt_m": "1"}, "alt_m"),
    ({"alt_m": 1, "climb_mps": 0}, "climb_mps"), ({"alt_m": 1, "climb_mps": -0.1}, "climb_mps"),
    ({"alt_m": 1, "climb_mps": math.nan}, "climb_mps"), ({"alt_m": 1, "climb_mps": math.inf}, "climb_mps"),
    ({"alt_m": 1, "climb_mps": True}, "climb_mps"), ({"alt_m": 1, "climb_mps": "0.2"}, "climb_mps"),
])
def test_bad_altitude_arguments_are_bad_arg(args, name):
    with pytest.raises(BadArg) as err:
        safety.altitude(args, L)
    assert err.value.code == "bad_arg" and name in err.value.msg
