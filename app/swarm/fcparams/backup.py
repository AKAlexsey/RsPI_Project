"""Parameter backups: `<backup_dir>/<host>-<UTC timestamp>.param`, the newest N kept."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

SUFFIX = ".param"


def _safe(host: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", host) or "fc"


def stamp(now: datetime) -> str:
    """UTC, to the millisecond, so that two backups of one second sort and never collide: 20261204T101500123Z."""
    return f"{now:%Y%m%dT%H%M%S}{now.microsecond // 1000:03d}Z"


def write_backup(directory: str | os.PathLike[str], host: str, text: str, keep: int, now: datetime) -> Path:
    """Write the dump, then drop everything but the newest `keep` backups of this host. Raises OSError."""
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    prefix = _safe(host)
    target = folder / f"{prefix}-{stamp(now)}{SUFFIX}"
    suffix = 0
    while target.exists():  # the same millisecond twice: never overwrite a backup
        suffix += 1
        target = folder / f"{prefix}-{stamp(now)}{suffix}{SUFFIX}"
    tmp = folder / f".{target.name}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    rotate(folder, prefix, keep)
    return target


def rotate(folder: Path, prefix: str, keep: int) -> list[Path]:
    pattern = re.compile(rf"^{re.escape(prefix)}-\d{{8}}T\d{{9}}Z\d*{re.escape(SUFFIX)}$")
    files = sorted((p for p in folder.iterdir() if pattern.match(p.name)), key=lambda p: p.name)
    removed = files[:-keep] if keep > 0 else []
    for path in removed:
        try:
            path.unlink()
        except OSError:
            pass
    return removed
