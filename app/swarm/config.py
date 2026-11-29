"""Read the drone identity/config from the environment or /etc/swarm/drone.env.

`swarm-run` and the systemd units export drone.env, so os.environ normally has everything. Scripts that are
started by hand with the venv Python fall back to parsing the file.
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_ENV_FILE = "/etc/swarm/drone.env"


def parse_env_file(path: str | os.PathLike[str]) -> dict[str, str]:
    """Parse KEY=VALUE lines (systemd EnvironmentFile style). Missing file -> empty dict."""
    values: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def get(name: str, default: str | None = None, env_file: str | os.PathLike[str] | None = None) -> str | None:
    """Value of `name`: process environment first, then drone.env, then `default`."""
    if name in os.environ:
        return os.environ[name]
    return parse_env_file(env_file or os.environ.get("SWARM_ENV_FILE", DEFAULT_ENV_FILE)).get(name, default)
