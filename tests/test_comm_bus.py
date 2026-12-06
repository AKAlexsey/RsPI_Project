"""`python -m swarm.comm` as a process: the real ZeroMQ bus, the simulated ESP32 on a pty, swarm.api's `drone.esp32` on top.

The service runs with its default timings (1 s peers, 5 s link). N8b's `drone.esp32` is checked against the real service code
here; the fake bus services of the API tests stay as they are.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fake_esp32 import FakeEsp32, Mode, fake_device  # noqa: F401
from fake_services import FakeFc, fc_payloads, run_dir  # noqa: F401

from swarm import bus
from swarm.api import Drone

APP = Path(__file__).resolve().parent.parent / "app"


def wait_for(condition, timeout_s=10.0, what="the condition", poll=None, diagnose=None):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if poll is not None:
            poll()
        value = condition()
        if value:
            return value
        time.sleep(0.05)
    extra = f"\n{diagnose()}" if diagnose is not None else ""
    raise AssertionError(f"timed out after {timeout_s} s waiting for {what}{extra}")


def service_answers(name="esp32"):
    try:
        with bus.CommandClient(name, "probe", timeout_s=0.3) as client:
            client.call("ping")
        return True
    except bus.CommandError:
        return False


class Process:
    def __init__(self, fake, run_dir, tmp_path, drone_id="DRONE_1", env=None):
        self.log_path = tmp_path / "comm.log"
        self.env = {
            **os.environ, "PYTHONPATH": str(APP), "PYTHONDONTWRITEBYTECODE": "1", "SWARM_RUN_DIR": str(run_dir), "ESP32_PORT": fake.port,
            "DRONE_ID": drone_id, "SWARM_ENV_FILE": "/nonexistent", "ESP32_ENV_FILE": "/nonexistent", "ESP32_MESH_STATE_HZ": "10", **(env or {}),
        }  # fmt: skip
        self.proc = None

    def start(self):
        log = open(self.log_path, "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "swarm.comm"], env=self.env, stdout=log, stderr=log)
        log.close()
        return self

    def stop(self, sig=signal.SIGTERM):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(sig)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        return self.proc.returncode if self.proc is not None else None

    def log(self):
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""


@pytest.fixture
def comm(run_dir, tmp_path):
    started = []

    def make(fake, **kwargs):
        proc = Process(fake, run_dir, tmp_path, **kwargs).start()
        started.append(proc)
        return proc

    yield make
    for proc in started:
        proc.stop(signal.SIGKILL)


@pytest.fixture
def make_drone():
    drones = []

    def make(**kwargs):
        kwargs.setdefault("snapshot_timeout_s", 0.1)
        kwargs.setdefault("command_timeout_s", 3.0)  # a loaded CI machine: the service answers within 200 ms when idle
        drone = Drone(client="pytest", **kwargs)
        drones.append(drone)
        return drone

    yield make
    for drone in drones:
        drone.close()


def test_the_service_binds_the_esp32_namespace_and_answers_the_common_commands(fake_device, comm, run_dir, make_drone):
    fake = fake_device(Mode(), mesh=True, drone_id="DRONE_1", peers=("DRONE_2",))
    process = comm(fake)
    drone = make_drone()
    wait_for(lambda: drone.service("esp32") is not None and drone.service("esp32").state == "ok", 30, "esp32.service ok")
    names = sorted(p.name for p in Path(run_dir).iterdir())
    assert "esp32.sock" in names and "esp32.cmd.sock" in names and "comm.sock" not in names and "comm.cmd.sock" not in names
    with bus.CommandClient("esp32", "pytest") as client:
        assert client.call("ping")["uptime_s"] >= 0
        assert client.call("version") == {"contract": 1, "service": "esp32", "version": "1.0.0"}
        topics = client.call("snapshot")["topics"]
    assert {"esp32.link", "esp32.service", "esp32.peers"} <= set(topics)
    assert process.stop() == 0, process.log()  # SIGTERM is a clean stop


def test_drone_esp32_against_the_real_service(fake_device, comm, make_drone):
    fake = fake_device(Mode(status_every_s=0.3), mesh=True, drone_id="DRONE_1", peers=("DRONE_2", "DRONE_3"))
    process = comm(fake)
    fc = FakeFc(mode="STABILIZE", armed=False).start()
    try:
        # Programs start after the services. (A Drone created before swarm-comm binds its sockets can miss a one-shot message that
        # comes right after the start: seen as a lost peer_state in about 1 of 4 runs of the full suite.)
        wait_for(service_answers, 30, "swarm-comm to answer on its command socket")
        drone = make_drone()
        received, states = [], []
        drone.esp32.on_message(received.append)
        drone.esp32.on_peer_state(states.append)

        def feed_fc():  # swarm-fc's topics, with the status of a disarmed STABILIZE drone (publish_all would add a second, GUIDED one)
            for topic, payload in fc_payloads().items():
                if topic != "fc.status":
                    fc.publish(topic, payload)
            fc.publish_status()

        wait_for(lambda: drone.esp32.link and drone.esp32.link.connected, 30, "esp32.link", feed_fc)
        link = drone.esp32.link
        assert (link.proto, link.id, link.mac, link.caps) == (2, "DRONE_1", fake.mac, ("ota", "mesh"))

        wait_for(lambda: len(drone.esp32.peers) == 2, 20, "the peer table", feed_fc)
        assert {p.id for p in drone.esp32.peers} == {"DRONE_2", "DRONE_3"} and all(p.state == "active" for p in drone.esp32.peers)

        fake.emit_peer_state("DRONE_2", {"sv": 1, "id": "DRONE_2", "fc": True, "armed": False, "mode": "GUIDED", "guided": True, "alt_m": 0.4, "bat_pct": 90})

        def diagnose():
            return f"drone states: {drone._peer_states_snapshot()}\nservice log:\n{process.log()}"

        wait_for(lambda: drone.esp32.peer("DRONE_2") and drone.esp32.peer("DRONE_2").state_v1, 15, "the peer's state v1", feed_fc, diagnose)
        peer = drone.esp32.peer("DRONE_2")
        assert (peer.state_v1.guided, peer.state_v1.mode, peer.state_v1.alt_m) == (True, "GUIDED", 0.4) and states[-1].from_id == "DRONE_2"

        fake.emit_rx("DRONE_2", {"hello": "you"}, to="DRONE_1")
        fake.emit_rx("DRONE_3", {"hello": "all"}, to="*")
        wait_for(lambda: len(received) == 2, 15, "the two messages", feed_fc)
        assert [(m.from_id, m.to, m.data) for m in received] == [("DRONE_2", "DRONE_1", {"hello": "you"}), ("DRONE_3", "*", {"hello": "all"})]

        seq = drone.esp32.send("DRONE_2", {"hello": "from drone1"})
        result = drone.esp32.wait_tx(seq, 5.0)
        assert result.ok and result.reason is None and result.to == "DRONE_2"
        assert fake.sends[-1] == {"seq": seq, "to": "DRONE_2", "data": {"hello": "from drone1"}}
        failed = drone.esp32.wait_tx(drone.esp32.send("DRONE_9", {"a": 1}), 5.0)
        assert (failed.ok, failed.reason) == (False, "no_peer")

        wait_for(lambda: drone.esp32.status is not None, 15, "esp32.status", feed_fc)
        assert drone.esp32.status.channel == 1 and drone.esp32.status.tx_power_dbm == 7  # as received: 8 asked, 7 applied

        # swarm-fc's data is in the state the firmware was told to broadcast
        wait_for(lambda: fake.last_state() and fake.last_state()["fc"] is True, 15, "an fc-backed state", feed_fc)
        assert fake.last_state() == {"sv": 1, "id": "DRONE_1", "fc": True, "armed": False, "mode": "STABILIZE", "guided": False, "alt_m": 0.52, "bat_pct": 77}
        wait_for(lambda: drone.service("esp32").state == "ok", 15, "esp32.service ok (1 Hz, the cached one may predate the link)", feed_fc)
    finally:
        fc.stop()


def test_a_kill_9_restart_serves_again_and_the_state_stops_meanwhile(fake_device, comm, make_drone):
    fake = fake_device(Mode(), mesh=True, drone_id="DRONE_1")
    process = comm(fake)
    drone = make_drone()
    wait_for(lambda: len(fake.states) > 3, 30, "the state broadcast")
    assert process.stop(signal.SIGKILL) == -signal.SIGKILL
    time.sleep(0.4)  # whatever was in flight lands
    count = len(fake.states)
    time.sleep(0.8)
    assert len(fake.states) == count, "no set_state while swarm-comm is down: the firmware's state_max_age_ms stops the broadcast"
    restarted = comm(fake)
    wait_for(lambda: len(fake.states) > count + 3, 30, "the broadcast after the restart")
    wait_for(lambda: drone.service("esp32") is not None and drone.service("esp32").state == "ok", 30, "esp32.service ok after the restart")
    assert [c["cmd"] for c in fake.commands].count("mesh_config") == 2  # reconfigured after the restart
    assert restarted.stop() == 0


def test_bad_settings_keep_the_service_up_in_error_state(fake_device, comm, make_drone):
    fake = fake_device(Mode(), mesh=True, drone_id="DRONE_1")
    process = comm(fake, env={"ESP32_BAUD": "fast"})
    drone = make_drone()
    wait_for(lambda: drone.service("esp32") is not None and drone.service("esp32").state == "error", 30, "an error state")
    assert "ESP32_BAUD" in drone.service("esp32").detail and fake.commands == []
    with bus.CommandClient("esp32", "pytest") as client, pytest.raises(bus.DeviceUnavailable):
        client.call("peers")
    assert process.stop() == 0


def test_a_missing_port_is_an_error_state_and_the_process_lives(comm, run_dir, tmp_path, make_drone):
    fake = type("NoPort", (), {"port": str(tmp_path / "no-such-tty")})()
    process = comm(fake)
    drone = make_drone()
    wait_for(lambda: drone.service("esp32") is not None and drone.service("esp32").state == "error", 30, "an error state")
    assert "cannot open" in drone.service("esp32").detail and process.proc.poll() is None
    assert process.stop() == 0


def test_send_over_the_real_command_socket_is_deferred_and_never_blocks_other_commands(fake_device, comm):
    fake = fake_device(Mode(sent_delay_s=0.5), mesh=True, drone_id="DRONE_1", peers=("DRONE_2",))
    comm(fake)
    wait_for(lambda: len(fake.states) > 1, 30, "the service")
    results = {}

    def slow_send():
        with bus.CommandClient("esp32", "sender", timeout_s=3.0) as client:
            started = time.monotonic()
            results["send"] = (client.call("send", {"to": "DRONE_2", "data": {"a": 1}}), time.monotonic() - started)

    thread = threading.Thread(target=slow_send)
    thread.start()
    time.sleep(0.15)
    with bus.CommandClient("esp32", "pinger", timeout_s=1.0) as client:
        started = time.monotonic()
        client.call("ping")
        assert time.monotonic() - started < 0.3, "ping must be answered while the send waits for the firmware's `sent`"
    thread.join(5)
    reply, took = results["send"]
    assert reply == {"seq": 1} and 0.4 <= took < 1.2
