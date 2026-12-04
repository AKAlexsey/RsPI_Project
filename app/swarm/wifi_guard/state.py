"""Runtime state file /run/swarm-wifi-guard/state.json (a systemd RuntimeDirectory: tmpfs, gone with the service).

Written atomically (temp file + rename), world-readable so `wifi-guard status` works without sudo. Rewritten when the
content changes, or at most once per `min_interval_s` otherwise (the heartbeat age and `updated` change every tick).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

VOLATILE_KEYS = ("heartbeat_age_s", "updated")


class StateWriter:
    def __init__(self, path: str, min_interval_s: float = 1.0, on_error: Callable[[str], None] | None = None) -> None:
        self.path = Path(path)
        self.min_interval_s = min_interval_s
        self._on_error = on_error or (lambda message: None)
        self._last_stable: str | None = None
        self._last_write: float | None = None
        self._failed = False

    def write(self, data: dict[str, Any], now: float) -> bool:
        stable = json.dumps({k: v for k, v in data.items() if k not in VOLATILE_KEYS}, sort_keys=True)
        due = self._last_write is None or now - self._last_write >= self.min_interval_s
        if stable == self._last_stable and not due:
            return False
        try:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
            tmp.chmod(0o644)
            os.replace(tmp, self.path)
        except OSError as exc:
            if not self._failed:  # one line per outage, not one per tick
                self._on_error(f"cannot write {self.path}: {exc}")
            self._failed = True
            return False
        self._failed = False
        self._last_stable, self._last_write = stable, now
        return True
