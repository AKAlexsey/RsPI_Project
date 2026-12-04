"""swarm.bus: ZeroMQ PUB/SUB over ipc:// in a temporary run directory."""

import time

import pytest

from swarm import bus


@pytest.fixture(autouse=True)
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path))
    return tmp_path


def test_endpoint_uses_run_dir(run_dir):
    assert bus.endpoint("tof") == f"ipc://{run_dir}/tof.sock"


def test_endpoint_default(monkeypatch):
    monkeypatch.delenv(bus.RUN_DIR_ENV)
    assert bus.endpoint("comm") == "ipc:///run/swarm/comm.sock"


@pytest.mark.parametrize("name", ["", "a/b", ".hidden", "../x"])
def test_endpoint_rejects_bad_names(name):
    with pytest.raises(ValueError):
        bus.endpoint(name)


def test_encode_decode_roundtrip():
    frames = bus.encode("tof.frame", {"channel": 0, "min_mm": 412, "ok": True, "text": "mm²"})
    assert frames[0] == b"tof.frame"
    assert bus.decode(frames) == ("tof.frame", {"channel": 0, "min_mm": 412, "ok": True, "text": "mm²"})


def test_decode_rejects_wrong_frame_count():
    with pytest.raises(ValueError):
        bus.decode([b"topic"])


def publish_until_received(pub, sub, topic, payload, attempts=50):
    """PUB/SUB drops messages sent before the subscription is established: retry until one arrives."""
    for _ in range(attempts):
        pub.publish(topic, payload)
        msg = sub.recv(timeout_ms=100)
        if msg is not None:
            return msg
    return None


def test_publish_subscribe_roundtrip():
    with bus.Publisher("tof") as pub, bus.Subscriber("tof") as sub:
        msg = publish_until_received(pub, sub, "tof.frame", {"channel": 3, "distances": [100, 200]})
    assert msg == ("tof.frame", {"channel": 3, "distances": [100, 200]})


def test_subscriber_topic_prefix_filter():
    with bus.Publisher("comm") as pub, bus.Subscriber("comm", topics=["comm.rx"]) as sub:
        assert publish_until_received(pub, sub, "comm.rx.msg", {"n": 1}) == ("comm.rx.msg", {"n": 1})
        for _ in range(5):
            pub.publish("comm.tx.msg", {"n": 2})  # filtered out
        assert sub.recv(timeout_ms=200) is None


def test_recv_times_out_without_publisher():
    with bus.Subscriber("nobody") as sub:
        start = time.monotonic()
        assert sub.recv(timeout_ms=100) is None
        assert time.monotonic() - start < 2


def test_two_subscribers_both_receive():
    with bus.Publisher("fc") as pub, bus.Subscriber("fc") as a, bus.Subscriber("fc") as b:
        got_a = publish_until_received(pub, a, "fc.state", {"armed": False})
        got_b = publish_until_received(pub, b, "fc.state", {"armed": False})
    assert got_a == got_b == ("fc.state", {"armed": False})


def test_publisher_rebinds_after_stale_socket_file(run_dir):
    with bus.Publisher("logic"):
        pass
    with bus.Publisher("logic"):  # the .sock file is left behind by the first one; the second must still bind
        pass


def test_publisher_fails_clearly_without_run_dir(monkeypatch, tmp_path):
    import zmq

    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path / "missing"))
    with pytest.raises(zmq.ZMQError):
        bus.Publisher("x")


def test_cmd_endpoint_uses_run_dir_and_validates(run_dir):
    assert bus.cmd_endpoint("tof") == f"ipc://{run_dir}/tof.cmd.sock"
    for bad in ["", "a/b", ".hidden", "../x"]:
        with pytest.raises(ValueError):
            bus.cmd_endpoint(bad)


def test_now_ms_is_monotonic_milliseconds():
    a = bus.now_ms()
    time.sleep(0.01)
    b = bus.now_ms()
    assert isinstance(a, int) and b > a
    assert abs(a - time.monotonic() * 1000) < 1000  # CLOCK_MONOTONIC, not wall time


def test_publisher_snapshot_keeps_latest_payload_per_topic_and_skips_frames():
    with bus.Publisher("tof") as pub:
        assert pub.snapshot() == {}
        pub.publish("tof.health", {"n": 1})
        pub.publish("tof.health", {"n": 2})
        pub.publish("tof.obstacles", {"sectors": []})
        pub.publish("tof.frame", {"distance_mm": [1] * 16})
        snap = pub.snapshot()
        assert snap == {"tof.health": {"n": 2}, "tof.obstacles": {"sectors": []}}
        snap["tof.health"]["n"] = 99  # a copy: callers can't change what the next snapshot returns
        assert pub.snapshot()["tof.health"] == {"n": 2}
