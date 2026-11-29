"""Find which process / systemd unit holds a character device open.

Scans /proc/<pid>/fd for descriptors that point at the same device node (compared by st_rdev, so symlinks such
as /dev/serial0 -> ttyAMA0 and /dev/fc -> ttyACM0 resolve correctly) and maps the PID to its unit through
/proc/<pid>/cgroup. Scripts call `require_free()` to refuse to start while a swarm service owns the device:

    swarm-comm owns /dev/serial0 - run `swarm-stop` first

A normal user can only inspect its own processes; the swarm services run as swarm_user, so that is enough to see
them. The scan reports how many processes could not be inspected so a "free" answer is never overstated.

CLI: python -m swarm.devices /dev/serial0 /dev/fc /dev/i2c-1   (exit 1 if any device is owned)
"""

from __future__ import annotations

import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

PROC_ROOT = "/proc"
EXIT_DEVICE_BUSY = 3

_UNIT_SUFFIX = re.compile(r"\.(service|scope)$")


@dataclass(frozen=True)
class Owner:
    pid: int
    comm: str
    unit: str | None  # e.g. "swarm-comm.service", "session-3.scope"; None if the cgroup has no unit

    @property
    def is_swarm_service(self) -> bool:
        return bool(self.unit) and self.unit.startswith("swarm-") and self.unit.endswith(".service")

    @property
    def label(self) -> str:
        return self.unit[: -len(".service")] if self.is_swarm_service else (self.unit or f"PID {self.pid}")


@dataclass
class Scan:
    device: str
    resolved: str | None  # real path, None if the device does not exist
    owners: list[Owner] = field(default_factory=list)
    uninspectable: int = 0  # processes whose fd directory we were not allowed to read

    @property
    def exists(self) -> bool:
        return self.resolved is not None


def unit_from_cgroup(text: str) -> str | None:
    """Innermost .service/.scope component of the cgroup v2 path in /proc/<pid>/cgroup."""
    unit = None
    for line in text.splitlines():
        path = line.rsplit(":", 1)[-1]
        for part in path.split("/"):
            if _UNIT_SUFFIX.search(part):
                unit = part
    return unit


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def scan_device(device: str, proc_root: str = PROC_ROOT) -> Scan:
    """List the processes that have `device` open."""
    try:
        target = os.stat(device)
        resolved = os.path.realpath(device)
    except OSError:
        return Scan(device=device, resolved=None)
    if not stat.S_ISCHR(target.st_mode):
        return Scan(device=device, resolved=os.path.realpath(device))

    scan = Scan(device=device, resolved=resolved)
    own_pid = os.getpid()
    try:
        pids = [int(name) for name in os.listdir(proc_root) if name.isdigit()]
    except OSError:
        return scan

    for pid in sorted(pids):
        if pid == own_pid:
            continue
        fd_dir = os.path.join(proc_root, str(pid), "fd")
        try:
            fds = os.listdir(fd_dir)
        except PermissionError:
            scan.uninspectable += 1
            continue
        except OSError:  # process vanished
            continue
        for fd in fds:
            fd_path = os.path.join(fd_dir, fd)
            try:
                if not os.readlink(fd_path).startswith("/dev/"):
                    continue
                if os.stat(fd_path).st_rdev != target.st_rdev:
                    continue
            except OSError:
                continue
            comm = _read(os.path.join(proc_root, str(pid), "comm")).strip() or "?"
            unit = unit_from_cgroup(_read(os.path.join(proc_root, str(pid), "cgroup")))
            scan.owners.append(Owner(pid=pid, comm=comm, unit=unit))
            break  # one entry per process
    return scan


def describe(scan: Scan) -> str:
    """One human-readable line for swarm-status and the CLI."""
    name = scan.device if scan.resolved in (None, scan.device) else f"{scan.device} -> {scan.resolved}"
    if not scan.exists:
        return f"{name}: absent"
    if scan.owners:
        who = ", ".join(
            f"{o.label} (PID {o.pid}, {o.comm})" if o.is_swarm_service else f"PID {o.pid} {o.comm} [{o.unit or 'no unit'}]"
            for o in scan.owners
        )
        return f"{name}: in use by {who}"
    note = f" (other users' processes not inspected: {scan.uninspectable})" if scan.uninspectable else ""
    return f"{name}: free{note}"


def busy_message(scan: Scan) -> str | None:
    """Refusal text for scripts, or None if the device is free / absent."""
    if not scan.owners:
        return None
    swarm = [o for o in scan.owners if o.is_swarm_service]
    if swarm:
        names = ", ".join(o.label for o in swarm)
        return f"{names} owns {scan.device} (PID {swarm[0].pid}) - run `swarm-stop` first"
    o = scan.owners[0]
    return f"{scan.device} is already open by PID {o.pid} ({o.comm}, {o.unit or 'no unit'}) - close it first"


def require_free(device: str, proc_root: str = PROC_ROOT) -> None:
    """Exit with EXIT_DEVICE_BUSY and a clear message if another process holds `device` open."""
    message = busy_message(scan_device(device, proc_root))
    if message:
        print(f"ERROR: {message}", file=sys.stderr)
        raise SystemExit(EXIT_DEVICE_BUSY)


def main(argv: list[str] | None = None) -> int:
    devices = (argv if argv is not None else sys.argv[1:]) or ["/dev/serial0"]
    busy = False
    for device in devices:
        scan = scan_device(device)
        print(describe(scan))
        busy = busy or bool(scan.owners)
    return 1 if busy else 0


if __name__ == "__main__":
    raise SystemExit(main())
