"""tof_web: arguments, snapshots, polling and the HTTP/SSE server (no real I2C: fake bus and sensors)."""

import http.client
import importlib.util
import json
import os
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


def fake_child(web, monkeypatch, script: str):
    """Make run_init_child start `python -c script` instead of the real init child."""
    monkeypatch.setattr(web, "child_command", lambda args, channel: [sys.executable, "-c", script])


OK_LINE = 'import json; print(json.dumps({"state": "ok", "seconds": 1.0, "error": None}))'


# -- child command line / arguments


def test_child_command_round_trips_through_parse_args(web):
    args = web.parse_args(["--res", "8", "--freq", "10", "--bus", "3", "--mux", "0x71", "--init-timeout", "12",
                           "--max-i2c-errors", "7"])
    cmd = web.child_command(args, 4)
    assert cmd[0] == sys.executable and cmd[1].endswith("tof_web.py")
    child = web.parse_args(cmd[2:])
    assert child.init_child and child.channel == 4
    assert (child.resolution, child.freq, child.bus, child.mux) == (8, 10, 3, 0x71)
    assert (child.init_timeout, child.max_i2c_errors) == (12.0, 7)


def test_child_mode_needs_a_valid_channel_and_is_hidden_from_help(web, capsys):
    for argv in (["--init-child"], ["--init-child", "--channel", "9"]):
        with pytest.raises(SystemExit) as exc:
            web.parse_args(argv)
        assert exc.value.code == 2
    capsys.readouterr()
    with pytest.raises(SystemExit):
        web.parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--init-child" not in out and "--channel " not in out and "--channels" in out
    assert web.parse_args([]).init_child is False


# -- parent supervision of the child


def test_child_ok(web, monkeypatch):
    fake_child(web, monkeypatch, "print('  init attempt 1/3 failed: x'); " + OK_LINE)
    res = web.run_init_child(web.parse_args([]), 0)
    assert (res.state, res.error, res.runtime) == ("ok", None, None)


def test_child_absent(web, monkeypatch):
    fake_child(web, monkeypatch, 'import json,sys; print(json.dumps({"state": "absent", "error": "no device answers at 0x29"})); sys.exit(10)')
    res = web.run_init_child(web.parse_args([]), 3)
    assert res.state == "absent" and "0x29" in res.error


def test_child_exit_3_reports_the_watchdog_reason(web, monkeypatch):
    fake_child(web, monkeypatch, "import sys; sys.stderr.write('\\n  ERROR: sensor init aborted after 5 consecutive I2C errors (5 errors in 205 transfers)\\n'); sys.exit(3)")
    res = web.run_init_child(web.parse_args([]), 1)
    assert res.state == "init_failed"
    assert res.error.startswith("sensor init aborted after 5 consecutive I2C errors") and "ERROR" not in res.error


def test_child_exit_11_reports_the_json_reason(web, monkeypatch):
    fake_child(web, monkeypatch, 'import json,sys; print(json.dumps({"state": "init_failed", "error": "VL53L5CX not detected on 0x29"})); sys.exit(11)')
    res = web.run_init_child(web.parse_args([]), 1)
    assert res.state == "init_failed" and res.error == "VL53L5CX not detected on 0x29"


def test_child_crash_reports_the_stderr_tail(web, monkeypatch):
    fake_child(web, monkeypatch, "import sys; sys.stderr.write('Traceback\\n  boom happened\\n'); sys.exit(1)")
    res = web.run_init_child(web.parse_args([]), 1)
    assert res.state == "init_failed" and "exit 1" in res.error and "boom happened" in res.error


def test_child_signal_death_is_reported(web, monkeypatch):
    fake_child(web, monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGSEGV)")
    res = web.run_init_child(web.parse_args([]), 1)
    assert res.state == "init_failed" and "signal 11" in res.error


@pytest.mark.parametrize("script", ["print('hello')", "print('{not json')", "print('[1, 2]')", "pass",
                                    'import json; print(json.dumps({"state": "init_failed"}))'])
def test_child_exit_0_without_a_valid_result_is_a_failure(web, monkeypatch, script):
    fake_child(web, monkeypatch, script)
    res = web.run_init_child(web.parse_args([]), 1)
    assert res.state == "init_failed" and "without a valid result" in res.error


def test_child_that_hangs_is_killed_after_timeout_plus_grace(web, monkeypatch, tmp_path):
    monkeypatch.setattr(web, "INIT_ABORT_GRACE_S", 0.3)
    monkeypatch.setattr(web, "CHILD_POLL_S", 0.05)
    pidfile = tmp_path / "pid"
    fake_child(web, monkeypatch, f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(60)")
    t0 = web.time.monotonic()
    res = web.run_init_child(web.parse_args(["--init-timeout", "0.2"]), 1)
    took = web.time.monotonic() - t0
    assert res.state == "init_failed" and res.error.startswith("hung during firmware upload, killed after ")
    assert 0.5 <= took < 5
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)  # the child is gone (killed and reaped)


def test_shutdown_request_kills_the_running_child(web, monkeypatch):
    monkeypatch.setattr(web, "CHILD_POLL_S", 0.05)
    fake_child(web, monkeypatch, "import time; time.sleep(60)")
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    t0 = web.time.monotonic()
    res = web.run_init_child(web.parse_args([]), 1, stop)
    assert res.state == "init_failed" and "shutdown requested" in res.error
    assert web.time.monotonic() - t0 < 5


def test_unstartable_child_is_a_channel_failure(web, monkeypatch):
    monkeypatch.setattr(web, "child_command", lambda a, c: ["/nonexistent/python"])
    res = web.run_init_child(web.parse_args([]), 1)
    assert res.state == "init_failed" and "cannot start" in res.error


# -- init_channel = child + attach


def test_init_channel_attaches_after_a_good_child(web, monkeypatch):
    fake_child(web, monkeypatch, OK_LINE)
    bus = ProbeBus()
    monkeypatch.setattr(web, "attach_sensor", lambda raw, args, ch: web.ChannelRuntime(ch, "sensor", None))
    res = web.init_channel(bus, web.parse_args([]), 2)
    assert res.state == "ok" and res.runtime.sensor == "sensor" and res.runtime.channel == 2


def test_init_channel_failed_child_skips_attach_and_switches_the_mux_off(web, monkeypatch):
    fake_child(web, monkeypatch, "import sys; sys.exit(1)")
    monkeypatch.setattr(web, "attach_sensor", lambda *a: pytest.fail("must not attach after a failed init"))
    bus = ProbeBus()
    res = web.init_channel(bus, web.parse_args([]), 0)
    assert res.state == "init_failed" and res.runtime is None
    assert bus.selected == [0]  # disable_all


def test_init_channel_absent_child_leaves_the_mux_alone(web, monkeypatch):
    fake_child(web, monkeypatch, "import sys; sys.exit(10)")
    bus = ProbeBus()
    res = web.init_channel(bus, web.parse_args([]), 0)
    assert res.state == "absent" and bus.selected == []


@pytest.mark.parametrize("exc", [RuntimeError("VL53L5CX not detected on 0x29"), OSError(5, "Input/output error")])
def test_init_channel_attach_failure_is_reported_not_raised(web, monkeypatch, exc):
    fake_child(web, monkeypatch, OK_LINE)

    def boom(*_a):
        raise exc

    monkeypatch.setattr(web, "attach_sensor", boom)
    res = web.init_channel(ProbeBus(), web.parse_args([]), 0)
    assert res.state == "init_failed" and res.runtime is None and "attach after init failed" in res.error


# -- attach (parent, main thread)


class FakeVL53:
    instances = []

    def __init__(self, **kw):
        self.kw, self.calls = kw, []
        FakeVL53.instances.append(self)

    def start_ranging(self):
        self.calls.append("start_ranging")

    def stop_ranging(self):
        self.calls.append("stop_ranging")

    def set_resolution(self, *_a):
        self.calls.append("set_resolution")

    def set_ranging_frequency_hz(self, *_a):
        self.calls.append("set_ranging_frequency_hz")

    def init(self):
        self.calls.append("init")


@pytest.fixture()
def fake_driver(monkeypatch):
    FakeVL53.instances = []
    monkeypatch.setitem(sys.modules, "vl53l5cx_ctypes", types.SimpleNamespace(VL53L5CX=FakeVL53))
    return FakeVL53


def test_attach_only_starts_ranging_on_a_skip_init_sensor(web, fake_driver):
    bus = ProbeBus()
    rt = web.attach_sensor(bus, web.parse_args(["--res", "8", "--freq", "10"]), 3)
    (sensor,) = fake_driver.instances
    assert sensor.calls == ["start_ranging"]  # never set_resolution / set_ranging_frequency_hz / init
    assert sensor.kw["skip_init"] is True and sensor.kw["i2c_addr"] == 0x29
    assert isinstance(sensor.kw["i2c_dev"], web.tof_read.CountingBus) and sensor.kw["i2c_dev"]._bus is bus
    assert bus.selected == [1 << 3]
    assert rt.sensor is sensor and rt.guard is sensor.kw["i2c_dev"] and rt.channel == 3


def test_attach_fails_when_the_sensor_is_not_alive(web, monkeypatch):
    class Dead:
        def __init__(self, **_kw):
            raise RuntimeError("VL53L5CX not detected on 0x29")

    monkeypatch.setitem(sys.modules, "vl53l5cx_ctypes", types.SimpleNamespace(VL53L5CX=Dead))
    with pytest.raises(RuntimeError, match="not detected"):
        web.attach_sensor(ProbeBus(), web.parse_args([]), 0)


def test_attach_with_i2c_errors_is_a_failure_and_stops_ranging(web, monkeypatch):
    class Noisy(FakeVL53):
        def start_ranging(self):
            super().start_ranging()
            self.kw["i2c_dev"].i2c_rdwr()  # the bus fails: the guard counts it and swallows it

    FakeVL53.instances = []
    monkeypatch.setitem(sys.modules, "vl53l5cx_ctypes", types.SimpleNamespace(VL53L5CX=Noisy))
    with pytest.raises(RuntimeError, match="attach failed: 1 I2C errors"):
        web.attach_sensor(ProbeBus(fail_transfers=True), web.parse_args([]), 0)
    assert FakeVL53.instances[0].calls == ["start_ranging", "stop_ranging"]


# -- the child itself


class ChildBus(ProbeBus):
    def __init__(self, present=True):
        super().__init__(present)
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True


@pytest.fixture()
def child_env(web, monkeypatch):
    bus = ChildBus()
    monkeypatch.setitem(sys.modules, "smbus2", types.SimpleNamespace(SMBus=lambda n: bus))
    monkeypatch.delenv(web.FAULT_ENV, raising=False)
    return bus


def child_args(web, *extra):
    return web.parse_args(["--init-child", "--channel", "2", *extra])


def test_child_main_ok_reports_json_and_switches_the_mux_off(web, child_env, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(web.devices, "require_free", lambda *a: pytest.fail("the child must not check the bus"))

    def init(bus, args, freq, **kw):
        seen.update(bus=bus, freq=freq, kw=kw)
        return object()

    monkeypatch.setattr(web.tof_read, "init_with_watchdog", init)
    rc = web.main(["--init-child", "--channel", "2", "--freq", "9"])
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0 and json.loads(out[-1])["state"] == "ok"
    assert seen["freq"] == 9 and seen["kw"] == {"start_ranging": False} and seen["bus"] is child_env
    assert child_env.selected == [0b100, 0] and child_env.closed


def test_child_main_absent(web, child_env, capsys):
    child_env.present = False
    rc = web.child_main(child_args(web))
    assert rc == web.EXIT_CHILD_ABSENT and json.loads(capsys.readouterr().out)["state"] == "absent"
    assert child_env.selected[-1] == 0


def test_child_main_init_failure_carries_the_reason(web, child_env, monkeypatch, capsys):
    def boom(*_a, **_k):
        raise RuntimeError("sensor init failed after 3 attempts: nope")

    monkeypatch.setattr(web.tof_read, "init_with_watchdog", boom)
    rc = web.child_main(child_args(web))
    res = json.loads(capsys.readouterr().out)
    assert rc == web.EXIT_CHILD_FAILED and res["state"] == "init_failed" and "nope" in res["error"]
    assert child_env.selected[-1] == 0


def test_child_main_mux_select_failure(web, child_env, capsys):
    child_env.fail = True
    rc = web.child_main(child_args(web))
    assert rc == web.EXIT_CHILD_FAILED and "mux channel select failed" in json.loads(capsys.readouterr().out)["error"]


def test_child_main_injects_a_faulty_bus_only_for_its_own_channel(web, child_env, monkeypatch):
    buses = []
    monkeypatch.setattr(web.tof_read, "init_with_watchdog", lambda bus, *a, **k: buses.append(bus) or object())
    monkeypatch.setenv(web.FAULT_ENV, "2:i2c")
    web.child_main(child_args(web))
    monkeypatch.setenv(web.FAULT_ENV, "1:i2c")
    web.child_main(child_args(web))
    assert isinstance(buses[0], web.FaultBus) and buses[0].kind == "i2c" and buses[1] is child_env


def test_child_main_hang_fault_runs_without_a_watchdog(web, child_env, monkeypatch):
    monkeypatch.setattr(web.tof_read, "init_with_watchdog", lambda *a, **k: pytest.fail("a hung child has no watchdog"))
    calls = []
    monkeypatch.setattr(web.tof_read, "init_sensor", lambda guard, *a, **k: calls.append((guard, a, k)) or object())
    monkeypatch.setenv(web.FAULT_ENV, "2:hang")
    assert web.child_main(child_args(web)) == 0
    guard, _, kw = calls[0]
    assert isinstance(guard._bus, web.FaultBus) and guard._bus.kind == "hang" and kw == {"start_ranging": False}


@pytest.mark.parametrize("text, channel, kind", [
    (None, 1, None), ("", 1, None), ("1:hang", 1, "hang"), ("1:i2c", 1, "i2c"), ("1:hang", 2, None), (" 3:i2c ", 3, "i2c"),
])
def test_parse_fault(web, text, channel, kind):
    assert web.parse_fault(text, channel) == kind


@pytest.mark.parametrize("text", ["hang", "1:boom", "x:hang", "1"])
def test_parse_fault_ignores_garbage_with_a_warning(web, text, capsys):
    assert web.parse_fault(text, 1) is None
    assert "ignoring invalid SWARM_TOF_INIT_FAULT" in capsys.readouterr().err


def test_fault_bus_i2c_fails_after_n_transfers_and_the_guard_trips(web):
    inner = ProbeBus()
    guard = web.tof_read.CountingBus(web.FaultBus(inner, "i2c", after=3), max_errors=2)
    for _ in range(3):
        guard.i2c_rdwr()
    assert guard.total_errors == 0 and not guard.aborted.is_set()
    guard.i2c_rdwr()
    guard.i2c_rdwr()
    assert guard.total_errors == 2 and guard.aborted.is_set()
    assert "injected fault" in str(guard.last_error)


def test_fault_bus_hang_blocks_the_caller(web):
    bus = web.FaultBus(ProbeBus(), "hang", after=1)
    bus.i2c_rdwr()
    t = threading.Thread(target=bus.i2c_rdwr, daemon=True)
    t.start()
    t.join(0.3)
    assert t.is_alive()  # blocked "forever" (daemon thread, dies with the test process)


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
