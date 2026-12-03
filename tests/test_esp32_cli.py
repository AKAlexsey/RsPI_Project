"""esp32ctl (swarm.esp32.cli): commands, exit codes, JSON output, the services step and signal handling.

Everything talks to the pty device simulator through the real pyserial code path; systemctl and GPIO are replaced.
"""

import hashlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import textwrap
import time

import pytest
from fake_esp32 import FAST, Mode, fake_device, make_image  # noqa: F401 (fake_device is a fixture)

from swarm import devices
from swarm.esp32 import cli, services, settings

REPO = pathlib.Path(__file__).resolve().parent.parent
IMAGE = make_image(5000, "2.0.0")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Short timeouts, and no env files / ESP32_* variables from the machine running the tests."""
    monkeypatch.setattr(cli, "TIMEOUTS", FAST)
    for name in [n for n in os.environ if n.startswith("ESP32_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("SWARM_ENV_FILE", str(tmp_path / "no-drone.env"))
    monkeypatch.setenv("ESP32_ENV_FILE", str(tmp_path / "no-esp32.env"))


@pytest.fixture
def run(capsys):
    def call(*args):
        rc = cli.main([str(a) for a in args])
        captured = capsys.readouterr()
        return rc, captured.out, captured.err

    return call


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "firmware.bin"
    path.write_bytes(IMAGE)
    return path


# ---- read-only commands -----------------------------------------------------------------------------------------------

def test_info_prints_the_device_fields(fake_device, run):
    fake = fake_device(drone_id="DRONE_3")
    rc, out, _ = run("--port", fake.port, "--no-gpio", "info")
    assert rc == 0
    assert "mac:" in out and "24:6F:28:AA:BB:CC" in out and "DRONE_3" in out and "ota_0" in out


def test_info_json_is_one_document_and_options_work_after_the_command(fake_device, run):
    fake = fake_device()
    rc, out, _ = run("info", "--port", fake.port, "--no-gpio", "--json")
    assert rc == 0
    doc = json.loads(out)
    assert doc["result"] == "ok" and doc["fw"] == "1.0.0" and doc["mac"] == "24:6F:28:AA:BB:CC"
    assert doc["sha256"] == fake.sha and doc["partition"] == "ota_0" and doc["ota_pending"] is False
    assert "evt" not in doc


def test_mac_prints_only_the_mac(fake_device, run):
    fake = fake_device()
    assert run("--port", fake.port, "--no-gpio", "mac")[:2] == (0, "24:6F:28:AA:BB:CC\n")
    assert json.loads(run("--port", fake.port, "--no-gpio", "--json", "mac")[1]) == {"result": "ok", "mac": "24:6F:28:AA:BB:CC"}


def test_ping(fake_device, run):
    fake = fake_device()
    rc, out, _ = run("--port", fake.port, "--no-gpio", "ping")
    assert rc == 0 and out.startswith("pong uptime_ms=")


def test_set_id(fake_device, run):
    fake = fake_device()
    rc, out, _ = run("--port", fake.port, "--no-gpio", "set-id", "DRONE_5")
    assert rc == 0 and fake.id == "DRONE_5" and "DRONE_5" in out


def test_set_id_is_validated_locally_before_the_port_is_touched(fake_device, run):
    fake = fake_device()
    for bad in ("drone_1", "TOO_LONG_ID_1234567", "A B", ""):
        rc, _, err = run("--port", fake.port, "--no-gpio", "set-id", bad)
        assert rc == 2 and "invalid id" in err
    assert fake.commands == []


def test_info_retries_while_the_device_boots(fake_device, run):
    fake = fake_device(Mode(silent_info_count=2))
    assert run("--port", fake.port, "--no-gpio", "info")[0] == 0


# ---- exit codes ------------------------------------------------------------------------------------------------------------

def test_silent_device_is_exit_1_with_a_hint(fake_device, run):
    fake = fake_device(Mode(silent=True))
    rc, _, err = run("--port", fake.port, "--no-gpio", "info")
    assert rc == 1 and "nothing answered" in err and fake.port in err


def test_unknown_port_is_exit_1(run, tmp_path):
    rc, _, err = run("--port", tmp_path / "nope", "--no-gpio", "info")
    assert rc == 1 and "cannot open" in err


def test_argparse_usage_errors_are_exit_2(capsys):
    for argv in (["frobnicate"], [], ["flash"], ["--method", "dfu", "info"], ["set-id"]):
        with pytest.raises(SystemExit) as raised:
            cli.main(argv)
        assert raised.value.code == 2
    capsys.readouterr()


@pytest.mark.parametrize("args,needle", [
    (["--ota-baud", "500000", "info"], "OTA baud"),
    (["--chunk", "100", "info"], "chunk"),
    (["--no-gpio", "reset"], "--no-gpio"),
    (["--no-gpio", "release"], "--no-gpio"),
])
def test_invalid_settings_and_gpio_commands_without_gpio_are_exit_2(run, args, needle):
    rc, _, err = run(*args)
    assert rc == 2 and needle in err


def test_invalid_value_from_the_environment_is_exit_2(run, monkeypatch):
    monkeypatch.setenv("ESP32_BAUD", "fast")
    rc, _, err = run("--no-gpio", "info")
    assert rc == 2 and "ESP32_BAUD" in err


def test_bootloader_method_is_not_implemented_yet(fake_device, run, image):
    fake = fake_device()
    for command in (["flash", image], ["mac"], ["bootloader"]):
        rc, _, err = run("--port", fake.port, "--no-gpio", "--method", "bootloader", *command)
        assert rc == 2 and "bootloader method not implemented yet" in err
    assert fake.commands == []
    rc, _, err = run("--port", fake.port, "--no-gpio", "bootloader")  # uart_ota
    assert rc == 2 and "bootloader" in err


def test_flash_needs_a_readable_nonempty_file(fake_device, run, tmp_path):
    fake = fake_device()
    assert run("--port", fake.port, "--no-gpio", "flash", tmp_path / "missing.bin")[0] == 2
    (tmp_path / "empty.bin").write_bytes(b"")
    assert run("--port", fake.port, "--no-gpio", "flash", tmp_path / "empty.bin")[0] == 2
    assert fake.commands == []


def test_json_error_document(fake_device, run):
    fake = fake_device(Mode(silent=True))
    rc, out, _ = run("--port", fake.port, "--no-gpio", "--json", "info")
    assert rc == 1 and json.loads(out)["result"] == "error" and json.loads(out)["exit_code"] == 1


def test_port_owned_by_a_service_is_refused_with_exit_3(fake_device, run, monkeypatch, tmp_path):
    fake = fake_device()
    proc = tmp_path / "proc" / "812"
    (proc / "fd").mkdir(parents=True)
    (proc / "comm").write_text("python\n")
    (proc / "cgroup").write_text("0::/system.slice/swarm-comm.service\n")
    os.symlink(fake.port, proc / "fd" / "3")
    real = devices.require_free
    monkeypatch.setattr(devices, "require_free", lambda dev: real(dev, proc_root=str(tmp_path / "proc")))

    rc, out, err = run("--port", fake.port, "--no-gpio", "info")
    assert rc == 3 and "swarm-comm owns" in err and "swarm-stop" in err and out == ""
    rc, out, _ = run("--port", fake.port, "--no-gpio", "--json", "info")
    assert rc == 3 and json.loads(out)["result"] == "refused"
    assert fake.commands == []  # never talked to the device


# ---- flash ------------------------------------------------------------------------------------------------------------------

def test_flash_then_skip_then_force(fake_device, run, image):
    fake = fake_device()
    args = ("--port", fake.port, "--no-gpio", "--json", "flash", image)

    rc, out, err = run(*args)
    doc = json.loads(out)  # stdout is exactly one JSON document
    assert rc == 0 and doc["result"] == "flashed" and doc["confirmed"] is True
    assert doc["fw"] == "2.0.0" and doc["mac"] == "24:6F:28:AA:BB:CC" and doc["partition"] == "ota_1" and doc["ota_pending"] is False
    assert doc["sha256"] == fake.sha and doc["bytes"] == 5000 and doc["resends"] == 0
    assert "100%" in err and "kB/s" in err  # progress goes to stderr
    assert fake.flashed == IMAGE and fake.host_baud() == 115200

    begins = lambda: [c for c in fake.commands if c["cmd"] == "ota_begin"]  # noqa: E731
    rc, out, err = run(*args)
    doc = json.loads(out)
    assert rc == 0 and doc["result"] == "skipped" and doc["fw"] == "2.0.0" and "already running" in err
    assert len(begins()) == 1  # no transfer the second time

    rc, out, _ = run(*args, "--force")
    assert rc == 0 and json.loads(out)["result"] == "flashed" and len(begins()) == 2


def test_flash_confirms_a_pending_image_instead_of_skipping(fake_device, run, image):
    """A flash cut between hello and ota_confirm (or --no-confirm) leaves the SAME sha running but unconfirmed."""
    fake = fake_device()  # the rollback deadline is the default 30 s: the image stays pending for the whole test
    args = ("--port", fake.port, "--no-gpio", "--json", "flash", image)
    assert json.loads(run(*args, "--no-confirm")[1])["ota_pending"] is True and fake.pending

    rc, out, err = run(*args)
    doc = json.loads(out)
    assert rc == 0 and doc["result"] == "confirmed" and doc["confirmed"] is True and doc["ota_pending"] is False
    assert doc["sha256"] == fake.sha and doc["fw"] == "2.0.0" and "confirmed" in err and "skip" not in err
    assert not fake.pending and fake.events.count("confirm") == 1
    assert [c["cmd"] for c in fake.commands].count("ota_begin") == 1  # confirmed, not transferred again

    rc, out, _ = run(*args)  # now it really is installed
    assert rc == 0 and json.loads(out)["result"] == "skipped" and json.loads(out)["ota_pending"] is False
    assert fake.events.count("confirm") == 1


def test_flash_pending_image_confirm_without_answer_is_exit_1(fake_device, run, image):
    fake = fake_device()
    args = ("--port", fake.port, "--no-gpio", "--json", "flash", image)
    run(*args, "--no-confirm")
    fake.cmd_ota_confirm = lambda _cmd: fake.events.append("confirm")  # the device never answers ota_confirm

    rc, out, err = run(*args)
    assert rc == 1 and json.loads(out)["result"] == "error" and "ota_confirmed" in err and "rolls back" in err
    assert fake.pending


def test_flash_no_confirm_leaves_a_pending_image_alone_and_says_it_rolls_back(fake_device, run, image):
    fake = fake_device()
    args = ("--port", fake.port, "--no-gpio", "--json", "flash", image)
    run(*args, "--no-confirm")

    rc, out, err = run(*args, "--no-confirm")
    doc = json.loads(out)
    assert rc == 0 and doc["result"] == "skipped" and doc["ota_pending"] is True
    assert len(doc["warnings"]) == 1 and "unconfirmed" in doc["warnings"][0] and "rolls back" in doc["warnings"][0]
    assert "unconfirmed" in err and "rolls back" in err
    assert fake.pending and "confirm" not in fake.events

    rc, out, _ = run("--port", fake.port, "--no-gpio", "flash", image, "--no-confirm")  # human output carries it too
    assert rc == 0 and "unconfirmed" in out


def test_flash_always_flashes_when_the_running_sha_is_empty(fake_device, run, image):
    """An image put on over USB reports sha256 ""; the Pi flashes even if the very same bytes are on the device."""
    fake = fake_device(Mode(info_sha_empty=True), initial_image=IMAGE)
    rc, out, _ = run("--port", fake.port, "--no-gpio", "--json", "flash", image)
    assert rc == 0 and json.loads(out)["result"] == "flashed" and fake.flashed == IMAGE


def begins(fake):
    return [c for c in fake.commands if c["cmd"] == "ota_begin"]


@pytest.mark.parametrize("force", [False, True])
def test_flash_survives_a_reset_on_open_with_or_without_force(fake_device, run, image, force):
    """Track C finding: --force skipped `info`, so its only ota_begin hit the booting ESP32 and was lost (3/3 on USB)."""
    fake = fake_device(Mode(reset_on_open_s=0.2))
    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", image, *(["--force"] if force else []))
    doc = json.loads(out)
    assert rc == 0 and doc["result"] == "flashed" and doc["confirmed"] is True, err
    assert fake.flashed == IMAGE and len(begins(fake)) == 1
    names = [c["cmd"] for c in fake.commands]
    assert names.index("info") < names.index("ota_begin")  # info first, also with --force


def test_flash_force_tries_the_update_when_info_gets_no_answer(fake_device, run, image):
    fake = fake_device(Mode(silent_info_count=3))  # all three tries of the first info go unanswered
    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", image, "--force")
    assert rc == 0 and json.loads(out)["result"] == "flashed" and "could not read info first" in err
    assert fake.flashed == IMAGE


def test_force_confirms_a_pending_copy_of_the_image_then_transfers_it(fake_device, run, image):
    fake = fake_device()
    args = ("--port", fake.port, "--no-gpio", "--json", "flash", image)
    run(*args, "--no-confirm")
    assert fake.pending

    rc, out, err = run(*args, "--force")
    doc = json.loads(out)
    assert rc == 0 and doc["result"] == "flashed" and doc["confirmed"] is True and not fake.pending, err
    assert fake.events.count("confirm") == 2  # once for the pending image, once after the transfer
    assert len(begins(fake)) == 2 and "unconfirmed" in err
    assert [c["cmd"] for c in fake.commands].index("ota_confirm") < [c["cmd"] for c in fake.commands].index("ota_begin", 2)


def test_force_with_no_confirm_cannot_replace_a_pending_copy_of_the_image(fake_device, run, image):
    fake = fake_device()
    args = ("--port", fake.port, "--no-gpio", "--json", "flash", image, "--no-confirm")
    run(*args)
    rc, out, err = run(*args, "--force")
    assert rc == 1 and json.loads(out)["result"] == "error" and "--no-confirm" in err
    assert len(begins(fake)) == 1 and fake.pending and "confirm" not in fake.events


@pytest.mark.parametrize("extra", [(), ("--force", "--no-confirm")])
def test_a_foreign_pending_image_is_refused_before_ota_begin(fake_device, run, image, tmp_path, extra):
    """The device answers ota_begin with `ota_error begin` while an image is pending; say why instead of failing there."""
    fake = fake_device()
    run("--port", fake.port, "--no-gpio", "flash", image, "--no-confirm")  # IMAGE is now running, unconfirmed
    other = tmp_path / "other.bin"
    other.write_bytes(make_image(3000, "3.0.0"))
    assert fake.pending and len(begins(fake)) == 1

    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", other, *extra)
    doc = json.loads(out)
    assert rc == 1 and doc["result"] == "error"
    for text in (doc["error"], err):
        assert "unconfirmed" in text and "rolls back" in text and "30 s" in text and "esp32ctl reset" in text
    assert len(begins(fake)) == 1  # no second ota_begin was sent
    assert fake.pending and "confirm" not in fake.events and fake.flashed == IMAGE


def test_a_foreign_pending_image_can_be_replaced_after_the_rollback(fake_device, run, image, tmp_path):
    fake = fake_device(Mode(confirm_deadline_s=0.15))
    run("--port", fake.port, "--no-gpio", "flash", image, "--no-confirm")
    time.sleep(0.3)  # the rollback
    assert not fake.pending and fake.fw == "1.0.0"
    rc, out, _ = run("--port", fake.port, "--no-gpio", "--json", "flash", image)
    assert rc == 0 and json.loads(out)["result"] == "flashed"


def test_flash_human_output(fake_device, run, image):
    fake = fake_device()
    rc, out, _ = run("--port", fake.port, "--no-gpio", "flash", image)
    assert rc == 0 and "flashed 5000 bytes" in out and "fw:" in out and "2.0.0" in out


def test_flash_no_confirm_reports_the_rollback_warning(fake_device, run, image):
    fake = fake_device(Mode(confirm_deadline_s=0.3))
    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", "--no-confirm", image)
    doc = json.loads(out)
    assert rc == 0 and doc["confirmed"] is False and doc["ota_pending"] is True and "rolls back" in err


def test_flash_rejected_image_is_exit_1_and_the_old_firmware_runs(fake_device, run, image):
    fake = fake_device(Mode(sha_mismatch_at_end=True))
    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", image)
    assert rc == 1 and "sha256" in json.loads(out)["error"] and "sha256" in err
    assert fake.fw == "1.0.0" and fake.host_baud() == 115200


# ---- flash --sha256 (the hash announced in ota_begin; spec 4.8.1, M4 corrupted-image test) -----------------------------------

GOOD_SHA = hashlib.sha256(IMAGE).hexdigest()


def _begins(fake):
    return [c for c in fake.commands if c["cmd"] == "ota_begin"]


def test_flash_sha256_matching_flashes_normally_and_accepts_upper_case(fake_device, run, image):
    fake = fake_device()
    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", "--sha256", GOOD_SHA.upper(), image)
    doc = json.loads(out)
    assert rc == 0 and doc["result"] == "flashed" and doc["confirmed"] is True and doc["warnings"] == []
    assert _begins(fake)[0]["sha256"] == GOOD_SHA  # normalised to lower case
    assert "does not match" not in err and "confirm" in fake.events and fake.flashed == IMAGE


def test_flash_sha256_of_a_damaged_file_is_rejected_by_the_device(fake_device, run, tmp_path):
    fake = fake_device()
    bad = tmp_path / "bad.bin"
    bad.write_bytes(IMAGE[:2000] + b"\xff" + IMAGE[2001:])  # one damaged byte, same size
    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", bad, "--sha256", GOOD_SHA)
    doc = json.loads(out)
    assert rc == 1 and doc["result"] == "error" and doc["reason"] == "sha256"
    assert "does not match" in err and "will reject" in err  # warned before the transfer
    assert any("does not match" in w for w in doc["warnings"])
    assert "rejected" in doc["error"] and "old firmware" in doc["error"] and "sha256" in doc["error"]
    assert _begins(fake)[0]["sha256"] == GOOD_SHA  # the announced hash, not the file's
    assert "ota_end" in fake.events  # the file was sent anyway
    assert fake.fw == "1.0.0" and fake.flashed is None and not fake.pending  # still the old image
    assert "confirm" not in fake.events and fake.host_baud() == 115200


@pytest.mark.parametrize("bad_hex", ["", "abc", "g" * 64, "a" * 63, "a" * 65, " " + "a" * 63, "0x" + "a" * 62])
def test_flash_sha256_must_be_64_hex_chars_and_is_checked_before_the_port_is_opened(run, image, tmp_path, bad_hex):
    rc, _, err = run("--port", tmp_path / "no-such-port", "--no-gpio", "flash", image, "--sha256", bad_hex)
    assert rc == 2 and "--sha256" in err and "64" in err  # a usage error, not "cannot open the port" (exit 1)


def test_flash_sha256_does_not_change_the_skip_decision(fake_device, run, image):
    fake = fake_device(initial_image=IMAGE)  # the file is already running
    rc, out, _ = run("--port", fake.port, "--no-gpio", "--json", "flash", image, "--sha256", "0" * 64)
    assert rc == 0 and json.loads(out)["result"] == "skipped" and _begins(fake) == []


def test_flash_hello_with_another_sha_says_the_esp32_will_roll_back(fake_device, run, image):
    fake = fake_device(Mode(hello_sha="f" * 64))
    rc, _, err = run("--port", fake.port, "--no-gpio", "flash", image)
    assert rc == 1 and "roll back" in err and "confirm" not in fake.events


def test_flash_without_hello_is_exit_1_and_says_rollback(fake_device, run, image):
    fake = fake_device(Mode(no_hello=True))
    rc, _, err = run("--port", fake.port, "--no-gpio", "flash", image)
    assert rc == 1 and "rolls back" in err


# ---- services around the flash -----------------------------------------------------------------------------------------------

SERVICES_YAML = """
    services:
      - {name: swarm-comm, devices: [esp32_uart], enabled: true}
      - {name: swarm-comm-bench, devices: [esp32_uart], enabled: false}
      - {name: swarm-ghost, devices: [esp32_uart], enabled: true}
      - {name: swarm-tof, devices: [i2c1], enabled: true}
      - {name: swarm-fc, enabled: true}
"""


class FakeSystemctl:
    def __init__(self, events, active, fail_stop=(), fail_start=()):
        self.events, self.active = events, set(active)
        self.fail_stop, self.fail_start = set(fail_stop), set(fail_start)

    def is_running(self, name):
        self.events.append(f"is-active {name}")
        return name in self.active

    def stop(self, name):
        self.events.append(f"stop {name}")
        if name in self.fail_stop:
            raise services.ServicesError(f"stop {name} failed")
        self.active.discard(name)

    def start(self, name):
        self.events.append(f"start {name}")
        if name in self.fail_start:
            raise services.ServicesError(f"start {name} failed")
        self.active.add(name)


class ClosingSerial:
    """Records open/close in the shared event list; delegates everything to the real pyserial port."""

    def __init__(self, ser, events):
        object.__setattr__(self, "_ser", ser)
        object.__setattr__(self, "_events", events)

    def __getattr__(self, name):
        return getattr(self._ser, name)

    def __setattr__(self, name, value):
        setattr(self._ser, name, value)

    def close(self):
        self._events.append("close")
        self._ser.close()


@pytest.fixture
def stack(monkeypatch, tmp_path):
    """Events log + FakeSystemctl + service file; gpio.reset recorded instead of run."""
    events = []
    path = tmp_path / "services.yaml"
    path.write_text(textwrap.dedent(SERVICES_YAML))
    real_open = cli.open_serial
    real_require = devices.require_free

    def make(active=("swarm-comm", "swarm-comm-bench", "swarm-tof", "swarm-fc"), **kwargs):
        ctl = FakeSystemctl(events, active, **kwargs)
        monkeypatch.setattr(cli, "make_systemctl", lambda: ctl)
        return ctl

    monkeypatch.setattr(cli, "open_serial", lambda port, baud: events.append("open") or ClosingSerial(real_open(port, baud), events))
    monkeypatch.setattr(devices, "require_free", lambda dev: events.append("require_free") or real_require(dev))
    monkeypatch.setattr(cli.gpio, "reset", lambda *a, **k: events.append("gpio-reset"))
    return types_ns(events=events, path=path, make=make)


def types_ns(**kwargs):
    import types

    return types.SimpleNamespace(**kwargs)


def test_services_stop_before_the_port_is_opened_and_start_after_it_is_closed(fake_device, run, image, stack):
    fake = fake_device()
    ctl = stack.make()
    rc, out, _ = run("--port", fake.port, "--services-file", stack.path, "--json", "flash", image)
    assert rc == 0
    assert stack.events == [
        "is-active swarm-comm", "stop swarm-comm",  # only esp32_uart services that run, `enabled` or not
        "is-active swarm-comm-bench", "stop swarm-comm-bench",
        "is-active swarm-ghost",  # not installed / not running: left alone
        "require_free", "open", "close",
        "start swarm-comm", "start swarm-comm-bench",
    ]
    assert json.loads(out)["services_stopped"] == ["swarm-comm", "swarm-comm-bench"]
    assert ctl.active >= {"swarm-comm", "swarm-comm-bench", "swarm-tof", "swarm-fc"}


def test_services_are_restarted_when_the_flash_fails(fake_device, run, image, stack):
    fake = fake_device(Mode(busy=True))
    stack.make()
    rc, _, err = run("--port", fake.port, "--services-file", stack.path, "flash", image)
    assert rc == 1 and "busy" in err
    assert stack.events[-3:] == ["close", "start swarm-comm", "start swarm-comm-bench"]


def test_services_are_restarted_when_the_port_is_refused(fake_device, run, image, stack, monkeypatch):
    fake = fake_device()
    stack.make()

    def busy(_dev):
        stack.events.append("require_free")
        raise SystemExit(3)  # what devices.require_free does for an owned port

    monkeypatch.setattr(devices, "require_free", busy)
    rc, out, _ = run("--port", fake.port, "--services-file", stack.path, "--json", "flash", image)
    assert rc == 3 and json.loads(out)["result"] == "refused"
    assert stack.events == ["is-active swarm-comm", "stop swarm-comm", "is-active swarm-comm-bench", "stop swarm-comm-bench",
                            "is-active swarm-ghost", "require_free", "start swarm-comm", "start swarm-comm-bench"]
    assert fake.commands == []


def test_a_failed_restart_does_not_stop_the_others_and_fails_the_command(fake_device, run, image, stack):
    fake = fake_device()
    stack.make(fail_start={"swarm-comm"})
    rc, out, err = run("--port", fake.port, "--services-file", stack.path, "--json", "flash", image)
    doc = json.loads(out)
    assert rc == 1 and doc["result"] == "flashed" and "swarm-comm" in doc["services_restart_failed"]
    assert "start swarm-comm-bench" in stack.events  # the next one was still started
    assert "could not start swarm-comm" in err


def test_a_failed_stop_still_restarts_everything_that_was_touched(fake_device, run, image, stack):
    fake = fake_device()
    stack.make(fail_stop={"swarm-comm-bench"})
    rc, _, err = run("--port", fake.port, "--services-file", stack.path, "flash", image)
    assert rc == 1 and "stop swarm-comm-bench failed" in err
    assert stack.events[-2:] == ["start swarm-comm", "start swarm-comm-bench"]
    assert "open" not in stack.events and fake.commands == []


def test_no_gpio_skips_the_services_step(fake_device, run, image, stack):
    fake = fake_device()
    stack.make()
    assert run("--port", fake.port, "--no-gpio", "--services-file", stack.path, "flash", image)[0] == 0
    assert not any(e.startswith(("is-active", "stop", "start")) for e in stack.events)


def test_missing_or_broken_services_file(fake_device, run, image, stack, tmp_path):
    fake = fake_device()
    stack.make()
    assert run("--port", fake.port, "--services-file", tmp_path / "absent.yaml", "flash", image)[0] == 0  # nothing to stop
    broken = tmp_path / "broken.yaml"
    broken.write_text("services: nope")
    rc, _, err = run("--port", fake.port, "--services-file", broken, "flash", image)
    assert rc == 1 and "services" in err


def test_services_file_default_comes_from_the_env_file(fake_device, run, image, stack, monkeypatch, tmp_path):
    fake = fake_device()
    stack.make()
    env = tmp_path / "esp32.env"
    env.write_text(f"ESP32_SERVICES_FILE={stack.path}\n")
    monkeypatch.setenv("ESP32_ENV_FILE", str(env))
    assert run("--port", fake.port, "flash", image)[0] == 0
    assert "stop swarm-comm" in stack.events


def test_unplugged_adapter_mid_transfer_is_exit_1_not_a_traceback(fake_device, run, image, stack, monkeypatch):
    import serial

    class Unplugged(ClosingSerial):
        def write(self, data):
            if data[:1] == b"\xa5" and data[1] == 2:
                raise serial.SerialException("device disconnected")
            return self._ser.write(data)

    real = cli.link.open_port
    fake = fake_device()
    stack.make()
    monkeypatch.setattr(cli, "open_serial", lambda port, baud: Unplugged(real(port, baud), stack.events))
    rc, _, err = run("--port", fake.port, "--services-file", stack.path, "flash", image)
    assert rc == 1 and "I/O error" in err and "device disconnected" in err
    assert stack.events[-2:] == ["start swarm-comm", "start swarm-comm-bench"]  # still restarted


def test_a_dead_terminal_after_sighup_does_not_stop_the_cleanup(fake_device, run, image, stack, monkeypatch):
    """After a dropped SSH session stdout/stderr raise EIO; the services must still be started again."""

    class DeadTerminal:
        def write(self, _text):
            raise OSError(5, "Input/output error")

        def flush(self):
            raise OSError(5, "Input/output error")

    fake = fake_device(Mode(on_frame=lambda seq: seq == 1 and os.kill(os.getpid(), signal.SIGHUP)))
    stack.make()
    real_err, real_out = sys.stderr, sys.stdout
    monkeypatch.setattr(cli.sys, "stderr", DeadTerminal())
    monkeypatch.setattr(cli.sys, "stdout", DeadTerminal())
    try:
        rc = cli.main(["--port", fake.port, "--services-file", str(stack.path), "flash", str(image)])
    finally:
        monkeypatch.setattr(cli.sys, "stderr", real_err)
        monkeypatch.setattr(cli.sys, "stdout", real_out)
    assert rc == 1 and stack.events[-2:] == ["start swarm-comm", "start swarm-comm-bench"]
    assert "abort" in fake.events and fake.host_baud() == 115200


# ---- signals -----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_a_signal_mid_transfer_unwinds_like_an_error(fake_device, run, image, stack, signum):
    """SIGTERM / SIGHUP (dropped SSH session): OTA aborted, baud restored, services restarted, handlers put back."""
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    fake = fake_device(Mode(on_frame=lambda seq: seq == 2 and os.kill(os.getpid(), signum)))
    stack.make()

    rc, out, err = run("--port", fake.port, "--services-file", stack.path, "--json", "flash", image)

    assert rc == 1 and f"interrupted by {signal.Signals(signum).name}" in err and json.loads(out)["result"] == "error"
    assert "unconfirmed" not in err  # only a signal after ota_end says the new image may be running
    assert "abort" in fake.events and fake.flashed is None and "ota_end" not in fake.events  # the device left the OTA
    assert fake.host_baud() == 115200
    assert stack.events[-3:] == ["close", "start swarm-comm", "start swarm-comm-bench"]
    assert {s: signal.getsignal(s) for s in before} == before


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_after_ota_end_says_the_new_image_may_run_unconfirmed(fake_device, run, image, signum):
    """No abort once ota_end is out (as before), but the message must not hide that the ESP32 now has the new image."""
    fake = fake_device(Mode(no_hello=True))  # the host is still waiting for the hello when the signal comes
    end = fake.cmd_ota_end
    fake.cmd_ota_end = lambda cmd: (end(cmd), fake._schedule(0.05, lambda: os.kill(os.getpid(), signum)))

    rc, out, err = run("--port", fake.port, "--no-gpio", "--json", "flash", image)

    doc = json.loads(out)
    name = signal.Signals(signum).name
    assert rc == 1 and doc["result"] == "error" and doc["exit_code"] == 1
    for text in (doc["error"], err):
        assert f"interrupted by {name}" in text and "unconfirmed" in text and "30 s" in text and "rolls back" in text
    assert "ota_end" in fake.events and "abort" not in fake.events  # no abort after ota_end
    assert fake.pending and fake.fw == "2.0.0"  # what the message warns about is really the case
    assert fake.host_baud() == 115200


class SignalDuringStart(FakeSystemctl):
    """Raises `signum` at our own process while the first service is being started again (the restart phase)."""

    def __init__(self, *args, signum, **kwargs):
        super().__init__(*args, **kwargs)
        self.signum, self.sent, self.dispositions = signum, False, []

    def start(self, name):
        if not self.sent:
            self.sent = True
            self.dispositions = [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]
            os.kill(os.getpid(), self.signum)
            time.sleep(0.05)  # let the interpreter run the Python-level handler, if there is one
        super().start(name)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_signal_during_the_restart_does_not_leave_services_stopped(fake_device, run, image, stack, monkeypatch, signum):
    """No signal before it: Interrupted must not escape from restart_stopped; every stopped service is started."""
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    fake = fake_device()
    ctl = SignalDuringStart(stack.events, ("swarm-comm", "swarm-comm-bench"), signum=signum)
    monkeypatch.setattr(cli, "make_systemctl", lambda: ctl)

    rc, out, _ = run("--port", fake.port, "--services-file", stack.path, "--json", "flash", image)

    assert ctl.sent and stack.events[-2:] == ["start swarm-comm", "start swarm-comm-bench"]
    assert ctl.active == {"swarm-comm", "swarm-comm-bench"}
    assert rc == 0 and json.loads(out)["result"] == "flashed"  # the flash itself had finished; the signal was ignored
    assert ctl.dispositions == [signal.SIG_IGN] * 3  # also what a child (systemctl) inherits: Ctrl-C does not kill it
    assert {s: signal.getsignal(s) for s in before} == before


def test_an_earlier_signal_still_ends_with_exit_1_and_a_second_one_in_the_restart_is_ignored(fake_device, run, image, stack, monkeypatch):
    fake = fake_device(Mode(on_frame=lambda seq: seq == 2 and os.kill(os.getpid(), signal.SIGTERM)))
    ctl = SignalDuringStart(stack.events, ("swarm-comm", "swarm-comm-bench"), signum=signal.SIGINT)
    monkeypatch.setattr(cli, "make_systemctl", lambda: ctl)

    rc, out, err = run("--port", fake.port, "--services-file", stack.path, "--json", "flash", image)

    assert rc == 1 and "interrupted by SIGTERM" in err and json.loads(out)["result"] == "error"
    assert ctl.sent and stack.events[-2:] == ["start swarm-comm", "start swarm-comm-bench"]
    assert "abort" in fake.events and fake.host_baud() == 115200


def test_signal_handlers_are_restored_after_an_ordinary_run(fake_device, run):
    fake = fake_device()
    before = signal.getsignal(signal.SIGTERM)
    run("--port", fake.port, "--no-gpio", "info")
    assert signal.getsignal(signal.SIGTERM) is before


# ---- GPIO commands -----------------------------------------------------------------------------------------------------------

def test_reset_and_release_use_the_configured_lines(run, monkeypatch):
    calls = []
    monkeypatch.setattr(cli.gpio, "reset", lambda chip, line, **kw: calls.append(("reset", chip, line, kw)))
    monkeypatch.setattr(cli.gpio, "release", lambda chip, lines, **kw: calls.append(("release", chip, list(lines))))

    assert run("reset")[0] == 0
    assert run("--gpio-chip", "gpiochip4", "--en-line", "17", "reset")[0] == 0
    assert run("release")[0] == 0
    assert run("--method", "bootloader", "release")[0] == 0
    assert run("--method", "bootloader", "reset")[0] == 0
    assert calls == [
        ("reset", "gpiochip0", 23, {"boot_line": None}),  # GPIO24 stays untouched for uart_ota
        ("reset", "gpiochip4", 17, {"boot_line": None}),
        ("release", "gpiochip0", [23]),
        ("release", "gpiochip0", [23, 24]),
        ("reset", "gpiochip0", 23, {"boot_line": 24}),
    ]


def test_gpio_failure_is_exit_1(run, monkeypatch):
    def broken(*_a, **_k):
        raise cli.gpio.GpioError("no /dev/gpiochip0")

    monkeypatch.setattr(cli.gpio, "reset", broken)
    rc, _, err = run("reset")
    assert rc == 1 and "gpiochip0" in err


def test_reset_wait_hello(fake_device, run, monkeypatch):
    fake = fake_device()
    monkeypatch.setattr(cli.gpio, "reset", lambda *a, **k: fake._schedule(0.05, lambda: fake._boot("ext")))
    rc, out, _ = run("--port", fake.port, "reset", "--wait-hello")
    assert rc == 0 and "hello received" in out and "24:6F:28:AA:BB:CC" in out


def test_reset_wait_hello_without_a_hello_is_exit_1(fake_device, run, monkeypatch):
    fake = fake_device(Mode(no_hello=True))
    monkeypatch.setattr(cli.gpio, "reset", lambda *a, **k: fake._schedule(0.05, lambda: fake._boot("ext")))
    rc, _, err = run("--port", fake.port, "reset", "--wait-hello")
    assert rc == 1 and "no hello" in err


# ---- settings ----------------------------------------------------------------------------------------------------------------

def test_settings_precedence_flag_over_environment_over_files_over_default(tmp_path):
    drone = tmp_path / "drone.env"
    drone.write_text("ESP32_PORT=/dev/from-drone-env\nESP32_BAUD=57600\n")
    esp32 = tmp_path / "esp32.env"
    esp32.write_text("ESP32_OTA_BAUD=230400\nESP32_BAUD=9600\n")
    environ = {"SWARM_ENV_FILE": str(drone), "ESP32_ENV_FILE": str(esp32)}

    s = settings.resolve({}, environ)
    assert (s.port, s.ota_baud, s.chunk, s.method, s.en_line, s.boot_line) == ("/dev/from-drone-env", 230400, 1024, "uart_ota", 23, 24)
    assert s.baud == 9600  # esp32.env before drone.env
    assert s.gpio_chip == "gpiochip0" and s.services_file == "/etc/swarm/services.yaml" and s.use_gpio and not s.json

    s = settings.resolve({"port": "/dev/flag"}, {**environ, "ESP32_PORT": "/dev/env", "ESP32_OTA_BAUD": "921600"})
    assert (s.port, s.ota_baud) == ("/dev/flag", 921600)
    s = settings.resolve({}, {**environ, "ESP32_PORT": "/dev/env"})
    assert s.port == "/dev/env"
    s = settings.resolve({"no_gpio": True, "json": True}, {})
    assert not s.use_gpio and s.json and s.port == "/dev/serial0" and s.baud == 115200 and s.ota_baud == 460800


# ---- real processes (module entry point, wrapper-style invocation from the repo root) -----------------------------------------

def run_module(*args, cwd=REPO):
    env = {**os.environ, "PYTHONPATH": "app", "PYTHONDONTWRITEBYTECODE": "1", "SWARM_ENV_FILE": "/nonexistent", "ESP32_ENV_FILE": "/nonexistent"}
    return subprocess.run([sys.executable, "-m", "swarm.esp32.cli", *map(str, args)], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)


def test_module_help_runs_from_the_repo_root():
    proc = run_module("--help")
    assert proc.returncode == 0 and "esp32ctl" in proc.stdout and "flash" in proc.stdout


def test_module_info_and_flash_over_the_pty_in_a_subprocess(fake_device, image):
    fake = fake_device()
    proc = run_module("--port", fake.port, "--no-gpio", "info", "--json")
    assert proc.returncode == 0 and json.loads(proc.stdout)["fw"] == "1.0.0"
    proc = run_module("--port", fake.port, "--no-gpio", "--json", "flash", image)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["result"] == "flashed" and fake.flashed == IMAGE and fake.host_baud() == 115200
    assert run_module("--port", fake.port, "--no-gpio", "--json", "flash", image).returncode == 0  # skipped
    assert [c["cmd"] for c in fake.commands].count("ota_begin") == 1


def test_a_real_sigterm_to_the_process_restores_the_baud_and_aborts(fake_device, image):
    fake = fake_device(Mode(on_frame=None))
    env = {**os.environ, "PYTHONPATH": "app", "SWARM_ENV_FILE": "/nonexistent", "ESP32_ENV_FILE": "/nonexistent"}
    # a slow transfer: the device does not ACK seq 1, so the process sits in its retry loop (5 x 1 s with the real timeouts)
    fake.mode.drop_ack_always_seq = 1
    proc = subprocess.Popen([sys.executable, "-m", "swarm.esp32.cli", "--port", fake.port, "--no-gpio", "flash", str(image)], cwd=REPO,
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = __import__("time").monotonic() + 10
    while (1, "dup") not in fake.frames and __import__("time").monotonic() < deadline:
        __import__("time").sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    _, err = proc.communicate(timeout=20)
    assert proc.returncode == 1 and "interrupted by SIGTERM" in err
    assert "abort" in fake.events and fake.host_baud() == 115200
