"""swarm.tof.sensors: the I2C guard, the mux and the VL53L5CX wrapper, with a fake SMBus and a fake driver module."""

import threading
import time
import types

import pytest
from tof_fakes import FakeSMBus, make_config

from swarm.tof import sensors
from swarm.tof.sensors import I2CGuard, SensorError, SensorInitError, Vl53Backend


def fake_driver(script=None, ready=True):
    """A stand-in for the vl53l5cx_ctypes module. `script(instance)` runs inside the constructor (the firmware upload)."""

    class Sensor:
        instances: list = []

        def __init__(self, i2c_addr, i2c_dev, skip_init=False):
            self.addr, self.dev, self.skip_init = i2c_addr, i2c_dev, skip_init
            self.resolution = self.hz = None
            self.ranging = False
            self.ready = ready
            self.raise_in_ready: Exception | None = None
            self.bus_traffic_in_ready = False
            Sensor.instances.append(self)
            if script is not None:
                script(self)

        def set_resolution(self, n):
            self.resolution = n

        def set_ranging_frequency_hz(self, hz):
            self.hz = hz

        def start_ranging(self):
            self.ranging = True

        def stop_ranging(self):
            self.ranging = False

        def data_ready(self):
            if self.raise_in_ready is not None:
                raise self.raise_in_ready
            if self.bus_traffic_in_ready:
                self.dev.i2c_rdwr("read")
            return self.ready

        def get_data(self):
            return types.SimpleNamespace(distance_mm=[list(range(64))], target_status=[[5] * 64])

    return types.SimpleNamespace(VL53L5CX=Sensor)


def backend(smbus=None, driver=None, exit_fn=None, pump=None, **cfg):
    smbus = smbus or FakeSMBus(present_channels=(0,))
    be = Vl53Backend(
        make_config(**cfg), pump=pump, smbus_factory=lambda number: smbus, driver_module=lambda: driver or fake_driver(),
        exit_fn=exit_fn or (lambda code: None),
    )  # fmt: skip
    be.open_bus()
    return be, smbus


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    real = time.sleep
    monkeypatch.setattr(sensors.time, "sleep", lambda s: real(min(s, 0.001)))


def sensor_cfg(be, name="front"):
    return next(s for s in be._config.sensors if s.name == name)


# ---------------------------------------------------------------------------------------------- guard


def test_guard_counts_errors_and_resets_the_consecutive_count_on_success():
    bus = FakeSMBus()
    guard = I2CGuard(bus, 3)
    bus.fail_rdwr = True
    guard.i2c_rdwr("x")
    guard.i2c_rdwr("x")
    assert (guard.total_errors, guard.consecutive_errors) == (2, 2) and isinstance(guard.last_error, OSError)
    bus.fail_rdwr = False
    guard.i2c_rdwr("x")
    assert (guard.total_errors, guard.consecutive_errors, guard.transfers) == (2, 0, 3)


def test_guard_turns_transfers_into_no_ops_once_aborted():
    bus = FakeSMBus()
    guard = I2CGuard(bus, 3)
    guard.aborted.set()
    guard.i2c_rdwr("x")
    assert bus.rdwr_calls == 0 and guard.transfers == 0


def test_guard_pumps_at_most_every_pump_interval_and_survives_a_failing_pump(monkeypatch, caplog):
    calls = []

    def pump():
        calls.append(1)
        raise RuntimeError("pump bug")

    bus = FakeSMBus()
    guard = I2CGuard(bus, 3, on_transfer=pump)
    for _ in range(200):
        guard.i2c_rdwr("x")
    assert len(calls) == 1  # 200 transfers in well under 50 ms
    assert bus.rdwr_calls == 200 and "pump failed" in caplog.text
    monkeypatch.setattr(sensors, "PUMP_INTERVAL_S", 0.0)
    guard.i2c_rdwr("x")
    assert len(calls) == 2


def test_guard_passes_other_attributes_to_the_bus():
    bus = FakeSMBus()
    assert I2CGuard(bus, 3).mux_addr == 0x70


# ---------------------------------------------------------------------------------------------- bus, mux, probe


def test_probe_selects_the_channel_and_checks_0x29():
    be, bus = backend(smbus=FakeSMBus(present_channels=(0, 2)))
    assert be.probe(0) and be.probe(2)
    assert not be.probe(1) and not be.probe(5)
    assert bus.selected == 5


def test_probe_is_false_when_the_mux_does_not_answer():
    bus = FakeSMBus(present_channels=(0,))
    bus.mux_present = False
    be, _ = backend(smbus=bus)
    assert be.probe(0) is False


def test_select_is_cached_and_forgotten_after_an_error():
    be, bus = backend(smbus=FakeSMBus(present_channels=(0,)))
    writes = []
    original = bus.write_byte
    bus.write_byte = lambda addr, value: (writes.append(value), original(addr, value))[1]
    be.select(3)
    be.select(3)
    assert writes == [8]
    be.deselect()
    be.select(3)
    assert writes == [8, 8]
    bus.mux_present = False
    be.select(4) if False else None
    with pytest.raises(OSError):
        be.select(4)
    bus.mux_present = True
    be.select(3)  # the failed select left no stale cache entry for 4 or 3
    assert writes[-1] == 8


def test_mux_off_and_close_bus():
    be, bus = backend()
    be.select(2)
    be.mux_off()
    assert bus.selected is None
    be.close_bus()
    assert bus.closed
    be.mux_off()  # no bus: no error


def test_open_bus_uses_the_configured_bus_number():
    seen = []
    be = Vl53Backend(make_config(i2c_bus=7), smbus_factory=lambda n: seen.append(n) or FakeSMBus())
    be.open_bus()
    assert seen == [7]


# ---------------------------------------------------------------------------------------------- init and reads


def test_open_configures_the_sensor_from_its_config_and_starts_ranging():
    driver = fake_driver()
    be, bus = backend(driver=driver, sensors=None) if False else backend(driver=driver)
    handle = be.open(sensor_cfg(be, "right"))
    inst = driver.VL53L5CX.instances[-1]
    assert (inst.addr, inst.skip_init, inst.resolution, inst.hz, inst.ranging) == (0x29, False, 16, 15, True)
    assert inst.dev.max_errors == be._config.max_i2c_errors
    assert bus.selected == 1  # the sensor's own mux channel was selected for the upload
    assert handle is not None


def test_open_uses_the_resolution_and_rate_of_that_sensor():
    sensors_cfg = [dict(name="a", channel=0, enabled=True, pos_m=[0, 0, 0], yaw_deg=0, pitch_deg=0, roll_deg=0, res=8, hz=10,
                        fov_deg=[45, 45], max_range_m=3.5, min_range_m=0.02)]  # fmt: skip
    driver = fake_driver()
    be, _ = backend(driver=driver, sensors=sensors_cfg)
    be.open(sensor_cfg(be, "a"))
    inst = driver.VL53L5CX.instances[-1]
    assert (inst.resolution, inst.hz) == (64, 10)


def test_poll_returns_the_zones_of_the_configured_resolution_or_none_when_not_ready():
    driver = fake_driver()
    be, _ = backend(driver=driver)
    handle = be.open(sensor_cfg(be))
    dist, status = handle.poll()
    assert dist == list(range(16)) and status == [5] * 16
    driver.VL53L5CX.instances[-1].ready = False
    assert handle.poll() is None


def test_poll_counts_swallowed_i2c_errors_and_gives_up_after_max_errors():
    driver = fake_driver()
    be, bus = backend(driver=driver, max_i2c_errors=3)
    handle = be.open(sensor_cfg(be))
    inst = driver.VL53L5CX.instances[-1]
    inst.bus_traffic_in_ready = True
    bus.fail_rdwr = True  # the driver callback swallows the error: only the guard's counter shows it
    assert handle.poll() is None and handle.poll() is None
    with pytest.raises(SensorError, match="3 reads in a row"):
        handle.poll()


def test_a_good_read_resets_the_failure_count():
    driver = fake_driver()
    be, bus = backend(driver=driver, max_i2c_errors=3)
    handle = be.open(sensor_cfg(be))
    inst = driver.VL53L5CX.instances[-1]
    inst.bus_traffic_in_ready = True
    bus.fail_rdwr = True
    assert handle.poll() is None and handle.poll() is None
    bus.fail_rdwr = False
    assert handle.poll() is not None
    bus.fail_rdwr = True
    assert handle.poll() is None and handle.poll() is None  # the count started again from zero


def test_poll_failures_raised_by_the_driver_count_the_same_way():
    driver = fake_driver()
    be, _ = backend(driver=driver, max_i2c_errors=2)
    handle = be.open(sensor_cfg(be))
    driver.VL53L5CX.instances[-1].raise_in_ready = OSError(5, "I/O error")
    assert handle.poll() is None
    with pytest.raises(SensorError):
        handle.poll()


def test_stop_selects_the_channel_and_swallows_errors(caplog):
    driver = fake_driver()
    be, bus = backend(driver=driver)
    handle = be.open(sensor_cfg(be))
    bus.selected = None
    be.deselect()
    handle.stop()
    assert driver.VL53L5CX.instances[-1].ranging is False and bus.selected == 0
    bus.mux_present = False
    be.deselect()
    handle.stop()  # the mux is gone: logged, not raised
    assert "stop of sensor front failed" in caplog.text


# ---------------------------------------------------------------------------------------------- init failures


def test_init_failure_after_all_attempts_is_a_sensor_init_error():
    attempts = []

    def script(inst):
        attempts.append(1)
        raise RuntimeError("VL53L5CX init failed!")

    be, _ = backend(driver=fake_driver(script), init_attempts=2)
    with pytest.raises(SensorInitError, match="init failed"):
        be.open(sensor_cfg(be))
    assert len(attempts) == 2


def test_init_succeeds_on_the_second_attempt():
    state = {"n": 0}

    def script(inst):
        state["n"] += 1
        if state["n"] == 1:
            raise OSError(5, "firmware upload hiccup")

    driver = fake_driver(script)
    be, _ = backend(driver=driver, init_attempts=2)
    be.open(sensor_cfg(be))
    assert state["n"] == 2 and driver.VL53L5CX.instances[-1].ranging


def test_init_is_aborted_after_consecutive_i2c_errors_and_the_c_driver_spin_ends():
    seen = {}

    def script(inst):  # the C driver: keeps pushing the firmware, ignoring errors
        inst.dev.i2c_rdwr("fw")
        deadline = time.monotonic() + 5
        while not inst.dev.aborted.is_set() and time.monotonic() < deadline:
            inst.dev.i2c_rdwr("fw")
            time.sleep(0.001)
        seen["aborted"] = inst.dev.aborted.is_set()

    bus = FakeSMBus(present_channels=(0,))
    bus.fail_rdwr = True
    be, _ = backend(smbus=bus, driver=fake_driver(script), max_i2c_errors=5)
    started = time.monotonic()
    with pytest.raises(SensorInitError, match="consecutive I2C errors"):
        be.open(sensor_cfg(be))
    assert seen["aborted"] and time.monotonic() - started < 3
    calls_after = bus.rdwr_calls
    time.sleep(0.05)
    assert bus.rdwr_calls == calls_after


def test_init_timeout_aborts_the_driver():
    def script(inst):
        deadline = time.monotonic() + 5
        while not inst.dev.aborted.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)

    be, _ = backend(driver=fake_driver(script), init_timeout_s=0.2)
    started = time.monotonic()
    with pytest.raises(SensorInitError, match="no result within 0.2 s"):
        be.open(sensor_cfg(be))
    assert time.monotonic() - started < 3


def test_a_driver_that_stays_stuck_after_the_abort_ends_the_process(monkeypatch):
    monkeypatch.setattr(sensors, "INIT_ABORT_GRACE_S", 0.1)
    release = threading.Event()
    exits = []

    def script(inst):
        release.wait(5)  # a C call that never returns on its own

    be, _ = backend(driver=fake_driver(script), exit_fn=exits.append, init_timeout_s=0.1)
    timer = threading.Timer(0.6, release.set)
    timer.start()
    with pytest.raises(SensorInitError):
        be.open(sensor_cfg(be))
    timer.cancel()
    assert exits == [sensors.EXIT_INIT_STUCK]


def test_missing_driver_module_is_an_init_error():
    def missing():
        raise ImportError("No module named vl53l5cx_ctypes")

    be = Vl53Backend(make_config(), smbus_factory=lambda n: FakeSMBus(), driver_module=missing)
    be.open_bus()
    with pytest.raises(SensorInitError, match="not installed"):
        be.open(be._config.sensors[0])


def test_mux_failure_during_open_is_an_init_error():
    bus = FakeSMBus(present_channels=(0,))
    bus.mux_present = False
    be, _ = backend(smbus=bus)
    with pytest.raises(SensorInitError, match="cannot be selected"):
        be.open(sensor_cfg(be))


def test_the_pump_hook_runs_during_the_init_and_not_after(monkeypatch):
    monkeypatch.setattr(sensors, "PUMP_INTERVAL_S", 0.0)
    pumped = []

    def script(inst):
        inst.dev.i2c_rdwr("fw")
        inst.dev.i2c_rdwr("fw")

    driver = fake_driver(script)
    be, _ = backend(driver=driver, pump=lambda: pumped.append(1))
    handle = be.open(sensor_cfg(be))
    assert len(pumped) == 2
    driver.VL53L5CX.instances[-1].bus_traffic_in_ready = True
    handle.poll()
    assert len(pumped) == 2  # reads do not pump
