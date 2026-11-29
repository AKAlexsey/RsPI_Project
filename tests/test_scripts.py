"""Safety and argument behaviour of the device scripts (no hardware involved)."""

import importlib.util
import pathlib

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gripper_refuses_without_props_removed_flag(capsys, monkeypatch):
    gripper = load("gripper_test")

    def boom(*_a, **_k):
        raise AssertionError("must not connect to the FC without --yes-props-removed")

    monkeypatch.setattr(gripper.mavlink_link, "connect", boom)
    assert gripper.main([]) == 2
    err = capsys.readouterr().err
    assert "PROPELLERS" in err and "--yes-props-removed" in err


def test_gripper_warning_is_printed_even_when_confirmed_flag_missing(capsys):
    gripper = load("gripper_test")
    gripper.main(["--action", "open"])
    assert "PROPELLERS" in capsys.readouterr().err


def test_fc_heartbeat_defaults_to_tools_endpoint():
    args = load("fc_heartbeat").parse_args([])
    assert (args.mode, args.host, args.port) == ("udpout", "127.0.0.1", 14553)


def test_esp32_scripts_default_port_from_environment(monkeypatch):
    monkeypatch.setenv("ESP32_PORT", "/dev/ttyTEST")
    assert load("esp32_echo_test").parse_args([]).port == "/dev/ttyTEST"
    assert load("esp32_monitor").parse_args([]).port == "/dev/ttyTEST"


def test_tof_read_defaults_to_channel_zero_and_rejects_both_options():
    tof = load("tof_read")
    assert tof.parse_args([]).channel == 0
    assert tof.parse_args(["--all"]).all is True
    with pytest.raises(SystemExit):
        tof.parse_args(["--all", "--channel", "1"])


def test_tof_read_rejects_bad_channel(capsys):
    assert load("tof_read").main(["--channel", "9"]) == 2


def test_scripts_refuse_when_a_swarm_service_owns_the_device(monkeypatch, capsys):
    echo = load("esp32_echo_test")
    from swarm import devices

    owner = devices.Owner(pid=812, comm="python", unit="swarm-comm.service")
    monkeypatch.setattr(devices, "scan_device", lambda dev, proc_root="/proc": devices.Scan(dev, dev, [owner]))
    with pytest.raises(SystemExit) as exc:
        echo.main(["--port", "/dev/serial0"])
    assert exc.value.code == devices.EXIT_DEVICE_BUSY
    assert "swarm-comm owns /dev/serial0" in capsys.readouterr().err
