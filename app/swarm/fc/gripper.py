"""The gripper command (D4, contract §4.2 `gripper`): MAV_CMD_DO_GRIPPER (211) to the FC and the wait for its COMMAND_ACK.

Isolated on purpose: if the servo moves from the FC to the Pi, only this module changes, not the bus command. It never blocks: a
request is stored with its deadline and answered later (`reply` / `reply_error` are `CommandServer`'s, set with `attach`; they are
thread-safe). One gripper command at a time. The service feeds it every COMMAND_ACK 211 (`on_ack`) and calls `poll` every tick.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from swarm.bus import Rejected

MAV_RESULT = {0: "ACCEPTED", 1: "TEMPORARILY_REJECTED", 2: "DENIED", 3: "UNSUPPORTED", 4: "FAILED", 5: "IN_PROGRESS", 6: "CANCELLED"}
RESULT_ACCEPTED = 0
RESULT_IN_PROGRESS = 5
ACTIONS = ("open", "close")


class Gripper:
    def __init__(self, ack_timeout_s: float, clock: Callable[[], float] = time.monotonic, log: logging.Logger | None = None) -> None:
        self.ack_timeout_s = ack_timeout_s
        self._clock = clock
        self.log = log or logging.getLogger("swarm.fc")
        self._req: Any = None
        self._action = ""
        self._deadline = 0.0
        self._reply: Callable[..., None] = lambda req, result: None
        self._reply_error: Callable[..., None] = lambda req, code, msg, **details: None

    def attach(self, reply: Callable[..., None], reply_error: Callable[..., None]) -> None:
        """The deferred-reply callbacks (`CommandServer.reply`, `CommandServer.reply_error`)."""
        self._reply, self._reply_error = reply, reply_error

    @property
    def pending(self) -> bool:
        return self._req is not None

    def begin(self, req: Any, action: str, send: Callable[[str], None]) -> None:
        """Send the command and start waiting. `Rejected` while another one waits."""
        if self._req is not None:
            raise Rejected(msg="gripper busy")
        send(action)
        self._req, self._action, self._deadline = req, action, self._clock() + self.ack_timeout_s

    def on_ack(self, result: int) -> None:
        """A COMMAND_ACK for command 211."""
        if self._req is None:
            return
        name = MAV_RESULT.get(result, f"RESULT_{result}")
        if result == RESULT_IN_PROGRESS:
            return
        req, action = self._finish()
        if result == RESULT_ACCEPTED:
            self.log.info("gripper %s: %s", action, name)
            self._reply(req, {"action": action})
        else:
            self.log.warning("gripper %s: %s", action, name)
            self._reply_error(req, "rejected", name)

    def poll(self, connected: bool) -> None:
        """Every tick: the deadline, and the FC going away while we wait."""
        if self._req is None:
            return
        if not connected:
            req, action = self._finish()
            self.log.warning("gripper %s: the FC was lost while waiting", action)
            self._reply_error(req, "fc_unavailable", "FC lost while waiting for the gripper")
        elif self._clock() >= self._deadline:
            req, action = self._finish()
            self.log.warning("gripper %s: no COMMAND_ACK within %g s", action, self.ack_timeout_s)
            self._reply_error(req, "rejected", "no ack")

    def _finish(self) -> tuple[Any, str]:
        req, action = self._req, self._action
        self._req, self._action = None, ""
        return req, action
