"""swarm-tof: the ToF service (contract docs/contracts/swarm_bus.md §5, §5.1, §7; task plan N4).

One loop in the main thread does everything (the VL53L5CX driver must be used from the main thread only):
read every sensor whose data is ready and publish `tof.frame`; publish `tof.obstacles`; publish `tof.health` and
`tof.service` once per second; answer commands (`CommandServer.poll`). All sensor parameters come from the config file
(`/etc/swarm/tof.yaml`, see `swarm.tof.config`); there are no per-channel constants in this code.

Sensor states (`tof.health`): `ok`, `stale` (no frame for 3 periods, at least 0.5 s), `error` (a read or an init failed;
retried after `retry_s`), `missing` (nothing ACKs at 0x29 behind the channel; probed every `retry_s`). A sensor that has not
been tried yet reports `missing`. The cheap probe always runs before the firmware upload, so a dead channel never stalls the loop.

`tof.service`: `starting` until every enabled sensor was tried once, then `ok` (all enabled sensors ok) or `degraded`;
`error` for a bad config or no I2C bus (the service then reads no sensors but keeps answering commands, no crash loop).

Valid zones (the filter, contract §5): ST status 5 (valid), 6 and 9 (valid with lower confidence), and a distance inside the
sensor's `min_range_m`..`max_range_m`. Everything else (13 = suspect, 255 = no target, ...) is ignored.
"""

from __future__ import annotations

import argparse
import logging
import math
import signal
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from swarm import bus, config as env_config, runtime
from swarm.tof import config as tof_config
from swarm.tof import geometry
from swarm.tof.config import SensorConfig, TofConfig
from swarm.tof.sensors import SensorError, Vl53Backend

NAME = "tof"
VERSION = "1.0.0"

STALE_MIN_S = 0.5  # a sensor is stale after max(3 periods, this)
STALE_PERIODS = 3
STALE_TO_ERROR_S = 5.0  # stale this long: treat the sensor as failed (stop it, retry after retry_s)
POLL_RETRY_S = 0.004  # data not ready yet: look again after this
FRAME_CHECK_FRACTION = 0.5  # after a frame, do not look again for this fraction of the period
RATE_WINDOW_S = 3.0
MAX_WAIT_MS = 20  # the loop sleeps in CommandServer.poll for at most this long
HEALTH_INTERVAL_S = 1.0

log = logging.getLogger("swarm.tof")


@dataclass
class _Sensor:
    cfg: SensorConfig
    model: geometry.ZoneModel
    state: str = "pending"  # pending (not tried yet) | ok | stale | missing | error
    handle: Any = None
    next_attempt: float = 0.0
    next_poll: float = 0.0
    last_frame_t: float | None = None
    last_data: tuple[list[int], list[int]] | None = None
    points: list[geometry.Vec] = field(default_factory=list)
    points_stale: bool = True
    times: deque = field(default_factory=deque)
    detail: str = ""
    init_s: float | None = None

    @property
    def health_state(self) -> str:
        return "missing" if self.state == "pending" else self.state

    def rate_hz(self, now: float) -> float:
        while self.times and now - self.times[0] > RATE_WINDOW_S:
            self.times.popleft()
        if len(self.times) < 2:
            return 0.0
        span = self.times[-1] - self.times[0]
        return (len(self.times) - 1) / span if span > 0 else 0.0

    def stale_after_s(self) -> float:
        return max(STALE_PERIODS / self.cfg.hz, STALE_MIN_S)


class TofService:
    """The service logic. `backend` is a `Vl53Backend` (or a fake); `publisher` and `server` are the bus objects."""

    def __init__(
        self,
        config: TofConfig | None,
        config_problems: list[str] | None,
        backend: Any,
        publisher: Any,
        server: Any = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.config_problems = config_problems or []
        self.backend = backend
        self.publisher = publisher
        self.server = server
        self.clock = clock
        self.started = clock()
        self.seq = 0
        self.sensors: list[_Sensor] = []
        self.bus_error: str | None = None
        self.bus_open = False
        self.next_bus_attempt = 0.0
        self.next_obstacles = 0.0
        self.next_health = 0.0
        self.working_on: str | None = None
        self._loop_ms_sum = 0.0
        self._loop_ms_max = 0.0
        self._loop_count = 0
        if config is not None:
            self.sensors = [
                _Sensor(
                    s,
                    geometry.ZoneModel(s.pos_m, s.yaw_deg, s.pitch_deg, s.roll_deg, s.res, s.fov_deg),
                )
                for s in config.enabled_sensors
            ]
        if self.config_problems:
            log.error("bad config, reading no sensors (fix the file and restart swarm-tof): %s", "; ".join(self.config_problems))

    # ---------------------------------------------------------------------------------------------- state

    def overall(self) -> tuple[str, str]:
        if self.config is None:
            return "error", "bad config: " + "; ".join(self.config_problems)
        if self.bus_error is not None:
            return "error", f"no I2C bus: {self.bus_error}"
        suffix = f" (initialising {self.working_on})" if self.working_on else ""
        if not self.sensors:
            return "ok", "no sensors enabled" + suffix
        if any(s.state == "pending" for s in self.sensors):
            return "starting", "trying the sensors" + suffix
        bad = [f"{s.cfg.name} {s.health_state}" for s in self.sensors if s.state != "ok"]
        if bad:
            return "degraded", ", ".join(bad) + suffix
        return "ok", f"{len(self.sensors)} sensors ok" + suffix

    # ---------------------------------------------------------------------------------------------- the loop

    def step(self) -> None:
        """One pass of the loop; blocks in `server.poll` for the idle time at the end."""
        began = self.clock()
        if self.config is not None:
            self._ensure_bus(began)
            if self.bus_open:
                for sensor in self.sensors:
                    if sensor.state in ("ok", "stale") and self.clock() >= sensor.next_poll:
                        self._read(sensor)
                        self.pump()  # one read takes 20-60 ms on the bus: answer commands between reads (contract 6: 200 ms)
                self._update_states(self.clock())
                self._attempts()
        now = self.clock()
        if now >= self.next_obstacles and self.config is not None:
            self._publish_obstacles(now)
            self.next_obstacles = now + 1.0 / self.config.obstacles_hz
        self._publish_periodic(now)
        worked_ms = (self.clock() - began) * 1000.0
        self._loop_ms_sum += worked_ms
        self._loop_ms_max = max(self._loop_ms_max, worked_ms)
        self._loop_count += 1
        self._idle(self.clock())

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.step()

    def pump(self) -> None:
        """Called from inside the sensor driver during an init (main thread): keep the command channel and health alive."""
        self._publish_periodic(self.clock())
        if self.server is not None:
            self.server.poll(0)

    def _idle(self, now: float) -> None:
        due = [self.next_health]
        if self.config is not None:
            due.append(self.next_obstacles)
            if self.bus_open:
                due.extend(s.next_poll for s in self.sensors if s.state in ("ok", "stale"))
                due.extend(s.next_attempt for s in self.sensors if s.state in ("pending", "missing", "error"))
            else:
                due.append(self.next_bus_attempt)
        wait_ms = max(0, min(MAX_WAIT_MS, math.ceil((min(due) - now) * 1000)))
        if self.server is not None:
            self.server.poll(wait_ms)
        else:
            time.sleep(wait_ms / 1000.0)

    # ---------------------------------------------------------------------------------------------- I2C bus

    def _ensure_bus(self, now: float) -> None:
        if self.bus_open or now < self.next_bus_attempt:
            return
        try:
            self.backend.open_bus()
        except (OSError, ImportError) as exc:  # no device node, no permission, or smbus2 missing: error state, retried
            if self.bus_error is None:
                log.error("cannot open the I2C bus %d: %s (retrying every %g s)", self.config.i2c_bus, exc, self.config.retry_s)
            self.bus_error = str(exc)
            self.next_bus_attempt = now + self.config.retry_s
            return
        if self.bus_error is not None:
            log.info("I2C bus %d is back", self.config.i2c_bus)
        self.bus_error = None
        self.bus_open = True
        for sensor in self.sensors:
            sensor.next_attempt = 0.0

    # ---------------------------------------------------------------------------------------------- reading

    def _read(self, sensor: _Sensor) -> None:
        try:
            result = sensor.handle.poll()
        except SensorError as exc:
            self._fail(sensor, f"read failed: {exc}")
            return
        except Exception as exc:  # noqa: BLE001 - a bug or a driver surprise must cost one sensor, not the service
            log.exception("sensor %s: unexpected error while reading", sensor.cfg.name)
            self._fail(sensor, f"unexpected error: {exc!r}")
            return
        now = self.clock()
        if result is None:
            sensor.next_poll = now + POLL_RETRY_S
            return
        if sensor.state != "ok":
            log.info("sensor %s: data again", sensor.cfg.name)
        sensor.state = "ok"
        sensor.detail = ""
        sensor.last_frame_t = now
        sensor.last_data = result
        sensor.points_stale = True
        sensor.times.append(now)
        sensor.next_poll = now + FRAME_CHECK_FRACTION / sensor.cfg.hz
        self.publisher.publish(f"{NAME}.frame", self._frame_payload(sensor, result))

    def _frame_payload(self, sensor: _Sensor, result: tuple[list[int], list[int]]) -> dict[str, Any]:
        c = sensor.cfg
        return {
            "v": bus.CONTRACT_VERSION,
            "ts_ms": bus.now_ms(),
            "sensor": c.index,
            "channel": c.channel,
            "yaw_deg": c.yaw_deg,
            "res": c.res,
            "distance_mm": result[0],
            "status": result[1],
            "pose": {"pos_m": list(c.pos_m), "yaw_deg": c.yaw_deg, "pitch_deg": c.pitch_deg, "roll_deg": c.roll_deg},
            "fov_deg": list(c.fov_deg),
            "max_range_m": c.max_range_m,
            "min_range_m": c.min_range_m,
            "name": c.name,
        }

    def _fail(self, sensor: _Sensor, why: str) -> None:
        log.warning("sensor %s: %s (retry in %g s)", sensor.cfg.name, why, self.config.retry_s)
        self._release(sensor)
        sensor.state = "error"
        sensor.detail = why
        sensor.next_attempt = self.clock() + self.config.retry_s
        sensor.points_stale = True

    def _release(self, sensor: _Sensor) -> None:
        if sensor.handle is not None:
            try:
                sensor.handle.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("sensor %s: stop failed: %s", sensor.cfg.name, exc)
            sensor.handle = None

    def _update_states(self, now: float) -> None:
        for sensor in self.sensors:
            if sensor.state == "ok" and now - (sensor.last_frame_t or now) > sensor.stale_after_s():
                sensor.state = "stale"
                log.warning("sensor %s: stale (no frame for %.1f s)", sensor.cfg.name, now - sensor.last_frame_t)
            elif sensor.state == "stale" and now - (sensor.last_frame_t or now) > STALE_TO_ERROR_S:
                self._fail(sensor, f"no data for {now - sensor.last_frame_t:.0f} s")

    # ---------------------------------------------------------------------------------------------- probing and init

    def _attempts(self) -> None:
        """Probe the sensors that are due; at most one full init per pass (an init takes seconds)."""
        for sensor in self.sensors:
            if sensor.state in ("pending", "missing", "error") and self.clock() >= sensor.next_attempt:
                if self._attempt(sensor):
                    return

    def _attempt(self, sensor: _Sensor) -> bool:
        """Probe, and init when something answers. Returns True when an init ran."""
        c = sensor.cfg
        previous = sensor.state
        if not self.backend.probe(c.channel):
            if previous != "missing":
                log.warning("sensor %s: nothing answers at 0x29 on channel %d (probing every %g s)", c.name, c.channel, self.config.retry_s)
            sensor.state = "missing"
            sensor.detail = f"no ACK at 0x29 on channel {c.channel}"
            sensor.next_attempt = self.clock() + self.config.retry_s
            sensor.points_stale = True
            return False
        log.info("sensor %s: ACK on channel %d, initialising (%dx%d at %d Hz)", c.name, c.channel, c.res, c.res, c.hz)
        self.working_on = c.name
        started = self.clock()
        try:
            handle = self.backend.open(c)
        except Exception as exc:  # noqa: BLE001 - SensorError, or a driver surprise: one sensor fails, the service lives on
            if not isinstance(exc, SensorError):
                log.exception("sensor %s: unexpected error during init", c.name)
            sensor.init_s = self.clock() - started
            self.working_on = None
            sensor.state = "error"
            sensor.detail = str(exc) if isinstance(exc, SensorError) else f"unexpected error: {exc!r}"
            sensor.next_attempt = self.clock() + self.config.retry_s
            log.warning("sensor %s: %s after %.1f s (retry in %g s)", c.name, exc, sensor.init_s, self.config.retry_s)
            return True
        self.working_on = None
        sensor.init_s = self.clock() - started
        sensor.handle = handle
        sensor.state = "ok"
        sensor.detail = ""
        sensor.last_frame_t = self.clock()
        sensor.times.clear()
        sensor.next_poll = 0.0
        log.info("sensor %s: ranging after %.1f s", c.name, sensor.init_s)
        return True

    # ---------------------------------------------------------------------------------------------- topics

    def _points(self, sensor: _Sensor) -> list[geometry.Vec]:
        if sensor.points_stale:
            c = sensor.cfg
            if sensor.last_data is None:
                sensor.points = []
            else:
                sensor.points = sensor.model.points(sensor.last_data[0], sensor.last_data[1], c.min_range_m, c.max_range_m)
            sensor.points_stale = False
        return sensor.points

    def obstacles_payload(self) -> dict[str, Any]:
        """`tof.obstacles` (contract §5, §5.1): sectors of the horizontal sensors, up/down distances of the others."""
        band = self.config.obstacle_band_m
        sectors: list[dict[str, Any]] = []
        up: float | None = None
        down: float | None = None
        horizontal_ranges: list[SensorConfig] = []
        for sensor in self.sensors:
            c = sensor.cfg
            usable = sensor.state == "ok"
            points = self._points(sensor) if usable else []
            if geometry.is_horizontal(c.pitch_deg):
                horizontal_ranges.append(c)
                min_m = geometry.sector_min_m(points, band) if usable else None
                sectors.append(
                    {
                        "sensor": c.index,
                        "yaw_deg": c.yaw_deg,
                        "width_deg": geometry.horizontal_width_deg(c.roll_deg, c.fov_deg),
                        "min_m": None if min_m is None else round(min_m, 3),
                        "valid": min_m is not None,
                        "max_m": c.max_range_m,
                    }
                )
            else:
                kind = geometry.vertical_kind(c.pitch_deg)
                value = geometry.vertical_min_m(points, kind) if usable else None
                if value is not None:
                    if kind == "up":
                        up = value if up is None else min(up, value)
                    else:
                        down = value if down is None else min(down, value)
        return {
            "v": bus.CONTRACT_VERSION,
            "ts_ms": bus.now_ms(),
            "sectors": sectors,
            "min_range_m": max((c.min_range_m for c in horizontal_ranges), default=None),
            "max_range_m": min((c.max_range_m for c in horizontal_ranges), default=None),
            "band_m": band,
            "up_min_m": None if up is None else round(up, 3),
            "down_min_m": None if down is None else round(down, 3),
        }

    def _publish_obstacles(self, now: float) -> None:
        self.publisher.publish(f"{NAME}.obstacles", self.obstacles_payload())

    def health_payload(self, now: float) -> dict[str, Any]:
        entries = []
        for sensor in self.sensors:
            c = sensor.cfg
            entry = {
                "sensor": c.index,
                "channel": c.channel,
                "yaw_deg": c.yaw_deg,
                "state": sensor.health_state,
                "rate_hz": round(sensor.rate_hz(now), 1) if sensor.state in ("ok", "stale") else 0.0,
                "res": c.res,
                "hz": c.hz,
                "name": c.name,
            }
            if sensor.init_s is not None:
                entry["init_s"] = round(sensor.init_s, 2)
            if sensor.detail:
                entry["detail"] = sensor.detail
            entries.append(entry)
        payload: dict[str, Any] = {"v": bus.CONTRACT_VERSION, "ts_ms": bus.now_ms(), "sensors": entries}
        if self._loop_count:
            payload["loop_ms_avg"] = round(self._loop_ms_sum / self._loop_count, 2)
            payload["loop_ms_max"] = round(self._loop_ms_max, 1)
        return payload

    def _publish_periodic(self, now: float) -> None:
        if now < self.next_health:
            return
        self.next_health = now + HEALTH_INTERVAL_S
        self.publisher.publish(f"{NAME}.health", self.health_payload(now))
        state, detail = self.overall()
        self.seq += 1
        self.publisher.publish(f"{NAME}.service", runtime.service_payload(now - self.started, self.seq, state, detail))
        self._loop_ms_sum = self._loop_ms_max = 0.0
        self._loop_count = 0

    # ---------------------------------------------------------------------------------------------- shutdown

    def shutdown(self) -> None:
        for sensor in self.sensors:
            self._release(sensor)
        if self.bus_open:
            self.backend.mux_off()
            self.backend.close_bus()
            self.bus_open = False


# ---------------------------------------------------------------------------------------------- entry point


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m swarm.tof", description="swarm-tof: the ToF sensor array service")
    parser.add_argument("--config", default=None, help=f"config file (default: $TOF_CONFIG or {tof_config.DEFAULT_PATH})")
    args = parser.parse_args(argv)

    runtime.setup_logging(NAME)
    path = args.config or tof_config.default_path()
    config: TofConfig | None = None
    problems: list[str] = []
    try:
        config = tof_config.load(path)
    except tof_config.ConfigError as exc:
        problems = exc.problems

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    try:
        publisher = bus.Publisher(NAME)
    except Exception as exc:  # no /run/swarm or no permission: nothing useful can run without the bus
        log.error("cannot bind the bus %s: %s", NAME, exc)
        return 1
    service = TofService(config, problems, None, publisher)
    backend = Vl53Backend(config, pump=service.pump) if config is not None else None
    service.backend = backend
    try:
        service.server = bus.CommandServer(NAME, {}, service=NAME, version=VERSION, snapshot=publisher.snapshot, log=log)
    except Exception as exc:
        log.error("command channel %s not available (%s); publishing only", NAME, exc)

    if config is not None:
        log.info(
            "started drone=%s config=%s sensors=%d enabled=%d bus=%d mux=0x%02x",
            env_config.get("DRONE_ID", "unknown"), path, len(config.sensors), len(config.enabled_sensors), config.i2c_bus, config.mux_addr,
        )  # fmt: skip
    else:
        log.info("started in error state (bad config %s)", path)
    try:
        service.run(stop)
    finally:
        log.info("stopping")
        service.shutdown()
        if service.server is not None:
            service.server.close()
        publisher.close()
    return 0
