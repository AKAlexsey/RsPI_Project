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


class MuxBus:
    """Bare-bus view of a TCA9548A: devices behind a channel only answer while that channel is selected."""

    def __init__(self, mux_present=True, selected=0):
        self.mux_present = mux_present
        self.selected = selected  # leftover channel mask from an earlier run
        self.log = []

    def _visible(self):
        devs = {0x70} if self.mux_present else set()
        if self.selected & 1:
            devs.add(0x29)
        return devs

    def write_quick(self, addr):
        if addr not in self._visible():
            raise OSError(121, "Remote I/O error")

    def read_byte(self, addr):
        self.write_quick(addr)
        return 0

    def write_byte(self, addr, value):
        if addr != 0x70 or not self.mux_present:
            raise OSError(121, "Remote I/O error")
        self.selected = value
        self.log.append(value)


def test_i2c_scan_disables_mux_before_root_scan_and_on_exit(capsys):
    scan = load("i2c_scan")
    bus = MuxBus(selected=0b1)  # channel 0 left enabled by a previous run
    assert scan.run_scan(bus, scan.parse_args(["--channels", "0"])) == 0
    out = capsys.readouterr().out
    assert "(no channel selected): 0x70\n" in out  # 0x29 must not leak into the root scan
    assert bus.log[0] == 0x00 and bus.log[-1] == 0x00 and bus.selected == 0


def test_i2c_scan_without_mux_does_not_fail_on_cleanup(capsys):
    scan = load("i2c_scan")
    bus = MuxBus(mux_present=False)
    assert scan.run_scan(bus, scan.parse_args([])) == 1
    assert "not found" in capsys.readouterr().err


class FlakyBus:
    """SMBus stand-in whose i2c_rdwr fails according to `plan` (True = OSError)."""

    def __init__(self, plan):
        self.plan = list(plan)
        self.calls = 0

    def i2c_rdwr(self, *msgs):
        self.calls += 1
        if self.plan and self.plan.pop(0):
            raise OSError(5, "Input/output error")


def test_counting_bus_aborts_after_consecutive_errors_only():
    tof = load("tof_read")
    inner = FlakyBus([True, True, False, True, True, True])
    bus = tof.CountingBus(inner, max_errors=3)
    for _ in range(3):
        bus.i2c_rdwr()  # 2 errors then a success: the streak resets
    assert not bus.aborted.is_set() and bus.consecutive_errors == 0
    for _ in range(3):
        bus.i2c_rdwr()
    assert bus.aborted.is_set() and bus.total_errors == 5 and bus.last_error.errno == 5
    bus.i2c_rdwr()
    assert inner.calls == 6  # no more traffic once aborted


def test_tof_init_watchdog_times_out(monkeypatch):
    tof = load("tof_read")
    aborted = []
    release = tof.threading.Event()

    def stuck_driver(*_):  # a C call that never returns, until the test releases it
        release.wait(5)
        return "late"

    monkeypatch.setattr(tof, "init_sensor", stuck_driver)
    args = tof.parse_args(["--init-timeout", "0.2"])

    def on_abort(message):
        aborted.append(message)
        release.set()

    tof.init_with_watchdog(FlakyBus([]), args, 15, on_abort=on_abort)
    assert len(aborted) == 1
    assert "did not finish within 0.2 s" in aborted[0] and "i2c_baudrate" in aborted[0]


def test_tof_init_watchdog_aborts_on_i2c_errors(monkeypatch):
    tof = load("tof_read")
    aborted = []
    done = tof.threading.Event()

    def spinning_driver(bus, *_):
        for _ in range(2000):  # the C driver keeps going although every transfer fails
            bus.i2c_rdwr()
            if done.is_set():
                break
            tof.time.sleep(0.005)
        return "sensor"

    monkeypatch.setattr(tof, "init_sensor", spinning_driver)
    args = tof.parse_args(["--max-i2c-errors", "4"])

    def on_abort(message):
        aborted.append(message)
        done.set()

    tof.init_with_watchdog(FlakyBus([True] * 5000), args, 15, on_abort=on_abort)
    assert len(aborted) == 1
    assert "4 consecutive I2C errors (4 errors in 4 transfers" in aborted[0] and "Input/output error" in aborted[0] and "i2c_baudrate" in aborted[0]


def test_tof_init_watchdog_stays_quiet_on_success_and_propagates_errors(monkeypatch):
    tof = load("tof_read")
    args = tof.parse_args([])
    calls = []
    monkeypatch.setattr(tof, "init_sensor", lambda *a: "sensor")
    assert tof.init_with_watchdog(FlakyBus([]), args, 15, on_abort=calls.append) == "sensor"

    def failing(*_):
        raise RuntimeError("sensor init failed after 3 attempts")

    monkeypatch.setattr(tof, "init_sensor", failing)
    with pytest.raises(RuntimeError, match="after 3 attempts"):
        tof.init_with_watchdog(FlakyBus([]), args, 15, on_abort=calls.append)
    assert calls == []


def test_tof_hard_abort_switches_mux_off_and_exits(monkeypatch, capsys):
    tof = load("tof_read")
    codes = []
    monkeypatch.setattr(tof.os, "_exit", codes.append)
    bus = MuxBus(selected=0b1)
    tof.hard_abort(bus, 0x70, "boom")
    assert codes == [3] and bus.selected == 0
    assert "ERROR: boom" in capsys.readouterr().err
