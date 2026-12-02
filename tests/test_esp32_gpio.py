"""swarm.esp32.gpio against a recording stand-in for libgpiod v2: the EN line is never driven high and is an input at rest."""

import types

import pytest

from swarm.esp32 import gpio


class FakeGpiod:
    """Just enough of gpiod 2.x: request_lines -> request with reconfigure_lines / release."""

    def __init__(self, fail_reconfigure=False):
        self.ops = []
        self.fail_reconfigure = fail_reconfigure
        self.line = types.SimpleNamespace(
            Direction=types.SimpleNamespace(INPUT="IN", OUTPUT="OUT"),
            Value=types.SimpleNamespace(ACTIVE="HIGH", INACTIVE="LOW"),
            Bias=types.SimpleNamespace(DISABLED="NOBIAS"),
        )

    def LineSettings(self, **kwargs):  # noqa: N802 - mirrors the library
        return kwargs

    def request_lines(self, path, consumer, config):
        self.ops.append(("request", path, consumer, dict(config)))
        outer = self

        class Request:
            def reconfigure_lines(self, config):
                outer.ops.append(("reconfigure", dict(config)))
                if outer.fail_reconfigure:
                    raise OSError("reconfigure failed")

            def release(self):
                outer.ops.append(("release",))

        return Request()


def test_chip_path():
    assert gpio.chip_path("gpiochip0") == "/dev/gpiochip0"
    assert gpio.chip_path("4") == "/dev/gpiochip4"
    assert gpio.chip_path("/dev/gpiochip1") == "/dev/gpiochip1"


def test_reset_pulses_low_then_goes_to_input_then_releases():
    g, slept = FakeGpiod(), []
    gpio.reset("gpiochip0", 23, sleep=slept.append, gpiod=g)
    assert slept == [0.1]
    assert g.ops == [
        ("request", "/dev/gpiochip0", "esp32ctl", {23: {"direction": "OUT", "output_value": "LOW"}}),
        ("reconfigure", {23: {"direction": "IN", "bias": "NOBIAS"}}),
        ("release",),
    ]
    assert not any("HIGH" in str(op) for op in g.ops)  # EN is never driven high


def test_reset_releases_the_line_even_when_interrupted_during_the_pulse():
    g = FakeGpiod()

    def interrupted(_s):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        gpio.reset("gpiochip0", 23, sleep=interrupted, gpiod=g)
    assert [op[0] for op in g.ops] == ["request", "reconfigure", "release"]


def test_reset_releases_even_if_reconfigure_fails():
    g = FakeGpiod(fail_reconfigure=True)
    with pytest.raises(OSError):
        gpio.reset("gpiochip0", 23, sleep=lambda _s: None, gpiod=g)
    assert g.ops[-1] == ("release",)


def test_gpio24_is_touched_only_when_a_boot_line_is_given():
    plain = FakeGpiod()
    gpio.reset("gpiochip0", 23, sleep=lambda _s: None, gpiod=plain)
    assert all(24 not in op[3] for op in plain.ops if op[0] == "request")

    boot = FakeGpiod()
    gpio.reset("gpiochip0", 23, boot_line=24, sleep=lambda _s: None, gpiod=boot)
    requests = [op[3] for op in boot.ops if op[0] == "request"]
    assert requests[0] == {24: {"direction": "IN", "bias": "NOBIAS"}}  # IO0 as input first: normal boot
    assert 23 in requests[1]


def test_release_requests_inputs_without_bias_and_lets_go():
    g = FakeGpiod()
    gpio.release("gpiochip0", [23, 24], gpiod=g)
    assert g.ops == [
        ("request", "/dev/gpiochip0", "esp32ctl", {23: {"direction": "IN", "bias": "NOBIAS"}, 24: {"direction": "IN", "bias": "NOBIAS"}}),
        ("release",),
    ]


def test_missing_gpiod_gives_a_clear_error(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "gpiod", None)
    with pytest.raises(gpio.GpioError, match="--no-gpio"):
        gpio.release("gpiochip0", [23])
