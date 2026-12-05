"""swarm.tof.service with a fake sensor driver and a manual clock (no I2C, no vl53l5cx_ctypes)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import yaml
from tof_fakes import Clock, FakeBackend, FakePublisher, FakeServer, cfg_dict, make_config

from swarm import bus
from swarm.tof import service as svc
from swarm.tof.sensors import SensorError

APP = Path(__file__).resolve().parent.parent / "app"


class Rig:
    def __init__(self, config=None, present=(0, 1, 2, 3, 4, 5), problems=None):
        self.clock = Clock()
        self.backend = FakeBackend(self.clock, present)
        self.pub = FakePublisher()
        self.server = FakeServer(self.clock)
        config = make_config() if config is None and not problems else config
        self.service = svc.TofService(config, problems, self.backend, self.pub, self.server, clock=self.clock)
        self.backend.on_open = self.service.pump

    def run(self, seconds: float, step_s: float = 0.0) -> None:
        end = self.clock() + seconds
        while self.clock() < end:
            self.service.step()
            if step_s:
                self.clock.advance(step_s)

    def states(self) -> dict[str, str]:
        return {e["name"]: e["state"] for e in self.service.health_payload(self.clock())["sensors"]}


@pytest.fixture()
def rig():
    return Rig()


# ---------------------------------------------------------------------------------------------- healthy run


def test_all_enabled_sensors_come_up_and_publish_frames(rig):
    rig.run(3)
    assert rig.states() == {"front": "ok", "right": "ok", "rear": "ok", "left": "ok", "top": "ok"}
    assert 5 not in rig.backend.probes  # the disabled sensor is never touched
    assert rig.pub.last("tof.service")["state"] == "ok"
    assert rig.pub.last("tof.service")["detail"] == "5 sensors ok"
    frames = rig.pub.topic("tof.frame")
    assert {f["sensor"] for f in frames} == {0, 1, 2, 3, 4}
    assert len(frames) > 5 * 10  # about 15 Hz each over 3 s


def test_frame_payload_matches_the_contract(rig):
    rig.run(1)
    frame = next(f for f in rig.pub.topic("tof.frame") if f["sensor"] == 1)
    assert frame["v"] == 1 and isinstance(frame["ts_ms"], int)
    assert (frame["channel"], frame["yaw_deg"], frame["res"]) == (1, 90, 4)
    assert len(frame["distance_mm"]) == 16 and len(frame["status"]) == 16
    assert frame["pose"] == {"pos_m": [0.0, 0.0, 0.0], "yaw_deg": 90, "pitch_deg": 0, "roll_deg": 0}
    assert frame["fov_deg"] == [60.0, 60.0] and frame["max_range_m"] == 4.0
    json.dumps(frame)


def test_obstacles_payload_follows_contract_5_1(rig):
    rig.run(1)
    obs = rig.pub.last("tof.obstacles")
    assert obs["v"] == 1 and isinstance(obs["ts_ms"], int)
    assert [s["sensor"] for s in obs["sectors"]] == [0, 1, 2, 3]  # the top sensor makes no sector
    front = obs["sectors"][0]
    assert (front["yaw_deg"], front["width_deg"], front["valid"], front["max_m"]) == (0, 60.0, True, 4.0)
    assert 0.99 < front["min_m"] < 1.2  # 1.0 m perpendicular, the zone off the axis is a little further
    assert obs["band_m"] == 0.5 and (obs["min_range_m"], obs["max_range_m"]) == (0.02, 4.0)
    assert obs["up_min_m"] == pytest.approx(1.03, abs=0.01) and obs["down_min_m"] is None  # top sees 1.0 m + 3 cm offset
    json.dumps(obs)


def test_health_payload_has_res_hz_and_skips_disabled_sensors(rig):
    rig.run(3)
    health = rig.pub.last("tof.health")
    assert [e["sensor"] for e in health["sensors"]] == [0, 1, 2, 3, 4]
    entry = health["sensors"][0]
    assert (entry["channel"], entry["yaw_deg"], entry["state"], entry["res"], entry["hz"]) == (0, 0, "ok", 4, 15)
    assert 12 <= entry["rate_hz"] <= 16
    assert "loop_ms_avg" in health and "loop_ms_max" in health
    assert rig.backend.settings[0] == (4, 15)


def test_topic_rates(rig):
    rig.run(10)
    assert 9 <= len(rig.pub.topic("tof.service")) <= 11  # 1 Hz
    assert 9 <= len(rig.pub.topic("tof.health")) <= 11
    assert 90 <= len(rig.pub.topic("tof.obstacles")) <= 105  # 10 Hz


def test_sensor_indexes_include_disabled_entries():
    sensors = cfg_dict()["sensors"]
    sensors[0]["enabled"] = False  # front disabled: right keeps index 1
    rig = Rig(make_config(sensors=sensors))
    rig.run(2)
    assert [e["sensor"] for e in rig.service.health_payload(rig.clock())["sensors"]] == [1, 2, 3, 4]
    assert [s["sensor"] for s in rig.pub.last("tof.obstacles")["sectors"]] == [1, 2, 3]


def test_each_sensor_uses_its_own_configured_resolution_and_rate():
    sensors = cfg_dict()["sensors"]
    sensors[1].update(res=8, hz=10)
    rig = Rig(make_config(sensors=sensors))
    rig.run(1)
    assert rig.backend.settings[1] == (8, 10) and rig.backend.settings[0] == (4, 15)
    assert len(next(f for f in rig.pub.topic("tof.frame") if f["sensor"] == 1)["distance_mm"]) == 64


# ---------------------------------------------------------------------------------------------- missing sensors


def test_a_missing_sensor_is_probed_but_never_initialised_and_the_others_run():
    rig = Rig(present=(0, 1, 2, 3))  # channel 4 (top) is not there
    rig.run(3)
    assert rig.states()["top"] == "missing" and rig.states()["front"] == "ok"
    assert 4 in rig.backend.probes and 4 not in rig.backend.opens  # the cheap probe came first and stopped the init
    state = rig.pub.last("tof.service")
    assert state["state"] == "degraded" and "top missing" in state["detail"]
    assert rig.pub.last("tof.frame")["sensor"] != 4


def test_a_sensor_that_appears_is_found_by_the_retry_probe():
    rig = Rig(present=(0, 1, 2, 3))
    rig.run(3)
    probes_before = rig.backend.probes.count(4)
    rig.run(20)
    assert rig.backend.probes.count(4) == probes_before  # not probed again before retry_s (30 s)
    rig.backend.present.add(4)
    rig.run(15)
    assert rig.states()["top"] == "ok" and rig.backend.opens.count(4) == 1
    assert rig.pub.last("tof.service")["state"] == "ok"


def test_the_probe_interval_is_retry_s_from_the_config():
    rig = Rig(make_config(retry_s=5), present=(0,))
    rig.run(30)
    assert 5 <= rig.backend.probes.count(1) <= 7


def test_an_init_failure_is_an_error_and_is_retried_after_retry_s():
    rig = Rig()
    rig.backend.init_fail[2] = "init failed: 5 consecutive I2C errors"
    rig.run(3)
    assert rig.states()["rear"] == "error" and rig.states()["front"] == "ok"
    entry = next(e for e in rig.service.health_payload(rig.clock())["sensors"] if e["name"] == "rear")
    assert "I2C errors" in entry["detail"]
    del rig.backend.init_fail[2]
    rig.run(32)
    assert rig.states()["rear"] == "ok" and rig.backend.opens.count(2) == 2


def test_only_one_init_runs_per_loop_pass():
    rig = Rig()
    rig.service.step()
    assert len(rig.backend.opens) == 1
    rig.service.step()
    assert len(rig.backend.opens) == 2


def test_the_command_channel_and_health_keep_running_during_an_init():
    rig = Rig()
    rig.backend.init_takes_s = 3.0  # the init blocks for 3 s of manual time; on_open = the pump hook of the real backend
    pumped = []
    original = rig.service.pump
    rig.backend.on_open = lambda: (rig.clock.advance(1.2), original(), pumped.append(rig.pub.last("tof.service")))
    rig.service.step()
    assert pumped and pumped[0]["state"] == "starting" and "initialising front" in pumped[0]["detail"]
    entry = next(e for e in rig.service.health_payload(rig.clock())["sensors"] if e["name"] == "front")
    assert entry["init_s"] >= 3.0


# ---------------------------------------------------------------------------------------------- failures while running


def test_a_sensor_failing_in_the_middle_is_error_then_missing_and_the_rest_keep_running():
    rig = Rig()
    rig.run(2)
    rig.backend.handles[1].broken = SensorError("read failed 5 times in a row")
    rig.backend.present.discard(1)
    rig.run(1)
    assert rig.states()["right"] == "error"
    assert rig.backend.handles[1].stopped
    obs = rig.pub.last("tof.obstacles")
    assert next(s for s in obs["sectors"] if s["sensor"] == 1)["valid"] is False
    assert next(s for s in obs["sectors"] if s["sensor"] == 0)["valid"] is True
    assert rig.pub.last("tof.service")["state"] == "degraded"
    frames_after = len(rig.pub.topic("tof.frame"))
    rig.run(30)
    assert rig.states()["right"] == "missing" and rig.states()["front"] == "ok"
    assert len(rig.pub.topic("tof.frame")) > frames_after + 100  # the others never stopped


def test_an_error_sensor_that_answers_again_is_reinitialised():
    rig = Rig()
    rig.run(2)
    rig.backend.handles[3].broken = SensorError("boom")
    rig.run(1)
    assert rig.states()["left"] == "error"
    rig.run(31)
    assert rig.states()["left"] == "ok" and rig.backend.opens.count(3) == 2


def test_an_unexpected_exception_costs_one_sensor_not_the_service(caplog):
    rig = Rig()
    rig.run(2)
    rig.backend.handles[0].broken = RuntimeError("driver surprise")
    rig.run(1)
    assert rig.states()["front"] == "error" and rig.states()["right"] == "ok"
    assert "unexpected error" in caplog.text


def test_a_silent_sensor_goes_stale_then_recovers():
    rig = Rig()
    rig.run(2)
    rig.backend.handles[2].silent = True
    rig.run(0.4)
    assert rig.states()["rear"] == "ok"  # 3 periods = 0.2 s, but not less than 0.5 s
    rig.run(0.5)
    assert rig.states()["rear"] == "stale"
    assert rig.service.overall()[0] == "degraded"
    sector = next(s for s in rig.pub.last("tof.obstacles")["sectors"] if s["sensor"] == 2)
    assert sector["valid"] is False and sector["min_m"] is None
    rig.backend.handles[2].silent = False
    rig.run(0.5)
    assert rig.states()["rear"] == "ok"


def test_a_sensor_that_stays_silent_is_failed_and_released():
    rig = Rig()
    rig.run(2)
    rig.backend.handles[2].silent = True
    rig.run(7)
    assert rig.states()["rear"] == "error" and rig.backend.handles[2].stopped


# ---------------------------------------------------------------------------------------------- obstacles


def test_invalid_zones_are_ignored_in_the_sectors():
    rig = Rig()
    rig.run(2)
    rig.backend.handles[0].status = 13  # suspect target
    rig.run(0.5)
    front = next(s for s in rig.pub.last("tof.obstacles")["sectors"] if s["sensor"] == 0)
    assert front["valid"] is False and front["min_m"] is None
    rig.backend.handles[0].status = 6  # valid, lower confidence
    rig.run(0.5)
    assert next(s for s in rig.pub.last("tof.obstacles")["sectors"] if s["sensor"] == 0)["valid"] is True


def test_a_far_wall_outside_the_height_band_does_not_count():
    sensors = cfg_dict()["sensors"]
    sensors[0]["pos_m"] = [0, 0, 2.0]  # a sensor 2 m above the reference point sees the wall at +2 m height
    rig = Rig(make_config(sensors=sensors))
    rig.run(1)
    assert next(s for s in rig.pub.last("tof.obstacles")["sectors"] if s["sensor"] == 0)["valid"] is False


def test_up_and_down_distances_come_from_the_vertical_sensors():
    sensors = cfg_dict()["sensors"]
    sensors[5]["enabled"] = True
    rig = Rig(make_config(sensors=sensors))
    rig.run(1)
    rig.backend.handles[4].distance_mm = 800
    rig.backend.handles[5].distance_mm = 1500
    rig.run(1)
    obs = rig.pub.last("tof.obstacles")
    assert obs["up_min_m"] == pytest.approx(0.83, abs=0.02) and obs["down_min_m"] == pytest.approx(1.53, abs=0.02)
    assert len(obs["sectors"]) == 4


def test_vertical_values_are_null_when_the_vertical_sensor_is_not_ok():
    rig = Rig(present=(0, 1, 2, 3))
    rig.run(2)
    assert rig.pub.last("tof.obstacles")["up_min_m"] is None


# ---------------------------------------------------------------------------------------------- bad config and no bus


def test_a_bad_config_gives_state_error_and_reads_no_sensor():
    rig = Rig(config=None, problems=["sensors[0] (front): res: must be 4 or 8, got 5"])
    rig.run(3)
    state = rig.pub.last("tof.service")
    assert state["state"] == "error" and "res: must be 4 or 8" in state["detail"]
    assert rig.backend.probes == [] and rig.backend.bus_open_calls == 0
    assert rig.pub.topic("tof.frame") == [] and rig.pub.topic("tof.obstacles") == []
    assert rig.pub.last("tof.health")["sensors"] == []


def test_no_i2c_bus_is_state_error_and_it_is_retried():
    rig = Rig()
    rig.backend.bus_error = OSError(2, "No such file or directory")
    rig.run(3)
    state = rig.pub.last("tof.service")
    assert state["state"] == "error" and "no I2C bus" in state["detail"]
    assert rig.backend.probes == [] and rig.backend.bus_open_calls == 1
    rig.backend.bus_error = None
    rig.run(32)
    assert rig.pub.last("tof.service")["state"] == "ok" and rig.states()["front"] == "ok"


def test_no_sensor_enabled_is_ok():
    sensors = cfg_dict()["sensors"]
    for s in sensors:
        s["enabled"] = False
    rig = Rig(make_config(sensors=sensors))
    rig.run(2)
    state = rig.pub.last("tof.service")
    assert state["state"] == "ok" and state["detail"] == "no sensors enabled"
    assert rig.pub.last("tof.obstacles")["sectors"] == []


def test_shutdown_stops_the_sensors_and_switches_the_mux_off():
    rig = Rig()
    rig.run(2)
    rig.service.shutdown()
    assert all(h.stopped for h in rig.backend.handles.values())
    assert rig.backend.muxed_off and rig.backend.bus_closed


def test_service_payload_follows_contract_7(rig):
    rig.run(2)
    payload = rig.pub.last("tof.service")
    assert set(payload) == {"v", "ts_ms", "state", "detail", "uptime_s", "seq"}
    seqs = [p["seq"] for p in rig.pub.topic("tof.service")]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)


# ---------------------------------------------------------------------------------------------- real bus: command channel


@pytest.fixture()
def run_dir(monkeypatch):
    """A short run dir: ipc socket paths are limited to about 107 characters, pytest's tmp_path can be longer."""
    path = Path(tempfile.mkdtemp(prefix="tof"))
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(path))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def test_ping_answers_in_the_error_state_and_snapshot_has_no_frames(run_dir):
    clock = time.monotonic
    pub = bus.Publisher("tof")
    server = bus.CommandServer("tof", {}, service="tof", version="t", snapshot=pub.snapshot)
    backend = FakeBackend(clock)
    service = svc.TofService(make_config(), None, backend, pub, server, clock=clock)
    import threading

    stop = threading.Event()
    thread = threading.Thread(target=service.run, args=(stop,), daemon=True)
    thread.start()
    try:
        with bus.CommandClient("tof", "pytest", timeout_s=2) as client:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "tof.service" not in client.call("snapshot")["topics"]:
                time.sleep(0.05)
            assert "uptime_s" in client.call("ping")
            time.sleep(0.5)
            topics = client.call("snapshot")["topics"]
    finally:
        stop.set()
        thread.join(5)
        server.close()
        pub.close()
    assert "tof.frame" not in topics
    assert {"tof.obstacles", "tof.health", "tof.service"} <= set(topics)


def run_main(tmp_path, run_dir, config_text, seconds=2.0):
    """Start `python -m swarm.tof` with a config file; return (service payload, a ping result, process return code)."""
    path = tmp_path / "tof.yaml"
    path.write_text(config_text)
    env = dict(os.environ, SWARM_RUN_DIR=str(run_dir), PYTHONPATH=str(APP), TOF_CONFIG=str(path))
    proc = subprocess.Popen([sys.executable, "-m", "swarm.tof"], env=env, cwd=APP, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sub = None
    try:
        sub = bus.Subscriber("tof", ["tof.service"])
        payload = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and payload is None:
            msg = sub.recv(500)
            if msg is not None:
                payload = msg[1]
        with bus.CommandClient("tof", "pytest", timeout_s=2) as client:
            ping = client.call("ping")
        time.sleep(seconds / 4)
        alive_after = proc.poll() is None
    finally:
        if sub is not None:
            sub.close()
        proc.terminate()
        try:
            out = proc.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
            out = proc.communicate()[0]
    return payload, ping, alive_after, proc.returncode, out


def test_python_m_swarm_tof_with_a_bad_config_does_not_crash(tmp_path, run_dir):
    bad = cfg_dict()
    bad["sensors"][0]["res"] = 5
    bad["sensors"][1]["yaw"] = 1  # a typo
    payload, ping, alive, code, out = run_main(tmp_path, run_dir, yaml.safe_dump(bad))
    assert alive, out
    assert payload["state"] == "error" and "res: must be 4 or 8" in payload["detail"]
    assert "uptime_s" in ping
    assert code == 0, out  # SIGTERM = a clean stop
    assert out.count("reading no sensors") == 1  # logged once, not on every loop


def test_python_m_swarm_tof_with_a_missing_config_file_is_state_error(tmp_path, run_dir):
    env = dict(os.environ, SWARM_RUN_DIR=str(run_dir), PYTHONPATH=str(APP), TOF_CONFIG=str(tmp_path / "absent.yaml"))
    proc = subprocess.Popen([sys.executable, "-m", "swarm.tof"], env=env, cwd=APP, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        with bus.Subscriber("tof", ["tof.service"]) as sub:
            msg = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and msg is None:
                msg = sub.recv(500)
        assert msg is not None and msg[1]["state"] == "error" and "does not exist" in msg[1]["detail"]
    finally:
        proc.terminate()
        proc.communicate(timeout=10)


def test_python_m_swarm_tof_without_an_i2c_bus_is_state_error(tmp_path, run_dir):
    good = cfg_dict(i2c_bus=250)  # no such bus on any machine
    payload, ping, alive, code, out = run_main(tmp_path, run_dir, yaml.safe_dump(good))
    assert alive, out
    assert payload["state"] == "error" and "no I2C bus" in payload["detail"]
    assert code == 0, out


def test_commands_are_served_between_sensor_reads_not_only_at_the_end_of_the_loop():
    """A pass over 5 sensors takes 100-290 ms of bus time; a command must not wait for all of it (contract §6: 200 ms)."""
    rig = Rig()
    rig.run(3)  # everything is up and ranging
    events = []
    for handle in rig.backend.handles.values():
        original = handle.poll

        def slow_poll(original=original, handle=handle):
            result = original()
            if result is not None:
                events.append("read")
                rig.clock.advance(0.06)  # the I2C transfer of one frame
            return result

        handle.poll = slow_poll
    rig.server.polls.clear()
    real_poll = rig.server.poll

    def spy(wait_ms=0):
        events.append("serve")
        return real_poll(wait_ms)

    rig.server.poll = spy
    rig.run(1)
    reads = [i for i, e in enumerate(events) if e == "read"]
    assert len(reads) >= 5
    for first, second in zip(reads, reads[1:]):
        assert "serve" in events[first:second], events[first : second + 1]
