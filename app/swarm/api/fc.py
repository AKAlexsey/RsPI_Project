"""`drone.fc`: the flight controller's telemetry and the control lease (contract §4, §10).

Reads (typed values, or None until the first message; each has `.age_s` and `.stale`)::

    drone.fc.status           FcStatus     mode, armed, guided, control_mode, lease, limits
    drone.fc.attitude         Attitude     roll / pitch / yaw (deg)
    drone.fc.position         Position     local NED position and velocity, `alt_m`, `valid`
    drone.fc.lidar_altitude   LidarAltitude
    drone.fc.flow             Flow
    drone.fc.battery          Battery
    drone.fc.gps              Gps
    drone.fc.events           tuple of the recent FcEvent (newest last, at most 50; a first one with from_snapshot=True was seeded at start-up)

Control (the only way to move the drone)::

    with drone.fc.control(ttl_s=1.0) as ctl:
        ctl.set_velocity(forward=0.3, right=0, up=0, yaw_rate=0)     # -> Applied(applied=..., clamped=bool)
        ctl.set_altitude(1.0)
        ctl.hold()
        ctl.gripper("open")

**The setpoint rule.** The API never repeats a setpoint. `set_velocity` and `set_altitude` act for `setpoint_timeout_s`
(0.5 s by default) inside `swarm-fc`; when the program stops sending, `swarm-fc` makes the drone hold. That is intended:
a program that hangs or crashes stops the drone. A program that wants to keep moving calls `set_velocity` in its loop.

**The lease.** `control()` takes the lease on enter (`LeaseHeld` if another client has it) and a background thread
renews it every `ttl_s / 3`. The lease is released on exit, also after an exception or Ctrl-C (best effort, short timeout);
`swarm-fc` then holds. If a renew fails (`lease_required`, a timeout), the `Control` is marked lost: `ctl.lost` is True and
every later call raises `LeaseRequired` without sending anything. A lost lease is never silently taken again: leave the
`with` block and enter a new one on purpose.

There is no arm, disarm or mode call: the pilot does that on the transmitter (contract §4.2 rule 1). While the FC isn't in
GUIDED, movement commands raise `NotGuided`; while disarmed, `NotArmed`. A speed above the limits is clamped by the service
(`Applied.clamped` is True), not refused.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from swarm import bus
from swarm.api import types

if TYPE_CHECKING:
    from swarm.api.core import Drone

log = logging.getLogger("swarm.api.fc")

GRIPPER_TIMEOUT_S = 3.0  # contract §6: a gripper command replies when done, at most about 2 s
RELEASE_TIMEOUT_S = 0.5  # best effort on exit: the lease expires by itself anyway
RENEW_DIVISOR = 3  # renew every ttl_s / 3


@dataclass(frozen=True)
class Applied:
    """The reply of `set_velocity` / `set_altitude`: what `swarm-fc` applied after its clamps."""

    applied: dict[str, Any]
    clamped: bool


class FcNamespace:
    def __init__(self, drone: Drone) -> None:
        self._drone = drone

    def _typed(self, topic: str, cls: type[types.Value]) -> Any:
        value = self._drone.value(topic)
        return value if isinstance(value, cls) else None

    @property
    def status(self) -> types.FcStatus | None:
        return self._typed("fc.status", types.FcStatus)

    @property
    def attitude(self) -> types.Attitude | None:
        return self._typed("fc.attitude", types.Attitude)

    @property
    def position(self) -> types.Position | None:
        return self._typed("fc.local_position", types.Position)

    @property
    def lidar_altitude(self) -> types.LidarAltitude | None:
        return self._typed("fc.lidar_altitude", types.LidarAltitude)

    @property
    def flow(self) -> types.Flow | None:
        return self._typed("fc.flow", types.Flow)

    @property
    def battery(self) -> types.Battery | None:
        return self._typed("fc.battery", types.Battery)

    @property
    def gps(self) -> types.Gps | None:
        return self._typed("fc.gps", types.Gps)

    @property
    def events(self) -> tuple[types.FcEvent, ...]:
        """The recent `fc.event` messages, newest last (a copy: at most 50 are kept).

        The first entry may be the last event the service had when this program started (`from_snapshot` True), so a
        program that starts after "PreArm: ..." still sees it; judge its age with `age_s`. Callbacks stay live-only:
        the seed is never delivered to one. A live event with the same `ts_ms` and text is not added twice.
        """
        return self._drone._events_snapshot()

    def control(self, ttl_s: float = 1.0) -> Control:
        """A context manager that holds the control lease (see the module docstring). `ttl_s` is 0.2-2.0 (contract §4.2)."""
        return Control(self._drone, ttl_s)


def _finite(name: str, value: float) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise bus.BadArg("bad_arg", f"{name} must be a finite number, got {value!r}")
    return number


class Control:
    """The control lease of one program. Use it as `with drone.fc.control() as ctl:`; see the module docstring for the rules."""

    def __init__(self, drone: Drone, ttl_s: float = 1.0) -> None:
        self._drone = drone
        self._requested_ttl_s = ttl_s
        self.ttl_s = ttl_s
        self._token: str | None = None
        self._lost_reason: str | None = None
        self._released = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._renew_client: bus.CommandClient | None = None

    # ------------------------------------------------------------------------------------------------ state

    @property
    def lost(self) -> bool:
        """True once a renew failed or the service said `lease_required`. Every later call raises `LeaseRequired`."""
        return self._lost_reason is not None

    @property
    def lost_reason(self) -> str | None:
        return self._lost_reason

    @property
    def active(self) -> bool:
        """True between a successful enter and the exit, while the lease is not lost."""
        return self._token is not None and not self._released and not self.lost

    def _mark_lost(self, reason: str) -> None:
        with self._lock:
            if self._lost_reason is None:
                self._lost_reason = reason
                log.warning("control lease lost: %s; the program must leave the `with` block", reason)

    # ------------------------------------------------------------------------------------------------ lifecycle

    def __enter__(self) -> Control:
        if self._token is not None or self._released:
            raise RuntimeError("a Control can be entered only once; call drone.fc.control() again")
        reply = self._drone.command("fc", "acquire", {"client": self._drone.client, "ttl_s": self._requested_ttl_s})
        token = reply.get("lease")
        if not isinstance(token, str) or not token:
            raise bus.Internal("internal", "acquire reply has no lease token")
        ttl = reply.get("ttl_s")
        self.ttl_s = float(ttl) if isinstance(ttl, int | float) and not isinstance(ttl, bool) and ttl > 0 else self._requested_ttl_s
        self._token = token
        try:
            self._renew_client = self._drone._new_command_client("fc")
            self._thread = threading.Thread(target=self._renew_loop, name="swarm-api-renew", daemon=True)
            self._thread.start()
            self._drone._register_control(self)
        except BaseException:
            self.release()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()

    def release(self) -> None:
        """Stop renewing and release the lease (best effort). Idempotent; also what leaving the `with` block does."""
        with self._lock:
            if self._released or self._token is None:
                return
            self._released = True
            token = self._token
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.ttl_s + 1.0)  # a renew in flight ends within its own timeout (<= ttl_s)
        if self._renew_client is not None:
            self._renew_client.close()
        try:
            self._drone.command("fc", "release", lease=token, timeout_s=RELEASE_TIMEOUT_S)
        except bus.CommandError as exc:  # a timeout, an expired lease or a service that is gone: the lease ends by itself
            log.debug("release: %s", exc)
        finally:
            self._drone._unregister_control(self)

    def _renew_loop(self) -> None:
        interval = self.ttl_s / RENEW_DIVISOR
        timeout = min(1.0, self.ttl_s)
        while not self._stop.wait(interval):
            try:
                assert self._renew_client is not None
                self._renew_client.call("renew", lease=self._token, timeout_s=timeout)
            except bus.CommandError as exc:  # lease_required, a timeout, fc_unavailable, ...
                self._mark_lost(f"renew failed: {exc}")
                return
            except Exception as exc:  # noqa: BLE001 - never let the thread die silently while the program thinks it holds the lease
                self._mark_lost(f"renew failed unexpectedly: {exc!r}")
                return

    # ------------------------------------------------------------------------------------------------ commands

    def _call(self, cmd: str, args: dict[str, Any] | None = None, timeout_s: float | None = None) -> dict[str, Any]:
        with self._lock:
            token, released, lost = self._token, self._released, self._lost_reason
        if token is None:
            raise bus.LeaseRequired("lease_required", "no lease: use `with drone.fc.control() as ctl:`")
        if released:
            raise bus.LeaseRequired("lease_required", "the lease was released")
        if lost is not None:
            raise bus.LeaseRequired("lease_required", f"the lease was lost: {lost}")  # nothing is sent
        try:
            return self._drone.command("fc", cmd, args, lease=token, timeout_s=timeout_s)
        except bus.LeaseRequired as exc:
            self._mark_lost(f"the service answered lease_required to {cmd}: {exc.msg}")
            raise

    @staticmethod
    def _applied(result: dict[str, Any]) -> Applied:
        applied = result.get("applied")
        return Applied(applied=dict(applied) if isinstance(applied, dict) else {}, clamped=bool(result.get("clamped", False)))

    def set_velocity(self, forward: float, right: float, up: float, yaw_rate: float = 0.0) -> Applied:
        """Body-frame velocity in m/s (`forward`, `right`, `up`) and `yaw_rate` in deg/s (positive = clockwise).

        Valid for the service's setpoint timeout only: repeat it, or the drone holds (see the module docstring).
        """
        args = {
            "forward": _finite("forward", forward), "right": _finite("right", right),
            "up": _finite("up", up), "yaw_rate": _finite("yaw_rate", yaw_rate),
        }  # fmt: skip
        return self._applied(self._call("set_velocity", args))

    def set_altitude(self, alt_m: float, climb_mps: float | None = None) -> Applied:
        """Climb or descend to `alt_m` metres above the EKF origin; the vertical axis follows it until the next `up` or `hold`."""
        args: dict[str, Any] = {"alt_m": _finite("alt_m", alt_m)}
        if climb_mps is not None:
            args["climb_mps"] = _finite("climb_mps", climb_mps)
        return self._applied(self._call("set_altitude", args))

    def hold(self) -> None:
        """Zero velocity, keep the altitude (accepted in any mode; a no-op outside GUIDED)."""
        self._call("hold")

    def gripper(self, action: str) -> str:
        """`"open"` or `"close"` the gripper (any FC mode; bench tests need the propellers off). Waits up to 3 s."""
        if action not in ("open", "close"):
            raise bus.BadArg("bad_arg", f"action must be 'open' or 'close', got {action!r}")
        result = self._call("gripper", {"action": action}, timeout_s=GRIPPER_TIMEOUT_S)
        return str(result.get("action", action))
