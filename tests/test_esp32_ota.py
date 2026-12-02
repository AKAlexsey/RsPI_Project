"""The UART OTA host (swarm.esp32.ota) and the link helpers against the pty device simulator (tests/fake_esp32.py).

The simulator checks the speed the host sets on the pty, so a transfer that works proves the baud switch, and the
asserts on `host_baud()` prove the fall back to 115200 on every exit path.
"""

import dataclasses
import hashlib
import time

import pytest
from fake_esp32 import FAST, FakeEsp32, Mode, fake_device, make_image  # noqa: F401 (fake_device is a fixture)

from swarm.esp32 import link, ota
from swarm.esp32.link import Link

OPTIONS = ota.OtaOptions(baud=460800, chunk=1024)
IMAGE = make_image(5000, "2.0.0")  # 5 frames at 1024 bytes, the last one short
SHA = hashlib.sha256(IMAGE).hexdigest()


@pytest.fixture
def open_link():
    opened = []

    def make(fake: FakeEsp32, serial_wrapper=lambda s: s) -> Link:
        lk = Link(serial_wrapper(link.open_port(fake.port, 115200)), 115200)
        opened.append(lk)
        return lk

    yield make
    for lk in opened:
        lk.close()


def run_flash(lk, options=OPTIONS, timeouts=FAST, **kwargs):
    return ota.flash(lk, IMAGE, options, timeouts, **kwargs)


class Recorder:
    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1


# ---- happy path -----------------------------------------------------------------------------------------------------

def test_full_flash_at_460800_confirms_and_falls_back_to_115200(fake_device, open_link):
    fake = fake_device()
    lk = open_link(fake)
    progress = []

    result = run_flash(lk, progress=lambda sent, total, rate: progress.append((sent, total)))

    assert fake.flashed == IMAGE
    assert result.confirmed and result.baud == 460800 and result.chunk == 1024
    assert result.frames == 5 and result.resends == 0
    assert result.hello["sha256"] == SHA and result.hello["fw"] == "2.0.0"
    assert fake.rx_bauds == {115200, 460800}  # begin at 115200, frames at 460800
    assert fake.host_baud() == 115200
    assert fake.mismatch == 0
    assert "confirm" in fake.events and not fake.pending
    assert progress[-1] == (5000, 5000) and progress[0] == (1024, 5000)
    assert [c["cmd"] for c in fake.commands] == ["ota_begin", "ota_end", "ota_confirm"]
    assert fake.commands[0] == {"cmd": "ota_begin", "size": 5000, "sha256": SHA, "baud": 460800, "chunk": 1024}


def test_ota_ready_at_115200_means_no_baud_switch(fake_device, open_link):
    fake = fake_device(Mode(ready_baud=115200))
    result = run_flash(open_link(fake))
    assert result.baud == 115200 and fake.flashed == IMAGE
    assert fake.rx_bauds == {115200}


def test_device_lowers_baud_and_chunk(fake_device, open_link):
    fake = fake_device(Mode(max_baud=230400, max_chunk=512))
    result = run_flash(open_link(fake))
    assert (result.baud, result.chunk, result.frames) == (230400, 512, 10)
    assert fake.rx_bauds == {115200, 230400} and fake.host_baud() == 115200


def test_boot_noise_and_junk_lines_do_not_disturb(fake_device, open_link):
    fake = fake_device(Mode(noise=True, hello_noise=True))
    result = run_flash(open_link(fake))
    assert result.confirmed and fake.flashed == IMAGE


def test_missing_ota_ok_is_survived_when_the_hello_arrives_later(fake_device, open_link):
    fake = fake_device(Mode(no_ota_ok=True, reboot_delay_s=0.7))  # slower than end_s (0.5 s): the host is back at 115200 by then
    result = run_flash(open_link(fake))
    assert result.confirmed and any("no ota_ok" in w for w in result.warnings)
    assert fake.host_baud() == 115200


def test_no_confirm_leaves_the_image_pending_and_the_device_rolls_back(fake_device, open_link):
    fake = fake_device(Mode(confirm_deadline_s=0.3))
    result = run_flash(open_link(fake), ota.OtaOptions(baud=460800, chunk=1024, confirm=False))
    assert not result.confirmed and fake.pending and any("rolls back" in w for w in result.warnings)
    assert "confirm" not in fake.events
    time.sleep(0.5)
    assert "rollback" in fake.events and fake.fw == "1.0.0" and not fake.pending


def test_confirm_is_repeated_when_the_reply_is_lost(fake_device, open_link):
    fake = fake_device(Mode(drop_confirmed_once=True))
    assert run_flash(open_link(fake)).confirmed
    assert [c["cmd"] for c in fake.commands].count("ota_confirm") == 2


# ---- retries ---------------------------------------------------------------------------------------------------------

def test_lost_ack_is_resent_and_the_frame_is_written_once(fake_device, open_link):
    fake = fake_device(Mode(drop_ack_once_seq=2))
    result = run_flash(open_link(fake))
    assert result.resends == 1 and fake.flashed == IMAGE
    assert [s for s in fake.frames if s[0] == 2] == [(2, "written-ack-dropped"), (2, "dup")]


def test_crc_nak_is_resent(fake_device, open_link):
    fake = fake_device(Mode(crc_nak_once_seq=1))
    result = run_flash(open_link(fake))
    assert result.resends == 1 and fake.flashed == IMAGE
    assert (1, "crc-injected") in fake.frames


def test_seq_nak_is_resent(fake_device, open_link):
    fake = fake_device(Mode(seq_nak_once_seq=3))
    result = run_flash(open_link(fake))
    assert result.resends == 1 and fake.flashed == IMAGE


def test_stale_ack_for_the_previous_seq_does_not_count(fake_device, open_link):
    fake = fake_device(Mode(stale_ack_once_seq=2))
    result = run_flash(open_link(fake))
    assert result.resends == 1 and fake.flashed == IMAGE
    assert not any(kind == "seq" for _, kind in fake.frames)  # a host that took the stale ACK would run ahead of the device


def test_abort_after_five_failed_tries_of_one_seq(fake_device, open_link):
    fake = fake_device(Mode(drop_ack_always_seq=1))
    recover = Recorder()
    lk = open_link(fake)
    with pytest.raises(ota.OtaError, match="seq 1: no ACK after 5 tries"):
        run_flash(lk, recover=recover)
    assert [s for s in fake.frames if s[0] == 1] == [(1, "written-ack-dropped")] + [(1, "dup")] * 4  # exactly 5 tries
    assert "abort" in fake.events and "ota_end" not in fake.events
    assert fake.host_baud() == 115200 and recover.calls == 0  # aborted cleanly: the device answers at 115200
    assert lk.alive(FAST)


class HalfFrame:
    """A serial port that is cut off in the middle of frame seq 2 (stands for a signal during the write)."""

    def __init__(self, ser):
        object.__setattr__(self, "_ser", ser)

    def __getattr__(self, name):
        return getattr(self._ser, name)

    def __setattr__(self, name, value):
        setattr(self._ser, name, value)

    def write(self, data):
        if data[:1] == b"\xa5" and data[1] == 2:
            self._ser.write(data[: len(data) // 2])
            self._ser.flush()
            raise KeyboardInterrupt
        return self._ser.write(data)


def test_abort_is_understood_after_the_device_parser_was_left_mid_frame(fake_device, open_link):
    """The host is cut off in the middle of a frame; the abort line must not be eaten as frame data."""
    fake = fake_device(Mode(gap_s=0.05))
    lk = open_link(fake, HalfFrame)
    with pytest.raises(KeyboardInterrupt):
        run_flash(lk)
    assert "abort" in fake.events  # parser_reset_s (0.08) > the device gap (0.05)
    assert fake.host_baud() == 115200


def test_without_the_silent_gap_the_abort_would_be_swallowed(fake_device, open_link):
    """Control for the test above: with no gap before the abort the simulator (like the firmware) eats it as frame data."""
    fake = fake_device(Mode(gap_s=0.05))
    lk = open_link(fake, HalfFrame)
    no_gap = dataclasses.replace(FAST, parser_reset_s=0.0, abort_tries=1)  # one try: a second abort would come after the gap anyway
    recover = Recorder()
    with pytest.raises(KeyboardInterrupt):
        run_flash(lk, timeouts=no_gap, recover=recover)
    assert "abort" not in fake.events


# ---- device errors ---------------------------------------------------------------------------------------------------

def test_device_error_during_the_transfer_is_final_and_no_abort_is_sent(fake_device, open_link):
    fake = fake_device(Mode(error_at_seq=2))
    with pytest.raises(ota.OtaError, match="write"):
        run_flash(open_link(fake))
    assert "abort" not in fake.events and fake.host_baud() == 115200
    assert [s for s in fake.frames if s[0] == 2] == [(2, "write-error")]  # not retried


def test_busy_device_refuses_ota_begin(fake_device, open_link):
    fake = fake_device(Mode(busy=True))
    with pytest.raises(ota.OtaError, match="busy"):
        run_flash(open_link(fake))
    assert "abort" not in fake.events and fake.host_baud() == 115200


def test_sha_mismatch_at_ota_end_is_reported_and_the_old_firmware_keeps_running(fake_device, open_link):
    fake = fake_device(Mode(sha_mismatch_at_end=True))
    lk = open_link(fake)
    with pytest.raises(ota.OtaError, match="sha256"):
        run_flash(lk)
    assert fake.fw == "1.0.0" and fake.flashed is None and "abort" not in fake.events
    assert fake.host_baud() == 115200
    assert lk.info(FAST)["fw"] == "1.0.0"  # talking again at 115200


def test_silent_device_fails_after_the_abort_attempts_and_the_board_is_reset(fake_device, open_link):
    fake = fake_device(Mode(silent=True))
    recover = Recorder()
    with pytest.raises(ota.OtaError, match="no ota_ready"):
        run_flash(open_link(fake), recover=recover)
    assert recover.calls == 1 and fake.host_baud() == 115200


@pytest.mark.parametrize("mode", [Mode(ready_baud=921600), Mode(ready_baud=3000000), Mode(ready_baud=100), Mode(ready_chunk=100),
                                  Mode(ready_chunk=2048)])
def test_invalid_ota_ready_aborts_the_update(fake_device, open_link, mode):
    fake = fake_device(mode)
    options = ota.OtaOptions(baud=460800, chunk=1024)
    with pytest.raises(ota.OtaError, match="ota_ready"):
        run_flash(open_link(fake), options)
    assert fake.flashed is None and "ota_end" not in fake.events and fake.host_baud() == 115200


def test_a_device_stuck_at_a_new_baud_is_reset_after_the_abort(fake_device, open_link):
    """ota_ready asks for 921600 although 460800 was requested: the device is gone to 921600, the abort at 115200 is not heard."""
    fake = fake_device(Mode(ready_baud=921600))
    recover = Recorder()
    with pytest.raises(ota.OtaError):
        run_flash(open_link(fake), recover=recover)
    assert recover.calls == 1


# ---- after the transfer -----------------------------------------------------------------------------------------------

def test_no_hello_after_the_reboot_is_an_error_and_never_aborts(fake_device, open_link):
    fake = fake_device(Mode(no_hello=True))
    recover = Recorder()
    with pytest.raises(ota.OtaError, match="roll"):
        run_flash(open_link(fake), recover=recover)
    assert "abort" not in fake.events and "confirm" not in fake.events and recover.calls == 0
    assert fake.host_baud() == 115200


def test_hello_with_another_sha_is_not_confirmed_and_the_device_rolls_back(fake_device, open_link):
    fake = fake_device(Mode(hello_sha="0" * 64, confirm_deadline_s=0.3))
    with pytest.raises(ota.OtaError, match="roll back"):
        run_flash(open_link(fake))
    assert "confirm" not in fake.events and "abort" not in fake.events
    time.sleep(0.5)
    assert "rollback" in fake.events and fake.fw == "1.0.0"


# ---- argument checks --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("options", [ota.OtaOptions(baud=500000), ota.OtaOptions(chunk=100), ota.OtaOptions(chunk=5000)])
def test_invalid_options_are_refused_before_anything_is_sent(fake_device, open_link, options):
    fake = fake_device()
    with pytest.raises(ota.OtaError):
        run_flash(open_link(fake), options)
    assert fake.commands == []


# ---- link helpers -------------------------------------------------------------------------------------------------------

def test_info_ping_and_set_id(fake_device, open_link):
    fake = fake_device(drone_id="")
    lk = open_link(fake)
    info = lk.info(FAST)
    assert info["mac"] == "24:6F:28:AA:BB:CC" and info["fw"] == "1.0.0" and info["id"] == "" and info["partition"] == "ota_0"
    pong, rtt = lk.ping(FAST)
    assert "uptime_ms" in pong and 0 <= rtt < 0.15
    assert lk.set_id("DRONE_7", FAST)["id"] == "DRONE_7" and fake.id == "DRONE_7"
    assert lk.info(FAST)["id"] == "DRONE_7"


def test_info_resends_while_the_device_is_still_booting(fake_device, open_link):
    fake = fake_device(Mode(silent_info_count=2))
    assert open_link(fake).info(FAST)["fw"] == "1.0.0"
    assert [c["cmd"] for c in fake.commands].count("info") == 3


def test_info_gives_up_after_three_tries(fake_device, open_link):
    fake = fake_device(Mode(silent_info_count=99))
    with pytest.raises(link.DeviceSilent):
        open_link(fake).info(FAST)
    assert [c["cmd"] for c in fake.commands].count("info") == 3


def test_info_ignores_banner_noise_and_unsolicited_hello(fake_device, open_link):
    fake = fake_device(Mode(noise=True))
    lk = open_link(fake)
    fake._send({"evt": "hello", "proto": 1})  # unsolicited, arrives before the reply
    assert lk.info(FAST)["evt"] == "info"


def test_set_id_rejects_invalid_ids_locally(fake_device, open_link):
    fake = fake_device()
    with pytest.raises(ValueError):
        open_link(fake).set_id("drone 1", FAST)
    assert fake.commands == []


def test_device_error_event_for_a_command_is_reported(fake_device, open_link):
    fake = fake_device()
    lk = open_link(fake)
    fake.cmd_info = lambda _c: fake._send({"evt": "error", "reason": "unknown_cmd", "cmd": "info"})
    with pytest.raises(link.DeviceError, match="unknown_cmd"):
        lk.info(FAST)


def test_overlong_lines_are_dropped_and_do_not_swallow_the_next_line():
    class Scripted:
        baudrate = 115200
        in_waiting = 0

        def __init__(self, chunks):
            self.chunks = list(chunks)

        def read(self, _n):
            return self.chunks.pop(0) if self.chunks else b""

    long_line = b'{"evt":"junk","p":"' + b"a" * 700 + b'"}\n'
    ser = Scripted([long_line[:300], long_line[300:], b'{"evt":"pong"}\n'])
    lk = Link(ser)
    assert lk.wait(lambda e: e.get("evt") == "pong", 1.0) == {"evt": "pong"}
