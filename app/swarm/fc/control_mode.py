"""The control mode of the drone (D5): one line, `pilot` or `follower`, in a root-owned file that `swarm-control` writes.

`swarm-fc` re-reads the file while it runs, never restarting: a restart would drop the lease and stop the setpoint stream. The mode is
only reported in `fc.status` (contract v1, §4.2 rule 1); nothing acts on it. A missing, unreadable or invalid file means `pilot`
(the pilot keeps authority) with a problem text; the service never refuses to start over it.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from swarm.fc.settings import CONTROL_MODES

DEFAULT_MODE = "pilot"
CHECK_PERIOD_S = 1.0             # the file is looked at (stat) at most this often


def read_mode(path: str | os.PathLike[str]) -> tuple[str, str | None]:
    """(mode, problem). The mode is `pilot` whenever the file cannot be used, and `problem` says why."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return DEFAULT_MODE, f"{path} is missing"
    except (OSError, UnicodeDecodeError) as exc:
        return DEFAULT_MODE, f"{path} is not readable ({exc.__class__.__name__})"
    value = text.strip()
    if value in CONTROL_MODES:
        return value, None
    shown = value[:20] + ("..." if len(value) > 20 else "")
    return DEFAULT_MODE, f"{path} holds {shown!r}, expected one of {', '.join(CONTROL_MODES)}"


class ModeWatcher:
    """Looks at the mode file at most once per `period_s` (stat: inode, mtime, size) and reads it only when that changed."""

    def __init__(self, path: str, clock: Callable[[], float], period_s: float = CHECK_PERIOD_S) -> None:
        self.path = path
        self.period_s = period_s
        self._clock = clock
        self._signature = self._stat()
        self.mode, self.problem = read_mode(path)
        self._next_check = clock() + period_s

    def _stat(self) -> tuple[int, int, int] | None:
        try:
            info = os.stat(self.path)
        except OSError:
            return None
        return info.st_ino, info.st_mtime_ns, info.st_size

    def poll(self, now: float | None = None) -> str | None:
        """The new mode when the effective mode changed since the last call, else None. Does nothing between two check periods."""
        now = self._clock() if now is None else now
        if now < self._next_check:
            return None
        self._next_check = now + self.period_s
        signature = self._stat()
        if signature == self._signature:
            return None
        self._signature = signature
        previous = self.mode
        self.mode, self.problem = read_mode(self.path)
        return self.mode if self.mode != previous else None
