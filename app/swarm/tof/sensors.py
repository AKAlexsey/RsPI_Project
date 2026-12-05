"""The hardware layer of swarm-tof: the TCA9548A mux and the VL53L5CX sensors behind it.

Everything that touches I2C or the C driver lives here, behind a small interface the service uses and the tests fake:

    backend.open_bus()          open /dev/i2c-N                       (raises OSError)
    backend.probe(channel)      cheap: select the mux channel, does 0x29 ACK?
    backend.open(sensor_cfg)    full init: firmware upload, resolution, rate, start ranging -> handle
                                (raises SensorInitError)
    handle.poll()               (distance_mm, status) of a new frame, or None when none is ready (raises SensorError)
    handle.stop()               stop ranging (best effort)
    backend.mux_off() / backend.close_bus()

**Main thread only.** The ctypes driver declares no restype for its C functions, so in any other thread malloc hands out
64-bit addresses that get truncated (segfault on aarch64). `open`, `poll` and `probe` must be called from the main thread.
The only other thread is the init watchdog, which touches nothing but the I2C guard.

**Init guard.** The driver swallows every exception of its I2C callbacks, so a bad bus makes the C code spin through the
whole 84 KB firmware upload. `I2CGuard` wraps the SMBus handed to the driver: it counts failed transfers and, when the
watchdog gives up (too many consecutive errors, or the init timeout), turns further transfers into no-ops so the C call
returns quickly. A call that is still stuck after INIT_ABORT_GRACE_S ends the process (`os._exit`, systemd restarts it).
**Command channel during init.** An init takes seconds; a service that does not answer `ping` for that long looks dead.
The guard calls `on_transfer` (the service's `pump`) at most every PUMP_INTERVAL_S from inside the driver callbacks, still
in the main thread, so the command channel and the 1 Hz health topics keep running during an init.
"""

from __future__ import annotations

import importlib
import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from swarm import i2c
from swarm.tof.config import SensorConfig, TofConfig

SENSOR_ADDR = 0x29  # VL53L5CX default address (every sensor sits behind its own mux channel)
PUMP_INTERVAL_S = 0.05
INIT_ABORT_GRACE_S = 15.0  # after the watchdog gave up: how long a stuck C call may take before the process ends
EXIT_INIT_STUCK = 3

log = logging.getLogger("swarm.tof.sensors")


class SensorError(Exception):
    """A read failed: the sensor stopped answering."""


class SensorInitError(SensorError):
    """The init failed (no driver, I2C errors, timeout, wrong answer)."""


class I2CGuard:
    """The SMBus object handed to the VL53L5CX driver: counts failed transfers and can switch them off (see the module doc)."""

    def __init__(self, bus: Any, max_errors: int, on_transfer: Callable[[], None] | None = None) -> None:
        self._bus = bus
        self.max_errors = max_errors
        self.on_transfer = on_transfer
        self.aborted = threading.Event()
        self.consecutive_errors = 0
        self.total_errors = 0
        self.transfers = 0
        self.last_error: OSError | None = None
        self._last_pump = 0.0

    def i2c_rdwr(self, *msgs: Any) -> None:
        if self.aborted.is_set():
            return
        if self.on_transfer is not None:
            now = time.monotonic()
            if now - self._last_pump >= PUMP_INTERVAL_S:
                self._last_pump = now
                try:
                    self.on_transfer()
                except Exception:  # noqa: BLE001 - an exception must not travel into the C driver
                    log.exception("pump failed during sensor init")
        self.transfers += 1
        try:
            self._bus.i2c_rdwr(*msgs)
        except OSError as exc:
            self.last_error = exc
            self.total_errors += 1
            self.consecutive_errors += 1
        else:
            self.consecutive_errors = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._bus, name)


class Vl53Handle:
    """One initialised, ranging sensor."""

    def __init__(self, backend: Vl53Backend, sensor: SensorConfig, driver: Any, guard: I2CGuard) -> None:
        self._backend = backend
        self._sensor = sensor
        self._driver = driver
        self._guard = guard
        self._failed_polls = 0

    def poll(self) -> tuple[list[int], list[int]] | None:
        errors_before = self._guard.total_errors
        try:
            self._backend.select(self._sensor.channel)
            ready = self._driver.data_ready()
            data = self._driver.get_data() if ready else None
        except (OSError, RuntimeError) as exc:
            self._backend.deselect()
            self._failed_polls += 1
            if self._failed_polls >= self._guard.max_errors:
                raise SensorError(f"read failed {self._failed_polls} times in a row: {exc}") from exc
            return None
        if self._guard.total_errors != errors_before:  # the driver swallowed an I2C error: the data (if any) is garbage
            self._backend.deselect()
            self._failed_polls += 1
            if self._failed_polls >= self._guard.max_errors:
                raise SensorError(f"I2C errors on {self._failed_polls} reads in a row (last: {self._guard.last_error})")
            return None
        self._failed_polls = 0
        if data is None:
            return None
        n = self._sensor.res * self._sensor.res
        return list(data.distance_mm[0])[:n], list(data.target_status[0])[:n]

    def stop(self) -> None:
        try:
            self._backend.select(self._sensor.channel)
            self._driver.stop_ranging()
        except Exception as exc:  # noqa: BLE001 - cleanup must not hide the real problem
            log.warning("stop of sensor %s failed: %s", self._sensor.name, exc)


class Vl53Backend:
    def __init__(
        self,
        config: TofConfig,
        *,
        pump: Callable[[], None] | None = None,
        smbus_factory: Callable[[int], Any] | None = None,
        driver_module: Callable[[], Any] | None = None,
        exit_fn: Callable[[int], None] = os._exit,
    ) -> None:
        self._config = config
        self._pump = pump
        self._smbus_factory = smbus_factory
        self._driver_module = driver_module or (lambda: importlib.import_module("vl53l5cx_ctypes"))
        self._exit_fn = exit_fn
        self._bus: Any = None
        self._selected: int | None = None

    # -- bus and mux ---------------------------------------------------------------------------------------------

    def open_bus(self) -> None:
        factory = self._smbus_factory
        if factory is None:
            from smbus2 import SMBus

            factory = SMBus
        self._bus = factory(self._config.i2c_bus)
        self._selected = None

    def close_bus(self) -> None:
        if self._bus is not None:
            try:
                self._bus.close()
            finally:
                self._bus = None

    def select(self, channel: int) -> None:
        """Enable exactly one mux channel (cached: the write is skipped when it is already selected)."""
        if self._selected != channel:
            try:
                i2c.select_channel(self._bus, self._config.mux_addr, channel)
            except OSError:
                self._selected = None
                raise
            self._selected = channel

    def deselect(self) -> None:
        """Forget the cached channel (after an error the mux state is unknown)."""
        self._selected = None

    def mux_off(self) -> None:
        if self._bus is None:
            return
        try:
            i2c.disable_all(self._bus, self._config.mux_addr)
        except OSError as exc:
            log.warning("could not switch the mux off: %s", exc)
        self._selected = None

    def probe(self, channel: int) -> bool:
        """True if something ACKs at 0x29 behind `channel`. Cheap (two I2C transfers): run before any firmware upload."""
        try:
            self.select(channel)
        except OSError:
            return False
        return i2c.probe(self._bus, SENSOR_ADDR)

    # -- sensor init ---------------------------------------------------------------------------------------------

    def open(self, sensor: SensorConfig) -> Vl53Handle:
        try:
            driver = self._driver_module()
        except ImportError as exc:
            raise SensorInitError(f"vl53l5cx_ctypes is not installed: {exc}") from exc
        guard = I2CGuard(self._bus, self._config.max_i2c_errors, self._pump)
        try:
            self.select(sensor.channel)
        except OSError as exc:
            raise SensorInitError(f"mux channel {sensor.channel} cannot be selected: {exc}") from exc

        done = threading.Event()
        reason: list[str] = []
        timeout = self._config.init_timeout_s

        def watch() -> None:
            deadline = time.monotonic() + timeout
            while not done.wait(0.05):
                if guard.consecutive_errors >= guard.max_errors:
                    reason.append(f"{guard.consecutive_errors} consecutive I2C errors (last: {guard.last_error})")
                elif time.monotonic() >= deadline:
                    reason.append(f"no result within {timeout:g} s")
                else:
                    continue
                guard.aborted.set()
                if not done.wait(INIT_ABORT_GRACE_S):
                    log.critical("the sensor driver is stuck after an abort (%s); ending the process", reason[0])
                    self._exit_fn(EXIT_INIT_STUCK)
                return

        watchdog = threading.Thread(target=watch, name="tof-init-watchdog", daemon=True)
        watchdog.start()
        last: Exception | None = None
        try:
            for attempt in range(1, self._config.init_attempts + 1):
                try:
                    sensor_driver = driver.VL53L5CX(i2c_addr=SENSOR_ADDR, i2c_dev=guard, skip_init=False)
                    sensor_driver.set_resolution(sensor.res * sensor.res)  # must precede start_ranging()
                    sensor_driver.set_ranging_frequency_hz(sensor.hz)
                    if guard.aborted.is_set():
                        raise SensorInitError("aborted")
                    sensor_driver.start_ranging()
                    break
                except (OSError, RuntimeError, SensorInitError) as exc:
                    last = exc
                    log.warning("sensor %s init attempt %d/%d failed: %s", sensor.name, attempt, self._config.init_attempts, exc)
                    if guard.aborted.is_set():
                        break
                    time.sleep(0.5)
            else:
                guard.aborted.set()
        finally:
            done.set()
            watchdog.join()
        if guard.aborted.is_set():
            self.deselect()
            why = reason[0] if reason else f"{last}"
            raise SensorInitError(f"init failed: {why}")
        guard.on_transfer = None
        guard.consecutive_errors = 0
        return Vl53Handle(self, sensor, sensor_driver, guard)
