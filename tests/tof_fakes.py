"""Fakes shared by the swarm-tof tests: a manual clock, a recording publisher, a fake sensor backend, a fake SMBus."""

from __future__ import annotations

from swarm.tof.config import SensorConfig, TofConfig
from swarm.tof.sensors import SensorError, SensorInitError


class Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeServer:
    """Stands in for CommandServer: `poll(wait_ms)` is the idle time of the loop, so it advances the manual clock."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.polls: list[int] = []

    def poll(self, wait_ms: int = 0) -> int:
        self.polls.append(wait_ms)
        self.clock.advance(wait_ms / 1000.0)
        return 0


class FakePublisher:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: dict) -> None:
        self.messages.append((topic, payload))

    def topic(self, name: str) -> list[dict]:
        return [p for t, p in self.messages if t == name]

    def last(self, name: str) -> dict:
        return self.topic(name)[-1]

    def clear(self) -> None:
        self.messages.clear()


def cfg_dict(**over) -> dict:
    sensors = [
        _s("front", 0, 0, 0), _s("right", 1, 90, 0), _s("rear", 2, 180, 0), _s("left", 3, -90, 0),
        _s("top", 4, 0, 90, pos_m=[0, 0, 0.03]), _s("bottom", 5, 0, -90, enabled=False, pos_m=[0, 0, -0.03]),
    ]  # fmt: skip
    data = {
        "version": 1, "i2c_bus": 1, "mux_addr": 0x70, "obstacle_band_m": 0.5, "obstacles_hz": 10, "retry_s": 30, "init_timeout_s": 30,
        "init_attempts": 2, "max_i2c_errors": 5, "sensors": sensors,
    }  # fmt: skip
    data.update(over)
    return data


def _s(name, channel, yaw, pitch, **over) -> dict:
    base = {
        "name": name, "channel": channel, "enabled": True, "pos_m": [0.0, 0.0, 0.0], "yaw_deg": yaw, "pitch_deg": pitch, "roll_deg": 0,
        "res": 4, "hz": 15, "fov_deg": [60, 60], "max_range_m": 4.0, "min_range_m": 0.02,
    }  # fmt: skip
    base.update(over)
    return base


def make_config(**over) -> TofConfig:
    from swarm.tof import config

    return config.validate(cfg_dict(**over))


class FakeHandle:
    """A ranging sensor: `poll()` returns a frame every `period_s` of manual-clock time, unless `silent` or `broken`."""

    def __init__(self, clock: Clock, cfg: SensorConfig, distance_mm: int = 1000, status: int = 5, period_s: float = 1 / 15) -> None:
        self.clock, self.cfg = clock, cfg
        self.distance_mm, self.status, self.period_s = distance_mm, status, period_s
        self.silent = False
        self.broken: Exception | None = None
        self.stopped = False
        self._next = clock()

    def poll(self):
        if self.broken is not None:
            raise self.broken
        if self.silent or self.clock() < self._next:
            return None
        self._next = self.clock() + self.period_s
        n = self.cfg.res * self.cfg.res
        return [self.distance_mm] * n, [self.status] * n

    def stop(self) -> None:
        self.stopped = True


class FakeBackend:
    """The sensor hardware: `present` channels ACK a probe; `init_fail` channels ACK but fail the init."""

    def __init__(self, clock: Clock, present=(0, 1, 2, 3, 4, 5)) -> None:
        self.clock = clock
        self.present = set(present)
        self.init_fail: dict[int, str] = {}
        self.bus_error: OSError | None = None
        self.bus_open_calls = 0
        self.probes: list[int] = []
        self.opens: list[int] = []
        self.handles: dict[int, FakeHandle] = {}
        self.init_takes_s = 0.0
        self.on_open = None  # called inside open() (the pump hook of the real backend)
        self.muxed_off = False
        self.bus_closed = False
        self.settings: dict[int, tuple[int, int]] = {}

    def open_bus(self) -> None:
        self.bus_open_calls += 1
        if self.bus_error is not None:
            raise self.bus_error

    def close_bus(self) -> None:
        self.bus_closed = True

    def mux_off(self) -> None:
        self.muxed_off = True

    def probe(self, channel: int) -> bool:
        self.probes.append(channel)
        return channel in self.present

    def open(self, sensor: SensorConfig) -> FakeHandle:
        self.opens.append(sensor.channel)
        if self.on_open is not None:
            self.on_open()
        self.clock.advance(self.init_takes_s)
        if sensor.channel in self.init_fail:
            raise SensorInitError(self.init_fail[sensor.channel])
        if sensor.channel not in self.present:
            raise SensorInitError("vanished")
        handle = FakeHandle(self.clock, sensor)
        self.handles[sensor.channel] = handle
        self.settings[sensor.channel] = (sensor.res, sensor.hz)
        return handle


class FakeSMBus:
    """Enough SMBus for the mux and the probe: write_byte selects a channel, write_quick ACKs 0x29 on present channels."""

    def __init__(self, present_channels=(0,), mux_addr=0x70) -> None:
        self.present_channels = set(present_channels)
        self.mux_addr = mux_addr
        self.selected: int | None = None
        self.mux_present = True
        self.fail_rdwr = False
        self.rdwr_calls = 0
        self.closed = False

    def write_byte(self, addr: int, value: int) -> None:
        if addr != self.mux_addr or not self.mux_present:
            raise OSError(121, "no mux")
        self.selected = None if value == 0 else value.bit_length() - 1

    def write_quick(self, addr: int) -> None:
        if addr == 0x29 and self.selected in self.present_channels:
            return
        raise OSError(121, "no ack")

    def i2c_rdwr(self, *msgs) -> None:
        self.rdwr_calls += 1
        if self.fail_rdwr:
            raise OSError(5, "i2c error")

    def close(self) -> None:
        self.closed = True


__all__ = ["Clock", "FakeBackend", "FakeHandle", "FakePublisher", "FakeSMBus", "FakeServer", "SensorError", "cfg_dict", "make_config"]
