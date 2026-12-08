"""The bus command handlers of swarm-fc (D4, contract §4.2): the lease, `set_velocity`, `set_altitude`, `hold`, `gripper`.

`Commands(service)` needs no socket: each handler is `fn(Request) -> dict` (or `DEFERRED` for the gripper), so the tests call them
directly. Check order, one error per step:

* `set_velocity`, `set_altitude`: `bad_arg` -> `lease_required` / `lease_held` (a good token renews) -> `fc_unavailable` ->
  `not_guided` ("FC mode is <MODE>") -> `not_armed` -> (`set_altitude` only) `rejected` "no altitude estimate".
  `not_guided` and `not_armed` never touch the lease (rule 3).
* `hold`: lease -> `fc_unavailable`; any mode, a no-op for the FC outside GUIDED + armed.
* `gripper`: `bad_arg` -> lease -> `fc_unavailable` -> `rejected` "gripper busy" -> DO_GRIPPER sent, reply deferred.
* `acquire`, `renew`, `release` work while the FC is disconnected (a short dropout must not cost the lease).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from swarm import bus
from swarm.bus import BadArg, FcUnavailable, NotArmed, NotGuided, Rejected, Request
from swarm.fc import gripper as gripper_module
from swarm.fc import safety
from swarm.fc.setpoint import GUIDED, FcState


class Commands:
    def __init__(self, service: Any) -> None:
        self.service = service
        self.limits = safety.Limits.from_settings(service.st)

    def handlers(self) -> dict[str, Callable[[Request], Any]]:
        return {
            "acquire": self.acquire, "renew": self.renew, "release": self.release, "set_velocity": self.set_velocity,
            "set_altitude": self.set_altitude, "hold": self.hold, "gripper": self.gripper,
        }

    def attach(self, server: Any) -> None:
        """Let the gripper answer its deferred requests through the command server."""
        self.service.gripper.attach(server.reply, server.reply_error)

    # ---- the lease -------------------------------------------------------------------------------------------------

    def acquire(self, req: Request) -> dict[str, Any]:
        return self.service.acquire_lease(req.args.get("client", req.client), req.args.get("ttl_s"))

    def renew(self, req: Request) -> dict[str, Any]:
        return self.service.lease.renew(req.lease)

    def release(self, req: Request) -> dict[str, Any]:
        self.service.lease.release(req.lease)
        return {}

    # ---- movement --------------------------------------------------------------------------------------------------

    def _fc(self, now: float) -> FcState:
        state = self.service.fc_state(now)
        if not state.connected:
            raise FcUnavailable(msg="no FC heartbeat")
        return state

    def _gates(self, req: Request, now: float) -> FcState:
        self.service.lease.check(req.lease)
        state = self._fc(now)
        if state.mode != GUIDED:
            raise NotGuided(msg=f"FC mode is {state.mode}")
        if not state.armed:
            raise NotArmed(msg="the FC is disarmed")
        return state

    def set_velocity(self, req: Request) -> dict[str, Any]:
        now = self.service.clock()
        applied, clamped = safety.velocity(req.args, self.limits, self.service.altitude_m(now))
        self._gates(req, now)
        self.service.note_clamp(req.cmd, clamped)
        self.service.stream.set_velocity(applied, now)
        return {"applied": applied, "clamped": clamped}

    def set_altitude(self, req: Request) -> dict[str, Any]:
        now = self.service.clock()
        applied, clamped = safety.altitude(req.args, self.limits)
        state = self._gates(req, now)
        if state.alt_m is None:
            raise Rejected(msg="no altitude estimate")
        self.service.note_clamp(req.cmd, clamped)
        self.service.stream.set_altitude(applied, now)
        return {"applied": applied, "clamped": clamped}

    def hold(self, req: Request) -> dict[str, Any]:
        now = self.service.clock()
        self.service.lease.check(req.lease)
        self._fc(now)
        self.service.stream.hold(now)
        return {}

    # ---- the gripper -----------------------------------------------------------------------------------------------

    def gripper(self, req: Request) -> object:
        action = req.args.get("action")
        if action not in gripper_module.ACTIONS:
            raise BadArg(msg="action must be 'open' or 'close'")
        self.service.lease.check(req.lease)
        self._fc(self.service.clock())
        self.service.gripper.begin(req, action, self.service.link_send_gripper)
        return bus.DEFERRED
