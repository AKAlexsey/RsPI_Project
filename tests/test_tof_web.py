"""tof_web: arguments, snapshots, polling and the HTTP/SSE server (no real I2C: fake bus and sensors)."""

import http.client
import importlib.util
import json
import pathlib
import sys
import threading
import types

import numpy as np
import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts"


def load(name: str):
    key = f"script_{name}"  # dataclasses look their module up in sys.modules
    spec = importlib.util.spec_from_file_location(key, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def web():
    return load("tof_web")


# ---------------------------------------------------------------------------------------------- arguments


def test_defaults(web):
    args = web.parse_args([])
    assert args.channel_list == [0, 1, 2, 3, 4, 5]
    assert (args.resolution, args.freq, args.port, args.bind, args.mux) == (4, 15, 8080, "0.0.0.0", 0x70)
    assert (args.init_timeout, args.max_i2c_errors, args.raw) == (30.0, 5, False)


def test_channels_list_and_ranges_are_deduplicated(web):
    assert web.parse_args(["--channels", "0-2"]).channel_list == [0, 1, 2]
    assert web.parse_args(["--channels", "2,0,2"]).channel_list == [2, 0]


@pytest.mark.parametrize("bad", ["8", "-1", "x", "5-2", ""])
def test_bad_channels_are_rejected(web, bad, capsys):
    with pytest.raises(SystemExit) as exc:
        web.parse_args(["--channels", bad])
    assert exc.value.code == 2
    assert "--channels" in capsys.readouterr().err


@pytest.mark.parametrize(
    "res,freq,ok",
    [(4, 1, True), (4, 60, True), (4, 0, False), (4, 61, False), (8, 1, True), (8, 15, True), (8, 16, False), (8, 60, False)],
)
def test_freq_limits_depend_on_resolution(web, res, freq, ok, capsys):
    argv = ["--res", str(res), "--freq", str(freq)]
    if ok:
        assert web.parse_args(argv).freq == freq
    else:
        with pytest.raises(SystemExit) as exc:
            web.parse_args(argv)
        assert exc.value.code == 2 and "--freq" in capsys.readouterr().err


def test_default_freq_is_15_for_both_resolutions(web):
    assert web.parse_args(["--res", "8"]).freq == 15 and web.parse_args(["--res", "4"]).freq == 15


@pytest.mark.parametrize("argv", [["--res", "5"], ["--port", "70000"], ["--init-timeout", "0"], ["--max-i2c-errors", "0"]])
def test_other_invalid_values(web, argv):
    with pytest.raises(SystemExit):
        web.parse_args(argv)


# ---------------------------------------------------------------------------------------------- frames and snapshots


def fake_data(res=4, base=100, status=5, temp=31):
    n = res * res
    return types.SimpleNamespace(
        distance_mm=np.arange(base, base + n).reshape(1, n),  # the driver hands over a padded/flat buffer
        target_status=np.full((1, n), status),
        silicon_temp_degc=temp,
    )


def test_frame_arrays_orientation_and_flatten():
    tof = load("tof_read")
    dist, status = tof.frame_arrays(np, fake_data(), 4, raw=True)
    assert dist.shape == (4, 4) and dist[0].tolist() == [100, 101, 102, 103]
    dist, _ = tof.frame_arrays(np, fake_data(), 4, raw=False)
    assert dist[0].tolist() == [103, 102, 101, 100] and dist[3].tolist() == [115, 114, 113, 112]


def test_frame_arrays_truncates_padded_buffers():
    tof = load("tof_read")
    data = types.SimpleNamespace(distance_mm=list(range(64)), target_status=[5] * 64)
    dist, status = tof.frame_arrays(np, data, 4, raw=True)
    assert dist.shape == status.shape == (4, 4) and dist[3, 3] == 15


def test_print_frame_still_prints_the_mirrored_grid(capsys):
    tof = load("tof_read")
    counts = tof.print_frame(np, fake_data(status=255), 4, False, 1, 1)
    out = capsys.readouterr().out
    assert counts == {255: 16} and "----/255" in out and "die temp 31 C" in out


def store_with(web, channels=(0, 1, 2), res=4, freq=15):
    return web.FrameStore(list(channels), res, freq)


def test_snapshot_fields_and_states(web):
    store = store_with(web)
    store.set_state(0, "ok", now=100.0)
    store.set_state(1, "absent", "no device answers at 0x29")
    store.set_state(2, "init_failed", "sensor init failed after 3 attempts: boom")
    dist, status = [[1] * 4] * 4, [[5] * 4] * 4
    store.publish_frame(0, dist, status, 31, 2, now=100.2)
    _, snap = store.snapshot(now=100.3)
    by = {s["channel"]: s for s in snap}
    assert by[0] == {
        "channel": 0, "state": "ok", "res": 4, "distance_mm": dist, "status": status, "fps": 2.0, "frame_count": 1,
        "die_temp_c": 31, "i2c_errors": 2, "last_frame_age_ms": 100, "error": None,
    }
    assert by[1]["state"] == "absent" and by[1]["distance_mm"] is None and by[1]["error"].startswith("no device")
    assert by[2]["state"] == "init_failed" and "boom" in by[2]["error"] and by[2]["last_frame_age_ms"] is None
    json.dumps(snap)  # plain Python types only


def test_stale_when_no_frame_for_more_than_a_second(web):
    store = store_with(web, [0])
    store.set_state(0, "ok", now=10.0)
    store.publish_frame(0, [[1]], [[5]], 30, 0, now=10.0)
    assert store.snapshot(now=10.9)[1][0]["state"] == "ok"
    stale = store.snapshot(now=11.5)[1][0]
    assert stale["state"] == "stale" and stale["last_frame_age_ms"] == 1500 and "no frame" in stale["error"]
    assert stale["fps"] == 0.0 or stale["fps"] < 1
    assert stale["distance_mm"] == [[1]]  # the last frame stays visible
    store.publish_frame(0, [[2]], [[5]], 30, 0, now=11.6)
    assert store.snapshot(now=11.7)[1][0]["state"] == "ok"


def test_channel_without_any_frame_becomes_stale(web):
    store = store_with(web, [0])
    store.set_state(0, "ok", now=10.0)
    assert store.snapshot(now=10.5)[1][0]["state"] == "ok"
    assert store.snapshot(now=12.0)[1][0]["state"] == "stale"


def test_slow_ranging_frequency_raises_the_stale_threshold(web):
    store = store_with(web, [0], freq=1)
    store.set_state(0, "ok", now=10.0)
    store.publish_frame(0, [[1]], [[5]], 30, 0, now=10.0)
    assert store.snapshot(now=12.0)[1][0]["state"] == "ok"
    assert store.snapshot(now=13.5)[1][0]["state"] == "stale"


def test_fps_is_a_rolling_window(web):
    store = store_with(web, [0])
    store.set_state(0, "ok", now=0.0)
    for i in range(61):  # 15 Hz for 4 s
        store.publish_frame(0, [[1]], [[5]], 30, 0, now=i / 15)
    assert store.snapshot(now=4.0)[1][0]["fps"] == pytest.approx(15.0, abs=0.6)


def test_dead_channel_is_reported_stale_with_the_reason(web):
    store = store_with(web, [0])
    store.set_state(0, "ok", now=0.0)
    store.publish_frame(0, [[1]], [[5]], 30, 0, now=0.0)
    store.set_state(0, "dead", "I2C guard tripped", errors=7)
    snap = store.snapshot(now=0.1)[1][0]
    assert (snap["state"], snap["error"], snap["i2c_errors"]) == ("stale", "I2C guard tripped", 7)


def test_every_change_bumps_the_version_and_wakes_waiters(web):
    store = store_with(web, [0])
    v0 = store.version
    stop = threading.Event()
    woke = []
    t = threading.Thread(target=lambda: (store.wait_for_change(v0, 5, stop), woke.append(store.version)))
    t.start()
    store.publish_frame(0, [[1]], [[5]], 30, 0)
    t.join(2)
    assert woke and woke[0] > v0
    store.set_errors(0, 0)  # unchanged value: no new version
    assert store.version == woke[0]


# ---------------------------------------------------------------------------------------------- polling


class FakeMux:
    def __init__(self):
        self.selected = []
        self.fail = False

    def write_byte(self, addr, value):
        if self.fail:
            raise OSError(121, "Remote I/O error")
        self.selected.append(value)

    def i2c_rdwr(self, *msgs):
        pass


class FakeSensor:
    def __init__(self, guard, frames, errors_on_get=0):
        self.guard, self.frames, self.errors_on_get = guard, list(frames), errors_on_get
        self.stopped = False

    def data_ready(self):
        return bool(self.frames)

    def get_data(self):
        for _ in range(self.errors_on_get):
            self.guard.total_errors += 1  # what CountingBus does when a transfer fails
        return self.frames.pop(0)

    def stop_ranging(self):
        self.stopped = True


def runtime(web, ch, frames, errors_on_get=0, max_errors=5):
    guard = web.tof_read.CountingBus(FakeMux(), max_errors)
    return web.ChannelRuntime(ch, FakeSensor(guard, frames, errors_on_get), guard)


def test_poll_round_publishes_oriented_frames_per_channel(web):
    args = web.parse_args(["--channels", "0-1"])
    store = store_with(web, [0, 1])
    store.set_state(0, "ok")
    store.set_state(1, "ok")
    mux = FakeMux()
    rts = [runtime(web, 0, [fake_data(base=100)]), runtime(web, 1, [fake_data(base=200)])]
    assert web.poll_round(mux, args, rts, store, np) == 2
    assert mux.selected == [0b01, 0b10]
    snap = {s["channel"]: s for s in store.snapshot()[1]}
    assert snap[0]["distance_mm"][0] == [103, 102, 101, 100] and snap[1]["distance_mm"][0] == [203, 202, 201, 200]
    assert snap[0]["die_temp_c"] == 31 and snap[0]["frame_count"] == 1
    raw = web.parse_args(["--raw"])
    store2 = store_with(web, [0])
    web.poll_round(FakeMux(), raw, [runtime(web, 0, [fake_data()])], store2, np)
    assert store2.snapshot()[1][0]["distance_mm"][0] == [100, 101, 102, 103]


def test_poll_round_drops_a_frame_when_the_bus_failed_during_the_read(web):
    args = web.parse_args([])
    store = store_with(web, [0])
    store.set_state(0, "ok")
    rt = runtime(web, 0, [fake_data(), fake_data()], errors_on_get=1)
    assert web.poll_round(FakeMux(), args, [rt], store, np) == 0
    snap = store.snapshot()[1][0]
    assert snap["frame_count"] == 0 and snap["i2c_errors"] == 1 and snap["distance_mm"] is None
    rt.sensor.errors_on_get = 0
    assert web.poll_round(FakeMux(), args, [rt], store, np) == 1
    assert store.snapshot()[1][0]["frame_count"] == 1


def test_poll_round_stops_polling_a_channel_whose_guard_tripped(web):
    args = web.parse_args([])
    store = store_with(web, [0])
    store.set_state(0, "ok")
    rt = runtime(web, 0, [fake_data()] * 3)
    rt.guard.last_error = OSError(5, "Input/output error")
    rt.guard.total_errors = 5
    rt.guard.aborted.set()
    assert web.poll_round(FakeMux(), args, [rt], store, np) == 0
    assert rt.dead
    snap = store.snapshot()[1][0]
    assert snap["state"] == "stale" and "guard tripped" in snap["error"] and "Input/output error" in snap["error"]
    assert web.poll_round(FakeMux(), args, [rt], store, np) == 0  # dead channels are skipped
    assert len(rt.sensor.frames) == 2  # only the first poll consumed a frame


def test_poll_round_survives_mux_errors_and_eventually_gives_up(web, monkeypatch):
    monkeypatch.setattr(web.time, "sleep", lambda _s: None)
    args = web.parse_args([])
    store = store_with(web, [0])
    store.set_state(0, "ok")
    mux = FakeMux()
    mux.fail = True
    rt = runtime(web, 0, [fake_data()])
    assert web.poll_round(mux, args, [rt], store, np) == 0 and not rt.dead
    assert store.snapshot()[1][0]["i2c_errors"] == 1
    for _ in range(web.MUX_ERROR_LIMIT):
        web.poll_round(mux, args, [rt], store, np)
    assert rt.dead and "mux channel select failed" in store.snapshot()[1][0]["error"]


def test_driver_exception_does_not_kill_the_loop(web):
    args = web.parse_args([])
    store = store_with(web, [0])
    store.set_state(0, "ok")
    rt = runtime(web, 0, [])
    rt.sensor.data_ready = lambda: (_ for _ in ()).throw(RuntimeError("driver"))
    assert web.poll_round(FakeMux(), args, [rt], store, np) == 0
    assert store.snapshot()[1][0]["i2c_errors"] == 1 and not rt.dead


def test_stop_sensors_selects_each_channel_first(web):
    args = web.parse_args([])
    mux = FakeMux()
    rts = [runtime(web, 2, []), runtime(web, 0, [])]
    web.stop_sensors(mux, args, rts)
    assert mux.selected == [0b100, 0b001] and all(rt.sensor.stopped for rt in rts)


# ---------------------------------------------------------------------------------------------- init


class ProbeBus(FakeMux):
    def __init__(self, present=True, fail_transfers=False):
        super().__init__()
        self.present, self.fail_transfers = present, fail_transfers

    def write_quick(self, addr):
        if not self.present:
            raise OSError(121, "Remote I/O error")

    def i2c_rdwr(self, *msgs):
        if self.fail_transfers:
            raise OSError(5, "Input/output error")


def test_init_channel_absent_when_nothing_answers(web, monkeypatch):
    args = web.parse_args([])
    monkeypatch.setattr(web.tof_read, "init_sensor", lambda *a: pytest.fail("must not init an absent sensor"))
    res = web.init_channel(ProbeBus(present=False), args, 3)
    assert res.state == "absent" and res.runtime is None and "0x29" in res.error


def test_init_channel_ok_keeps_the_guard_for_the_sensor(web, monkeypatch):
    args = web.parse_args([])
    seen = []
    monkeypatch.setattr(web.tof_read, "init_sensor", lambda bus, *a: seen.append(bus) or "sensor")
    bus = ProbeBus()
    res = web.init_channel(bus, args, 1)
    assert res.state == "ok" and res.runtime.sensor == "sensor"
    assert seen == [res.runtime.guard] and res.runtime.guard._bus is bus
    assert bus.selected == [0b10]


def test_init_channel_failure_is_reported_not_raised(web, monkeypatch):
    args = web.parse_args([])

    def boom(*_a):
        raise RuntimeError("sensor init failed after 3 attempts: nope")

    monkeypatch.setattr(web.tof_read, "init_sensor", boom)
    res = web.init_channel(ProbeBus(), args, 0)
    assert res.state == "init_failed" and "nope" in res.error and res.runtime is None


def test_init_channel_watchdog_abort_marks_failure_and_never_hard_aborts(web, monkeypatch):
    args = web.parse_args(["--max-i2c-errors", "3"])
    hard = []
    monkeypatch.setattr(web.tof_read, "hard_abort", lambda *a: hard.append(a))

    def spinning_driver(bus, *_):  # keeps going on a dead bus, then "succeeds" on the no-op transfers
        for _ in range(500):
            bus.i2c_rdwr()
            if bus.aborted.is_set():
                break
            web.time.sleep(0.002)
        return "sensor"

    monkeypatch.setattr(web.tof_read, "init_sensor", spinning_driver)
    res = web.init_channel(ProbeBus(fail_transfers=True), args, 0, grace=5)
    assert res.state == "init_failed" and "consecutive I2C errors" in res.error and res.runtime is None
    web.time.sleep(0.1)
    assert hard == []


def test_init_channel_hard_aborts_when_the_driver_never_returns(web, monkeypatch):
    args = web.parse_args(["--init-timeout", "0.1"])
    hard, release = [], threading.Event()
    monkeypatch.setattr(web.tof_read, "hard_abort", lambda bus, mux, msg: (hard.append(msg), release.set()))
    monkeypatch.setattr(web.tof_read, "init_sensor", lambda *a: release.wait(5) and "late")
    res = web.init_channel(ProbeBus(), args, 2, grace=0.1)
    assert hard and "channel 2" in hard[0] and "did not finish within 0.1 s" in hard[0]
    assert res.state == "init_failed"


def test_init_sensor_stops_retrying_once_the_guard_is_aborted():
    tof = load("tof_read")
    guard = tof.CountingBus(object(), 5)
    guard.abort()
    calls = []

    class Boom:
        def __init__(self, **_kw):
            calls.append(1)
            raise OSError(5, "x")

    sys.modules["vl53l5cx_ctypes"] = types.SimpleNamespace(VL53L5CX=Boom)
    try:
        with pytest.raises(RuntimeError, match="after 1 attempt:"):
            tof.init_sensor(guard, False, 4, 15)
    finally:
        del sys.modules["vl53l5cx_ctypes"]
    assert calls == [1]


# ---------------------------------------------------------------------------------------------- HTTP


@pytest.fixture()
def server(web):
    store = store_with(web, [0, 1])
    store.set_state(0, "ok")
    store.set_state(1, "absent", "no device answers at 0x29")
    store.publish_frame(0, [[np.int64(5).item()] * 4] * 4, [[5] * 4] * 4, 30, 0)
    stop = threading.Event()
    srv = web.make_server("127.0.0.1", 0, store, stop)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield srv, store
    stop.set()
    store.wake()
    srv.shutdown()
    srv.server_close()


def get(srv, path, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=timeout)
    conn.request("GET", path)
    return conn, conn.getresponse()


def test_page_is_self_contained_html(server):
    srv, _ = server
    conn, resp = get(srv, "/")
    body = resp.read().decode()
    conn.close()
    assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/html")
    assert "EventSource" in body and "disconnected" in body.lower() or "Disconnected" in body
    assert "no target detected" in body and "__STATUS_TEXT__" not in body and "__LEGEND__" not in body
    assert "http://" not in body.replace("http://www.w3.org", "") and "https://" not in body  # works offline


def test_api_frames_is_valid_json_for_all_channels(server):
    srv, _ = server
    conn, resp = get(srv, "/api/frames")
    data = json.loads(resp.read())
    conn.close()
    assert resp.status == 200 and resp.getheader("Content-Type") == "application/json"
    assert [d["channel"] for d in data] == [0, 1]
    assert data[0]["state"] == "ok" and data[1]["state"] == "absent"


def test_unknown_path_is_404(server):
    srv, _ = server
    conn, resp = get(srv, "/nope")
    resp.read()
    conn.close()
    assert resp.status == 404


def read_events(srv, count, timeout=5):
    conn, resp = get(srv, "/events", timeout)
    headers = (resp.status, resp.getheader("Content-Type"), resp.getheader("Cache-Control"))
    lines = []
    while len(lines) < count:
        line = resp.readline().decode()
        if line.startswith("data:"):
            lines.append(json.loads(line[5:]))
    conn.close()
    return headers, lines


def test_events_stream_sends_data_lines_with_sse_headers(server):
    srv, store = server
    headers, events = read_events(srv, 1)
    assert headers == (200, "text/event-stream", "no-cache")
    assert events[0][0]["channel"] == 0 and events[0][0]["distance_mm"] is not None


def test_events_follow_updates_and_serve_several_clients(server):
    srv, store = server
    results = []

    def client():
        results.append(read_events(srv, 2)[1])

    threads = [threading.Thread(target=client) for _ in range(3)]
    for t in threads:
        t.start()
    for i in range(3):
        threading.Event().wait(0.1)
        store.publish_frame(0, [[7 + i] * 4] * 4, [[5] * 4] * 4, 30, 0)
    for t in threads:
        t.join(5)
    assert len(results) == 3 and all(len(r) == 2 for r in results)


def test_events_are_rate_limited(server, web):
    srv, store = server
    conn, resp = get(srv, "/events")
    stop = threading.Event()

    def spam():
        while not stop.is_set():
            store.publish_frame(0, [[1] * 4] * 4, [[5] * 4] * 4, 30, 0)

    t = threading.Thread(target=spam)
    t.start()
    received = 0
    deadline = web.time.monotonic() + 1.0
    while web.time.monotonic() < deadline:
        if resp.readline().decode().startswith("data:"):
            received += 1
    stop.set()
    t.join()
    conn.close()
    assert received <= web.SSE_MAX_HZ + 3


def test_client_disconnect_is_silent_and_server_keeps_serving(server, capfd):
    srv, store = server
    conn, resp = get(srv, "/events")
    resp.readline()
    conn.close()
    for i in range(5):
        store.publish_frame(0, [[i] * 4] * 4, [[5] * 4] * 4, 30, 0)
        threading.Event().wait(0.1)
    conn2, resp2 = get(srv, "/api/frames")
    assert resp2.status == 200
    resp2.read()
    conn2.close()
    assert "Traceback" not in capfd.readouterr().err


def test_stop_event_ends_sse_streams(web):
    store = store_with(web, [0])
    stop = threading.Event()
    srv = web.make_server("127.0.0.1", 0, store, stop)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    conn, resp = get(srv, "/events")
    resp.readline()
    stop.set()
    store.wake()
    rest = resp.read()  # returns when the server closes the stream
    conn.close()
    assert isinstance(rest, bytes)
    srv.shutdown()
    srv.server_close()


def test_make_server_fails_fast_on_a_busy_port(web):
    store = store_with(web, [0])
    stop = threading.Event()
    first = web.make_server("127.0.0.1", 0, store, stop)
    try:
        with pytest.raises(OSError):
            web.make_server("127.0.0.1", first.server_address[1], store, stop)
    finally:
        first.server_close()


# ---------------------------------------------------------------------------------------------- misc


def test_summary_line(web):
    store = store_with(web, [0, 1])
    store.set_state(0, "ok", now=0.0)
    store.set_state(1, "absent")
    store.publish_frame(0, [[1]], [[5]], 30, 3, now=0.0)
    line = web.format_summary(store.snapshot(now=0.1)[1])
    assert line.startswith("ch0 ok ") and "err 3" in line and line.endswith("ch1 absent")


def test_main_refuses_when_the_bus_is_owned(web, monkeypatch, capsys):
    from swarm import devices

    owner = devices.Owner(pid=4242, comm="python", unit=None)
    monkeypatch.setattr(devices, "scan_device", lambda dev, proc_root="/proc": devices.Scan(dev, dev, [owner]))
    with pytest.raises(SystemExit) as exc:
        web.main(["--port", "0"])
    assert exc.value.code == devices.EXIT_DEVICE_BUSY
    assert "/dev/i2c-1 is already open by PID 4242" in capsys.readouterr().err


def test_main_exits_2_when_the_port_is_taken(web, monkeypatch, capsys):
    from swarm import devices

    monkeypatch.setattr(devices, "scan_device", lambda dev, proc_root="/proc": devices.Scan(dev, dev, []))
    store = store_with(web, [0])
    taken = web.make_server("127.0.0.1", 0, store, threading.Event())
    try:
        rc = web.main(["--bind", "127.0.0.1", "--port", str(taken.server_address[1])])
    finally:
        taken.server_close()
    assert rc == 2 and "cannot listen" in capsys.readouterr().err
