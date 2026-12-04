"""rfkill adapter for the wlan radio: `state()`, `block()`, `unblock()`.

Mechanism (decision for M7, verified on the drone in stage 2):
- state is read from sysfs (/sys/class/rfkill/rfkill*/{type,soft}); that needs no privilege;
- block/unblock run the `rfkill` binary (`rfkill block wifi`). The unit's ExecStartPre/ExecStopPost call the same binary,
  so there is exactly one mechanism to reason about, and it only needs to be spawned on a transition, not on every tick.
Only the wlan type is ever touched (never bluetooth).
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swarm.wifi_guard.logic import BLOCKED, RFKILL_UNKNOWN, UNBLOCKED

SYSFS_RFKILL = "/sys/class/rfkill"
SYSFS_WLAN_TYPE = "wlan"


class RfkillError(Exception):
    pass


class Rfkill:
    def __init__(self, binary: str = "/usr/sbin/rfkill", rfkill_type: str = "wifi", sysfs: str = SYSFS_RFKILL,
                 run: Callable[..., Any] = subprocess.run, timeout_s: float = 5.0) -> None:
        self.binary = binary
        self.rfkill_type = rfkill_type
        self.sysfs = Path(sysfs)
        self._run = run
        self.timeout_s = timeout_s

    def state(self) -> str:
        """'blocked' if any wlan device is soft-blocked, 'unblocked' if wlan devices exist and none is, else 'unknown'."""
        found = False
        for device in sorted(self.sysfs.glob("rfkill*")):
            try:
                if (device / "type").read_text().strip() != SYSFS_WLAN_TYPE:
                    continue
                soft = (device / "soft").read_text().strip()
            except OSError:
                continue
            found = True
            if soft == "1":
                return BLOCKED
        return UNBLOCKED if found else RFKILL_UNKNOWN

    def block(self) -> None:
        self._call("block")

    def unblock(self) -> None:
        self._call("unblock")

    def _call(self, verb: str) -> None:
        argv = [self.binary, verb, self.rfkill_type]
        try:
            result = self._run(argv, check=False, capture_output=True, text=True, timeout=self.timeout_s)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RfkillError(f"{' '.join(argv)}: {exc}") from exc
        if result.returncode != 0:
            raise RfkillError(f"{' '.join(argv)} exited {result.returncode}: {(result.stderr or '').strip()}")
