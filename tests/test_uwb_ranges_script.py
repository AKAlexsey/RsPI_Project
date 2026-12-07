"""track E: U5 - app/scripts/uwb_ranges.py against the fake bus services: UWB present, old firmware, nothing running."""

import importlib.util
import json
import pathlib
import threading
import time

from fake_services import FakeEsp32, esp32_ranges_payload, run_dir, uwb_entry  # noqa: F401

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts"


def load():
    spec = importlib.util.spec_from_file_location("uwb_ranges", SCRIPTS / "uwb_ranges.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Feed:
    """Keeps publishing `esp32.ranges` (a snapshot does not carry them live) while the script runs."""

    def __init__(self, esp32, stale_after_ms=3000):
        self.esp32, self.stop, self.stale_after_ms = esp32, threading.Event(), stale_after_ms
        self.thread = threading.Thread(target=self.run)

    def run(self):
        while not self.stop.is_set():
            self.esp32.publish("esp32.ranges", esp32_ranges_payload(uwb_entry("DRONE_2", 2.5), uwb_entry("DRONE_3", 4.0, 70), stale_after_ms=self.stale_after_ms))
            time.sleep(0.05)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()


def test_prints_the_state_and_the_live_ranges_and_exits_0(run_dir, capsys):
    with FakeEsp32(uwb=True) as esp32:
        esp32.publish_all()
        with Feed(esp32):
            assert load().main(["--seconds", "0.3", "--interval", "0.1", "--wait-s", "2"]) == 0
        assert esp32.received == []  # read-only: no command, no lease
    out = capsys.readouterr().out
    assert "UWB: state=ranging dev_id=0xDECA0302 participants=3 ok=120 fail=2 outlier=1 sched_age_ms=300" in out
    assert "DRONE_2" in out and "2.500 m" in out and "quality  90" in out and "DRONE_3" in out and "4.000 m" in out and "ok" in out
    assert "not available" not in out


def test_old_firmware_prints_not_available_and_exits_0(run_dir, capsys):
    with FakeEsp32(uwb=False) as esp32:
        esp32.publish_all()
        assert load().main(["--seconds", "5", "--wait-s", "2"]) == 0  # returns at once: nothing to watch
    out = capsys.readouterr().out
    assert out.startswith("UWB: not available") and 'no "uwb" capability' in out and "ranging" not in out


def test_a_module_that_reports_absent_is_not_available(run_dir, capsys):
    with FakeEsp32(uwb=True) as esp32:
        from fake_services import esp32_status_payload, uwb_status_object

        esp32.publish_all()
        esp32.publish("esp32.status", esp32_status_payload(uwb=uwb_status_object("absent", dev_id=None, participants=0)))
        assert load().main(["--wait-s", "1"]) == 0
    assert "UWB: not available (module state absent)" in capsys.readouterr().out


def test_json_waits_for_a_fresh_range_and_prints_one_object(run_dir, capsys):
    with FakeEsp32(uwb=True) as esp32:
        esp32.publish_all()
        with Feed(esp32):
            assert load().main(["--json", "--seconds", "2", "--wait-s", "2"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["available"] and data["caps_uwb"] and data["state"] == "ranging" and data["participants"] == 3
    assert [(r["peer"], r["distance_m"], r["quality"], r["stale"]) for r in data["ranges"]] == [("DRONE_2", 2.5, 90, False), ("DRONE_3", 4.0, 70, False)]


def test_json_on_old_firmware_returns_at_once_with_no_ranges(run_dir, capsys):
    with FakeEsp32(uwb=False) as esp32:
        esp32.publish_all()
        started = time.monotonic()
        assert load().main(["--json", "--seconds", "30", "--wait-s", "2"]) == 0
        assert time.monotonic() - started < 10  # no 30 s wait for something that cannot come
    data = json.loads(capsys.readouterr().out)
    assert data == {"available": False, "caps_uwb": False, "state": None, "participants": None, "ranges": []}


def test_nothing_running_exits_2_with_a_hint(run_dir, capsys):
    assert load().main(["--wait-s", "0.1"]) == 2
    assert "swarm-comm" in capsys.readouterr().out
