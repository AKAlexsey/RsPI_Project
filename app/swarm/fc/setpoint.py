"""The setpoint stream to the FC (D4, contract §4.2 rules 2-5; task decisions 1, 2, 8, 9, 10).

A plain state machine: the clock is passed in, the setpoints go out through a `send(forward, right, up, yaw_rate_dps)` callback, and
it knows nothing about MAVLink or the lease. The service gives it the FC state every tick; the command layer (D4 Pass C) sets targets.

* **Gate:** something is sent only while the FC is connected, in mode `GUIDED` (exactly that name) and armed. The moment the gate
  closes (mode change, disarm, FC loss) the targets are cleared and nothing is sent, no hold: the FC is no longer in GUIDED. The lease
  is not this module's business (rule 3).
* **Targets:** a velocity target (forward, right, up, yaw_rate) and an altitude target (alt_m, climb_mps), each with its own refresh
  time and each alive for `timeout_s`. Horizontal = the velocity target while fresh, else 0. Vertical = the altitude controller while
  the altitude target is fresh, else the velocity target's `up` while fresh, else 0. A velocity target with `up != 0` cancels the
  altitude target.
* **Stream:** while something is fresh, one setpoint every 1/`rate_hz`. When nothing is fresh any more: **one** zero setpoint (hold),
  then silence.
* **Ceiling:** on every streamed setpoint a positive vertical speed is cut to 0 at or above `max_alt_m` or without a valid altitude.
  An altitude target without a valid altitude is dropped (vertical 0).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from swarm.fc import altitude

GUIDED = "GUIDED"
SLACK_S = 1e-6                  # float noise of the schedule


@dataclass(frozen=True)
class FcState:
    connected: bool
    mode: str
    armed: bool
    alt_m: float | None = None      # the valid altitude estimate (from a valid LOCAL_POSITION_NED), else None

    @property
    def gate_open(self) -> bool:
        return self.connected and self.armed and self.mode == GUIDED


class Stream:
    def __init__(self, send: Callable[[float, float, float, float], None], *, timeout_s: float, rate_hz: float, kp: float,
                 max_alt_m: float) -> None:
        self._out = send
        self.timeout_s = timeout_s
        self.period_s = 1.0 / rate_hz
        self.kp = kp
        self.max_alt_m = max_alt_m
        self._state = FcState(False, "UNKNOWN", False)
        self._vel: tuple[float, float, float, float] | None = None       # forward, right, up, yaw_rate_dps
        self._vel_at = 0.0
        self._alt: tuple[float, float] | None = None                     # alt_m, climb_mps
        self._alt_at = 0.0
        self._next_at = 0.0

    # ---- inputs ----------------------------------------------------------------------------------------------------

    def observe(self, state: FcState) -> None:
        """Record the FC state; closing the gate clears the targets and sends nothing."""
        self._state = state
        if not state.gate_open:
            self._vel = self._alt = None

    def _active(self, now: float) -> bool:
        return self._fresh(self._vel is not None, self._vel_at, now) or self._fresh(self._alt is not None, self._alt_at, now)

    def _fresh(self, present: bool, at: float, now: float) -> bool:
        return present and now - at < self.timeout_s

    def set_velocity(self, applied: dict[str, Any], now: float) -> None:
        """The clamped `set_velocity` arguments (forward, right, up, yaw_rate). `up != 0` cancels the altitude target."""
        if not self._active(now):
            self._next_at = now
        self._vel = (applied["forward"], applied["right"], applied["up"], applied["yaw_rate"])
        self._vel_at = now
        if applied["up"] != 0:
            self._alt = None

    def set_altitude(self, applied: dict[str, Any], now: float) -> None:
        """The clamped `set_altitude` arguments (alt_m, climb_mps)."""
        if not self._active(now):
            self._next_at = now
        self._alt = (applied["alt_m"], applied["climb_mps"])
        self._alt_at = now

    def hold(self, now: float) -> None:
        """Clear both targets; one zero setpoint when the gate is open."""
        self._vel = self._alt = None
        if self._state.gate_open:
            self._out(0.0, 0.0, 0.0, 0.0)

    def lease_ended(self, now: float) -> None:
        """The lease expired or was released (rule 4): hold once if a stream was running, and clear the targets."""
        if self._vel is not None or self._alt is not None:
            self.hold(now)

    # ---- the loop --------------------------------------------------------------------------------------------------

    def next_due(self, now: float) -> float | None:
        """The clock time of the next thing this stream has to do (a setpoint, or the timeout hold), else None."""
        if not self._state.gate_open:
            return None
        due = [at + self.timeout_s for present, at in ((self._vel is not None, self._vel_at), (self._alt is not None, self._alt_at))
               if present]
        if not due:
            return None
        return min(self._next_at, min(due)) if self._active(now) else min(due)

    def tick(self, now: float, state: FcState) -> None:
        self.observe(state)
        if not state.gate_open:
            return
        had_target = self._vel is not None or self._alt is not None
        vel_ok = self._fresh(self._vel is not None, self._vel_at, now)
        alt_ok = self._fresh(self._alt is not None, self._alt_at, now)
        if alt_ok and state.alt_m is None:               # no altitude estimate: the altitude target is dropped, vertical 0
            alt_ok = False
        if not vel_ok:
            self._vel = None
        if not alt_ok:
            self._alt = None
        if not (vel_ok or alt_ok):
            if had_target:                               # timed out (or lost its altitude): hold once, then silence
                self._out(0.0, 0.0, 0.0, 0.0)
            return
        if now < self._next_at - SLACK_S:
            return
        late = now - self._next_at >= self.period_s     # a long gap (no tick for a while): restart the schedule, do not catch up
        self._next_at = now + self.period_s if late else self._next_at + self.period_s
        forward = right = yaw_rate = up = 0.0
        if vel_ok and self._vel is not None:
            forward, right, up, yaw_rate = self._vel
        if alt_ok and self._alt is not None and state.alt_m is not None:
            up = altitude.climb_rate(self._alt[0], state.alt_m, self.kp, self._alt[1])
        if up > 0 and (state.alt_m is None or state.alt_m >= self.max_alt_m):
            up = 0.0
        self._out(forward, right, up, yaw_rate)
