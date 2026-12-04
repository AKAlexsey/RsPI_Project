"""Errors of fc-params. `code` is the exit status of the command (see swarm.fcparams.cli)."""

from __future__ import annotations

from typing import Any


class ToolError(Exception):
    code = 2
    reason = "error"

    def __init__(self, message: str, reason: str | None = None, **extra: Any) -> None:
        super().__init__(message)
        if reason is not None:
            self.reason = reason
        self.extra: dict[str, Any] = extra


class FcError(ToolError):
    """The FC did not do what was asked (exit 2): unreachable, timeout, read-back mismatch, backup failed."""

    code = 2


class Unreachable(FcError):
    reason = "unreachable"


class Timeout(FcError):
    reason = "timeout"


class ReadbackMismatch(FcError):
    reason = "readback_mismatch"


class Refused(ToolError):
    """Nothing was (or no more is) written, on purpose (exit 4): armed, stale heartbeat, unknown name, invalid value."""

    code = 4
    reason = "refused"


class UsageError(ToolError):
    """Bad command line, an unreadable or malformed WANTED file, invalid settings (exit 2)."""

    code = 2
    reason = "usage"
