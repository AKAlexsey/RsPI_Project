"""app/scripts/api_read.py against the fake services (and with nothing running)."""

import importlib.util
import pathlib
import re
import threading
import time

import pytest

from fake_services import FakeEsp32, FakeFc, FakeTof, run_dir, tof_frame_payload  # noqa: F401

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts"


def load():
    spec = importlib.util.spec_from_file_location("api_read", SCRIPTS / "api_read.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_prints_every_value_with_age_and_staleness_and_exits_0(run_dir, capsys):
    with FakeFc() as fc, FakeTof() as tof:
        fc.publish_all()
        tof.publish_all()
        # the snapshot has no frames: keep publishing one while the script runs
        stop = threading.Event()

        def feed():
            while not stop.is_set():
                tof.publish("tof.frame", tof_frame_payload(sensor=0))
                time.sleep(0.02)

        thread = threading.Thread(target=feed)
        thread.start()
        try:
            assert load().main(["--wait-s", "1"]) == 0
        finally:
            stop.set()
            thread.join()
    out = capsys.readouterr().out
    for label in ("fc.service", "fc.status", "fc.attitude", "fc.position", "fc.lidar_altitude", "fc.flow", "fc.battery", "fc.gps", "tof.service", "tof.obstacles", "tof.health"):
        assert label in out
    assert "mode=GUIDED armed=True guided=True" in out
    assert re.search(r"^fc\.events +1 recent, last: \[info\] EKF3 IMU0 is using GPS \[snapshot\]$", out, re.M)  # seeded from the snapshot
    assert "age" in out and "ok " in out and "STALE" not in out
    assert "up_min_m=2.000" in out and "sector yaw    90.0" in out
    assert "5 sensors" in out and "sensor 4 ch4" in out
    assert "None (never received)" not in out.split("tof.frames")[0]  # every fc and tof topic had a value


def test_prints_the_esp32_values_and_sends_nothing(run_dir, capsys):
    with FakeEsp32() as esp32:
        esp32.publish_all()
        assert load().main(["--wait-s", "1"]) == 0
        assert esp32.received == [] and esp32.sent == []  # read-only: no send, no mesh message (the snapshot is built in)
    out = capsys.readouterr().out
    for label in ("esp32.service", "esp32.link", "esp32.peers", "esp32.status"):
        assert re.search(rf"^{re.escape(label)} +age +\d+\.\d+ s +ok", out, re.M)
    assert "connected=True proto=2 fw=0.2.0 id=DRONE_1" in out and "caps=mesh,ota" in out
    assert "2 peers" in out and "peer DRONE_2" in out and "active" in out and "peer DRONE_3" in out and "lost" in out
    assert re.search(r"state_v1 age +0\.\d+ s +ok +armed=False mode=STABILIZE guided=False alt_m=0.52 bat_pct=77 fc=True", out)
    assert "state_v1 None (no esp32.peer_state yet)" in out  # DRONE_3 never sent a state
    assert "tx_ok=10 tx_fail=1 rx=25" in out
    assert re.search(r"^fc\.status +None \(never received\)$", out, re.M)


def test_nothing_running_exits_2_with_a_hint(run_dir, capsys):
    assert load().main(["--wait-s", "0.1"]) == 2
    assert "are swarm-fc, swarm-tof and swarm-comm running" in capsys.readouterr().out


def test_one_service_only_shows_none_for_the_other(run_dir, capsys):
    with FakeTof() as tof:
        tof.publish_all()
        assert load().main(["--wait-s", "1"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"^fc\.status +None \(never received\)$", out, re.M)
    assert re.search(r"^tof\.health +age +\d+\.\d+ s +ok", out, re.M)


def test_watch_prints_blocks_until_the_time_is_up(run_dir, capsys):
    with FakeFc() as fc:
        fc.publish_all()
        assert load().main(["--watch", "--seconds", "0.5", "--interval", "0.2", "--wait-s", "1"]) == 0
    out = capsys.readouterr().out
    assert out.count("---") >= 2 * 2 and out.count("fc.status") >= 2


def test_bad_interval_is_refused(run_dir, capsys):
    with pytest.raises(SystemExit):
        load().main(["--interval", "0"])
