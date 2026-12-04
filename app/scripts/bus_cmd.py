#!/usr/bin/env python3
"""Send one command to a swarm service over the bus command channel and print the reply (contract §6).

    swarm-run bus_cmd.py tof ping
    swarm-run bus_cmd.py tof version
    swarm-run bus_cmd.py fc snapshot
    swarm-run bus_cmd.py esp32 send '{"to": "*", "data": {"hello": 1}}'
    swarm-run bus_cmd.py tof nope                  # -> exit 1, "unknown_cmd: ..."
    swarm-run bus_cmd.py nosuch ping --timeout 0.5 # -> exit 2

Prints the reply `result` as JSON on stdout. Exit codes: 0 ok, 1 error reply (`code: msg` on stderr), 2 timeout or
bad usage. The bus is local to the drone: run this on the Pi. It opens no hardware, so it is safe while services run.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import bus  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_TIMEOUT = 2


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("namespace", help="bus namespace of the service: fc, tof, esp32 (stubs still use comm)")
    p.add_argument("cmd", help="command name, e.g. ping, version, snapshot")
    p.add_argument("args", nargs="?", default="{}", help="command arguments as a JSON object (default: {})")
    p.add_argument("--timeout", type=float, default=1.0, help="seconds to wait for the reply (default 1)")
    p.add_argument("--client", default="bus_cmd", help="client name sent with the request (default bus_cmd)")
    p.add_argument("--lease", default=None, help="lease token for commands that need one")
    ns = p.parse_args(argv)
    try:
        ns.args = json.loads(ns.args)
    except ValueError as exc:
        p.error(f"args is not valid JSON: {exc}")
    if not isinstance(ns.args, dict):
        p.error("args must be a JSON object")
    return ns


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    try:
        client = bus.CommandClient(ns.namespace, ns.client, timeout_s=ns.timeout)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_TIMEOUT
    with client:
        try:
            result = client.call(ns.cmd, ns.args, lease=ns.lease)
        except bus.CommandTimeout:
            print(f"timeout: no reply from '{ns.namespace}' within {ns.timeout:g} s (is the service running?)", file=sys.stderr)
            return EXIT_TIMEOUT
        except bus.CommandError as exc:
            extra = f" {json.dumps(exc.details, sort_keys=True)}" if exc.details else ""
            print(f"{exc.code}: {exc.msg}{extra}", file=sys.stderr)
            return EXIT_ERROR
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
