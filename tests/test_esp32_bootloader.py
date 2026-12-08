"""N12 phase 1: the `bootloader` flash method of esp32ctl, with fake GPIO and a fake esptool (nothing touches hardware).

gpio.py is tested against a recording libgpiod stand-in; cli.py against the pty ESP32 simulator, a recording `gpio.bootloader` /
`gpio.reset`, a scripted `rom.run` (esptool) and a fake systemctl, all writing to one shared event list so that the order is asserted.
"""

import contextlib
import json
import signal
import subprocess
import sys
import types

import pytest
from fake_esp32 import FAST, Mode, fake_device, make_image  # noqa: F401 (fake_device is a fixture)
from test_esp32_cli import SERVICES_YAML, FakeSystemctl, isolated, run  # noqa: F401 (fixtures)

from swarm import devices
from swarm.esp32 import cli, gpio, rom, services

MERGED = make_image(6000, "3.0.0")
PORT_MAC = "MAC: 24:6f:28:aa:bb:cc\nBASE MAC: 24:6f:28:aa:bb:cc\n"


# ---- gpio.bootloader: the line timeline ------------------------------------------------------------------------------------

class TimelineGpiod:
    """libgpiod v2 stand-in that writes into one list, together with the sleeps."""

    def __init__(self, events, fail_request_of=None, fail_reconfigure=False):
        self.events, self.fail_request_of, self.fail_reconfigure = events, fail_request_of, fail_reconfigure
        self.line = types.SimpleNamespace(
            Direction=types.SimpleNamespace(INPUT="IN", OUTPUT="OUT"),
            Value=types.SimpleNamespace(ACTIVE="HIGH", INACTIVE="LOW"),
            Bias=types.SimpleNamespace(DISABLED="NOBIAS"),
        )

    def LineSettings(self, **kwargs):  # noqa: N802 - mirrors the library
        return kwargs

    @staticmethod
    def _name(settings):
        return "IN" if settings["direction"] == "IN" else f"OUT-{settings['output_value']}"

    def request_lines(self, path, consumer, config):
        (line, settings), = config.items()
        if line == self.fail_request_of:
            raise OSError("busy")
        self.events.append(f"request {line} {self._name(settings)}")
        outer = self

        class Request:
            def reconfigure_lines(self, config):
                for ln, st in config.items():
                    outer.events.append(f"reconfigure {ln} {outer._name(st)}")
                if outer.fail_reconfigure:
                    raise OSError("reconfigure failed")

            def release(self):
                outer.events.append(f"release {line}")

        return Request()


def enter(events, **kwargs):
    return gpio.bootloader("gpiochip0", 23, 24, sleep=lambda s: events.append(f"sleep {s}"), gpiod=TimelineGpiod(events, **kwargs))


def test_gpio_timeline_io0_low_then_en_low_100ms_then_en_released_50ms_io0_held_then_both_inputs():
    events = []
    with enter(events):
        events.append("BODY (esptool runs)")
    assert events == [
        "request 24 OUT-LOW",  # IO0 low first
        "request 23 OUT-LOW",  # EN low
        "sleep 0.1",  # for 100 ms
        "reconfigure 23 IN", "release 23",  # EN released: input, the board's pull-up is the "high"
        "sleep 0.05",  # 50 ms wait, IO0 still low
        "BODY (esptool runs)",  # IO0 stays low for the whole body
        "reconfigure 24 IN", "release 24",  # then IO0 is an input too
    ]
    assert not any("HIGH" in e for e in events)  # neither line is ever driven high


def test_gpio_bootloader_releases_both_lines_when_the_body_raises():
    events = []
    with pytest.raises(RuntimeError), enter(events):
        raise RuntimeError("esptool failed")
    assert events[-2:] == ["reconfigure 24 IN", "release 24"] and "release 23" in events


@pytest.mark.parametrize("when", [0, 1])
def test_gpio_bootloader_releases_both_lines_when_a_signal_arrives_in_a_sleep(when):
    events, count = [], []

    def interrupted(_s):
        count.append(1)
        if len(count) == when + 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt), gpio.bootloader("gpiochip0", 23, 24, sleep=interrupted, gpiod=TimelineGpiod(events)):
        pass
    assert "release 23" in events and events[-2:] == ["reconfigure 24 IN", "release 24"]


def test_gpio_bootloader_releases_io0_when_the_en_line_cannot_be_requested():
    events = []
    with pytest.raises(gpio.GpioError, match="cannot request"), enter(events, fail_request_of=23):
        pass
    assert events == ["request 24 OUT-LOW", "reconfigure 24 IN", "release 24"]


def test_gpio_bootloader_still_releases_when_reconfigure_fails():
    events = []
    with pytest.raises(OSError), enter(events, fail_reconfigure=True):
        pass
    assert "release 23" in events and "release 24" in events


# ---- esptool argv ------------------------------------------------------------------------------------------------------------

def test_esptool_argv_is_exact():
    base = [*rom.ESPTOOL, "--chip", "esp32", "--port", "/dev/serial0"]
    tail = ["--before", "no-reset", "--after", "no-reset"]
    assert rom.argv("/dev/serial0", 115200, "chip-id") == [*base, "--baud", "115200", *tail, "chip-id"]
    assert rom.argv("/dev/serial0", 115200, "read-mac") == [*base, "--baud", "115200", *tail, "read-mac"]
    assert rom.argv("/dev/serial0", 115200, "erase-flash") == [*base, "--baud", "115200", *tail, "erase-flash"]
    assert rom.argv("/dev/serial0", 460800, "write-flash", "0x0", "m.bin") == [*base, "--baud", "460800", *tail, "write-flash", "0x0", "m.bin"]
    assert rom.ESPTOOL[1:] == ("-m", "esptool")


def test_parse_mac_takes_the_first_mac_line_upper_case():
    assert rom.parse_mac(PORT_MAC) == "24:6F:28:AA:BB:CC"
    assert rom.parse_mac("Connecting...\nnothing here") is None


# ---- the CLI rig --------------------------------------------------------------------------------------------------------------

@pytest.fixture
def merged(tmp_path):
    path = tmp_path / "firmware-merged.bin"
    path.write_bytes(MERGED)
    return path


@pytest.fixture
def rig(monkeypatch, tmp_path, fake_device):
    """events: services, line changes, esptool calls, resets and serial opens in order. `script[cmd]` = list of outcomes (an exception is raised)."""
    events, calls, script = [], [], {}
    services_file = tmp_path / "services.yaml"
    services_file.write_text(SERVICES_YAML)
    real_require = devices.require_free

    @contextlib.contextmanager
    def fake_bootloader(chip, en, boot, **_kw):
        events.append(f"enter chip={chip} en={en} io0={boot}")
        try:
            yield
        finally:
            events.append("release IO0+EN")

    def fake_run(args, timeout, what="esptool"):
        command = [a for a in args[args.index("no-reset", args.index("--after")) + 1:]]
        calls.append(list(args))
        events.append("esptool " + " ".join(command[:1]))
        outcomes = script.get(command[0], [])
        outcome = outcomes.pop(0) if outcomes else rom.Result(PORT_MAC if command[0] == "read-mac" else "Chip ID: 0x0\n")
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    ctl = FakeSystemctl(events, ("swarm-comm", "swarm-tof"))
    state = types.SimpleNamespace(events=events, calls=calls, script=script, path=services_file, fake=None, ctl=ctl)

    def make_device(mode=None, **kwargs):
        state.fake = fake_device(mode, **kwargs)
        return state.fake

    def fake_reset(*_a, **kw):
        events.append(f"gpio-reset boot_line={kw.get('boot_line')}")
        fake = state.fake
        fake._schedule(0.05, lambda: fake._boot("ext"))

    monkeypatch.setattr(cli.gpio, "bootloader", fake_bootloader)
    monkeypatch.setattr(cli.gpio, "reset", fake_reset)
    monkeypatch.setattr(cli.rom, "run", fake_run)
    monkeypatch.setattr(cli, "make_systemctl", lambda: ctl)
    monkeypatch.setattr(devices, "require_free", lambda dev: events.append("require_free") or real_require(dev))
    real_open = cli.open_serial
    monkeypatch.setattr(cli, "open_serial", lambda port, baud: events.append("open serial") or real_open(port, baud))
    state.make_device = make_device
    return state


def boot(rig, *args, mode=None, **device):
    fake = rig.make_device(mode, **device)
    return ["--port", fake.port, "--services-file", rig.path, "--method", "bootloader", *args]


def rom_failure(message="esptool failed (rc 2): Failed to connect"):
    return rom.RomError(message)


# ---- esp32ctl bootloader ------------------------------------------------------------------------------------------------------

def test_bootloader_command_enters_proves_the_rom_with_chip_id_and_releases(rig, run):
    rc, out, _ = run(*boot(rig, "bootloader"))
    assert rc == 0 and "ROM bootloader answered" in out
    assert rig.events == ["require_free", "enter chip=gpiochip0 en=23 io0=24", "esptool chip-id", "release IO0+EN"]
    assert rig.calls == [rom.argv(rig.fake.port, 115200, "chip-id")]


def test_bootloader_on_a_board_without_io0_is_a_clear_error_and_both_lines_are_released(rig, run):
    rig.script["chip-id"] = [rom_failure("esptool chip-id failed (rc 2): A fatal error occurred: Failed to connect to ESP32: No serial data received.")]
    rc, out, err = run(*boot(rig, "--json", "bootloader"))
    doc = json.loads(out)
    assert rc == 1 and "no ROM response" in err and "GPIO24 wired to IO0" in err and doc["reason"] == "no_rom_response"
    assert rig.events[-1] == "release IO0+EN"


def test_a_hanging_esptool_is_killed_by_the_timeout_not_waited_for(run, monkeypatch, fake_device):
    """The real rom.run with a child that never answers: the probe ends in 'no ROM response' within the timeout."""
    fake = fake_device()
    monkeypatch.setattr(rom, "ESPTOOL", (sys.executable, "-c", "import time; time.sleep(120)"))
    monkeypatch.setattr(rom, "PROBE_TIMEOUT_S", 0.5)
    monkeypatch.setattr(cli.gpio, "bootloader", lambda *a, **k: contextlib.nullcontext())
    rc, _, err = run("--port", fake.port, "--method", "bootloader", "bootloader")
    assert rc == 1 and "no ROM response" in err and "timed out after 0.5 s" in err


def test_rom_run_reports_a_failing_and_a_missing_esptool(monkeypatch):
    monkeypatch.setattr(rom.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 2, "out\n", "boom\nFailed to connect\n"))
    with pytest.raises(rom.RomError, match=r"chip-id failed \(rc 2\).*Failed to connect"):
        rom.run(["x"], 1, "chip-id")

    def missing(*_a, **_k):
        raise FileNotFoundError("nope")

    monkeypatch.setattr(rom.subprocess, "run", missing)
    with pytest.raises(rom.RomError, match="cannot run esptool"):
        rom.run(["x"], 1)


def test_bootloader_commands_need_gpio(rig, run):
    for command in (["bootloader"], ["mac"]):
        rc, _, err = run(*boot(rig, "--no-gpio", *command))
        assert rc == 2 and "--no-gpio" in err
    assert rig.calls == []


# ---- esp32ctl mac ---------------------------------------------------------------------------------------------------------------

def test_mac_enters_reads_the_mac_releases_pulses_en_and_prints_it(rig, run):
    rc, out, _ = run(*boot(rig, "mac"))
    assert rc == 0 and out == "24:6F:28:AA:BB:CC\n"
    assert rig.events == [
        "is-active swarm-comm", "stop swarm-comm", "is-active swarm-comm-bench", "is-active swarm-ghost",
        "require_free", "enter chip=gpiochip0 en=23 io0=24", "esptool read-mac", "release IO0+EN",
        "gpio-reset boot_line=24", "start swarm-comm",
    ]
    assert rig.calls == [rom.argv(rig.fake.port, 115200, "read-mac")]


def test_mac_restarts_the_services_when_esptool_fails_or_prints_no_mac(rig, run):
    rig.script["read-mac"] = [rom_failure()]
    rc, _, err = run(*boot(rig, "mac"))
    assert rc == 1 and rig.events[-2:] == ["release IO0+EN", "start swarm-comm"] and "gpio-reset boot_line=24" not in rig.events
    rig.script["read-mac"] = [rom.Result("no mac here")]
    rc, _, err = run(*boot(rig, "mac"))
    assert rc == 1 and "no MAC" in err and rig.events[-1] == "start swarm-comm"


# ---- esp32ctl flash ---------------------------------------------------------------------------------------------------------------

def test_flash_sequence_and_exact_esptool_argv(rig, run, merged):
    rc, out, _ = run(*boot(rig, "--json", "flash", merged))
    doc = json.loads(out)
    assert rc == 0 and doc["result"] == "flashed" and doc["erased"] is False and doc["baud"] == 460800
    assert doc["mac"] == "24:6F:28:AA:BB:CC" and doc["fw"] == "1.0.0" and doc["services_stopped"] == ["swarm-comm"]
    port = rig.fake.port
    assert rig.calls == [
        rom.argv(port, 115200, "chip-id"),
        [*rom.ESPTOOL, "--chip", "esp32", "--port", port, "--baud", "460800", "--before", "no-reset", "--after", "no-reset",
         "write-flash", "0x0", str(merged)],
    ]
    assert rig.events == [
        "is-active swarm-comm", "stop swarm-comm", "is-active swarm-comm-bench", "is-active swarm-ghost",
        "require_free",
        "enter chip=gpiochip0 en=23 io0=24", "esptool chip-id", "release IO0+EN",
        "enter chip=gpiochip0 en=23 io0=24", "esptool write-flash", "release IO0+EN",  # IO0 released BEFORE the EN pulse
        "open serial", "gpio-reset boot_line=24",
        "start swarm-comm",
    ]


def test_flash_erase_runs_erase_flash_between_the_probe_and_the_write(rig, run, merged):
    rc, out, _ = run(*boot(rig, "--json", "flash", "--erase", merged))
    assert rc == 0 and json.loads(out)["erased"] is True
    assert [c[len(rom.ESPTOOL) + 10] for c in rig.calls] == ["chip-id", "erase-flash", "write-flash"]
    assert rig.calls[1] == rom.argv(rig.fake.port, 115200, "erase-flash")


def test_flash_without_erase_never_erases(rig, run, merged):
    run(*boot(rig, "flash", merged))
    assert not any("erase-flash" in c for c in rig.calls)


def test_flash_retries_once_at_115200_when_the_high_baud_fails(rig, run, merged):
    rig.script["write-flash"] = [rom_failure("esptool write-flash failed (rc 2): A serial exception")]
    rc, out, err = run(*boot(rig, "--json", "flash", merged))
    assert rc == 0 and json.loads(out)["baud"] == 115200 and "retrying once at 115200 baud" in err
    writes = [c for c in rig.calls if "write-flash" in c]
    assert [c[c.index("--baud") + 1] for c in writes] == ["460800", "115200"]
    assert rig.events.count("enter chip=gpiochip0 en=23 io0=24") == 3  # probe + both writes each enter the ROM afresh
    assert rig.events[-1] == "start swarm-comm"


def test_flash_fails_after_the_retry_and_says_where_the_esp32_is(rig, run, merged):
    rig.script["write-flash"] = [rom_failure("first"), rom_failure("second")]
    rc, _, err = run(*boot(rig, "flash", merged))
    assert rc == 1 and "second" in err and "left in the ROM bootloader" in err
    assert len([c for c in rig.calls if "write-flash" in c]) == 2
    assert "gpio-reset boot_line=24" not in rig.events  # a half-written image is not started
    assert rig.events[-2:] == ["release IO0+EN", "start swarm-comm"]


def test_flash_at_115200_has_no_retry(rig, run, merged):
    rig.script["write-flash"] = [rom_failure("x")]
    rc, _, _ = run(*boot(rig, "--flash-baud", "115200", "flash", merged))
    assert rc == 1 and len([c for c in rig.calls if "write-flash" in c]) == 1


@pytest.mark.parametrize("step,outcomes", [
    ("chip-id", [rom_failure("no sync")]),
    ("erase-flash", [rom_failure("erase failed")]),
    ("write-flash", [rom_failure("a"), rom_failure("b")]),
])
def test_services_are_restarted_and_the_lines_released_on_every_esptool_failure(rig, run, merged, step, outcomes):
    rig.script[step] = outcomes
    rc, _, err = run(*boot(rig, "flash", "--erase", merged))
    assert rc == 1 and err
    assert rig.events[-1] == "start swarm-comm" and "release IO0+EN" in rig.events
    assert rig.events.count("release IO0+EN") == rig.events.count("enter chip=gpiochip0 en=23 io0=24")


def test_services_are_restarted_when_the_port_is_refused(rig, run, merged, monkeypatch):
    def busy(_dev):
        raise SystemExit(3)

    monkeypatch.setattr(devices, "require_free", busy)
    rc, _, _ = run(*boot(rig, "flash", merged))
    assert rc != 0 and rig.events[-1] == "start swarm-comm" and rig.calls == []


def test_services_are_restarted_when_a_signal_arrives_during_esptool(rig, run, merged):
    rig.script["write-flash"] = [cli.Interrupted(signal.SIGTERM)]
    rc, _, err = run(*boot(rig, "flash", merged))
    assert rc == 1 and "interrupted by SIGTERM" in err
    assert rig.events[-2:] == ["release IO0+EN", "start swarm-comm"]


def test_no_hello_after_the_flash_is_exit_1_with_the_services_restarted(rig, run, merged):
    rc, _, err = run(*boot(rig, "flash", merged, mode=Mode(no_hello=True)))
    assert rc == 1 and "no hello" in err and rig.events[-1] == "start swarm-comm"


def test_a_service_that_does_not_restart_is_reported(rig, run, merged):
    rig.ctl.fail_start = {"swarm-comm"}
    rc, out, _ = run(*boot(rig, "--json", "flash", merged))
    assert rc == 1 and json.loads(out)["services_restart_failed"].keys() == {"swarm-comm"}


# ---- the drone id ---------------------------------------------------------------------------------------------------------------

def test_set_id_is_stored_when_the_new_board_has_none(rig, run, merged):
    rc, out, _ = run(*boot(rig, "--json", "flash", "--set-id", "DRONE_1", merged))
    doc = json.loads(out)
    assert rc == 0 and doc["id"] == "DRONE_1" and doc["id_set"] is True
    assert [c["cmd"] for c in rig.fake.commands].count("set_id") == 1 and rig.fake.id == "DRONE_1"


def test_set_id_is_not_sent_when_the_id_already_matches(rig, run, merged):
    rc, out, _ = run(*boot(rig, "--json", "flash", "--set-id", "DRONE_1", merged, drone_id="DRONE_1"))
    assert rc == 0 and "id_set" not in json.loads(out)
    assert "set_id" not in [c["cmd"] for c in rig.fake.commands]


def test_set_id_replaces_a_different_id(rig, run, merged):
    rc, _, _ = run(*boot(rig, "flash", "--set-id", "DRONE_2", merged, drone_id="DRONE_1"))
    assert rc == 0 and rig.fake.id == "DRONE_2"


def test_no_set_id_option_leaves_the_id_alone(rig, run, merged):
    rc, _, _ = run(*boot(rig, "flash", merged, drone_id="KEEP_ME"))
    assert rc == 0 and "set_id" not in [c["cmd"] for c in rig.fake.commands]


def test_an_invalid_set_id_is_a_usage_error_before_anything_runs(rig, run, merged):
    rc, _, err = run(*boot(rig, "flash", "--set-id", "bad id", merged))
    assert rc == 2 and "invalid --set-id" in err and rig.events == [] and rig.calls == []


# ---- uart_ota regression ----------------------------------------------------------------------------------------------------------

def test_uart_ota_flash_never_touches_the_rom_path(fake_device, run, tmp_path, monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("the bootloader path ran for uart_ota")

    monkeypatch.setattr(cli.gpio, "bootloader", forbidden)
    monkeypatch.setattr(cli.rom, "run", forbidden)
    image = tmp_path / "firmware.bin"
    image.write_bytes(make_image(5000, "2.0.0"))
    fake = fake_device()
    rc, out, _ = run("--port", fake.port, "--no-gpio", "--json", "flash", image)
    assert rc == 0 and json.loads(out)["result"] == "flashed" and "set_id" not in [c["cmd"] for c in fake.commands]


@pytest.mark.parametrize("option", [["--erase"], ["--set-id", "DRONE_1"]])
def test_uart_ota_rejects_the_bootloader_only_options(fake_device, run, tmp_path, option):
    image = tmp_path / "firmware.bin"
    image.write_bytes(make_image(5000, "2.0.0"))
    fake = fake_device()
    rc, _, err = run("--port", fake.port, "--no-gpio", "flash", image, *option)
    assert rc == 2 and "only for esp32_flash_method=bootloader" in err and fake.commands == []


def test_uart_ota_mac_is_still_answered_from_info(fake_device, run):
    fake = fake_device()
    assert run("--port", fake.port, "--no-gpio", "mac")[:2] == (0, "24:6F:28:AA:BB:CC\n")


def test_settings_carry_the_flash_baud(run, monkeypatch):
    from swarm.esp32 import settings

    assert settings.resolve({}).flash_baud == 460800
    monkeypatch.setenv("ESP32_FLASH_BAUD", "921600")
    assert settings.resolve({}).flash_baud == 921600
    assert settings.resolve({"flash_baud": 115200}).flash_baud == 115200
    with pytest.raises(settings.SettingsError):
        settings.resolve({"flash_baud": 0})


_ = (FAST, services)  # imported for the shared fixtures


# ---- set-id --stop-services (the role sets the id independently of a flash) ----------------------------------------------------

def test_set_id_stop_services_stops_stores_verifies_and_restarts(rig, run):
    rc, out, _ = run(*boot(rig, "--json", "set-id", "--stop-services", "DRONE_1"))
    doc = json.loads(out)
    assert rc == 0 and doc["id"] == "DRONE_1" and "swarm-comm" in doc["services_stopped"]
    assert rig.fake.id == "DRONE_1" and "info" in [c["cmd"] for c in rig.fake.commands[-2:]]
    assert rig.events.index("require_free") > rig.events.index("stop swarm-comm") and rig.events[-1] == "start swarm-comm"


def test_set_id_stop_services_restarts_the_services_when_it_fails(rig, run):
    rc, _, err = run(*boot(rig, "set-id", "--stop-services", "DRONE_1", mode=Mode(silent=True)))
    assert rc == 1 and err and rig.events[-1] == "start swarm-comm"


def test_set_id_stop_services_reports_a_restart_failure(rig, run):
    rig.ctl.fail_start = {"swarm-comm"}
    rc, out, _ = run(*boot(rig, "--json", "set-id", "--stop-services", "DRONE_1"))
    assert rc == 1 and json.loads(out)["services_restart_failed"].keys() == {"swarm-comm"}


def test_set_id_stop_services_fails_when_the_id_is_not_stored(rig, run, monkeypatch):
    rig.make_device(None)
    monkeypatch.setattr(cli.link.Link, "set_id", lambda self, *_a, **_k: None)
    rc, _, err = run("--port", rig.fake.port, "--services-file", rig.path, "set-id", "--stop-services", "DRONE_1")
    assert rc == 1 and "was not stored" in err and rig.events[-1] == "start swarm-comm"


def test_set_id_without_the_flag_does_not_touch_the_services(rig, run):
    rc, _, _ = run(*boot(rig, "set-id", "DRONE_1"))
    assert rc == 0 and rig.fake.id == "DRONE_1" and not any(e.startswith(("stop ", "start ")) for e in rig.events)
