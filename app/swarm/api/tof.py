"""`drone.tof`: the ToF obstacle picture (contract §5, §5.1, §10).

    drone.tof.obstacles       Obstacles | None   sectors (min_m per horizontal sensor), up_min_m, down_min_m
    drone.tof.health          TofHealth | None   state and rate of every enabled sensor
    drone.tof.frames          {sensor: TofFrame}  the latest raw frame of every sensor
    drone.tof.points          {sensor: [(x, y, z), ...]}  valid zones as body-frame points (forward, right, up; metres)
    drone.tof.on_frame(cb)    cb(TofFrame) for every frame, on the subscriber thread (keep it short; exceptions are logged)

`points` turns a frame into points with `swarm.tof.geometry` and the pose that the frame itself carries (§5.1), exactly
the way `swarm-tof` builds `tof.obstacles`; it never reads `tof.yaml`. A sensor whose latest frame is stale (older than
1 s: the sensor stopped) is left out, so a dead sensor can't leave a phantom obstacle. A frame without `pose`, `fov_deg`
or `max_range_m` can't be turned into points and is left out too.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from swarm.api import types
from swarm.tof import geometry

if TYPE_CHECKING:
    from swarm.api.core import Drone


class TofNamespace:
    def __init__(self, drone: Drone) -> None:
        self._drone = drone

    @property
    def obstacles(self) -> types.Obstacles | None:
        value = self._drone.value("tof.obstacles")
        return value if isinstance(value, types.Obstacles) else None

    @property
    def health(self) -> types.TofHealth | None:
        value = self._drone.value("tof.health")
        return value if isinstance(value, types.TofHealth) else None

    @property
    def frames(self) -> dict[int, types.TofFrame]:
        """The latest frame of every sensor that has sent one (stale ones included: check `.stale`)."""
        return dict(sorted(self._drone._frames_snapshot().items()))

    @property
    def points(self) -> dict[int, list[geometry.Vec]]:
        out: dict[int, list[geometry.Vec]] = {}
        for sensor, frame in sorted(self._drone._frames_snapshot().items()):
            if frame.stale or frame.pose is None or frame.fov_deg is None or frame.max_range_m is None:
                continue
            try:
                out[sensor] = geometry.frame_points(frame.raw)
            except (KeyError, TypeError, ValueError, IndexError):  # a malformed pose: skip this sensor, never raise to the program
                continue
        return out

    def on_frame(self, callback: Callable[[types.TofFrame], None]) -> Callable[[types.TofFrame], None]:
        """Register `callback(frame)` for every `tof.frame`. Runs on the subscriber thread. Returns `callback`."""
        return self._drone.on("tof.frame", callback)
