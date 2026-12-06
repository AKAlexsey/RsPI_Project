#!/usr/bin/env python3
"""A mesh peer for a laptop ESP32 board (UART protocol v2): the other side of drone1's mesh in the N7 acceptance.

    esp32_mesh_peer.py --port /dev/serial/by-path/<board> --expect-mac 8C:94:DF:8F:48:24 --set-id LAPTOP_A --status --peers
    esp32_mesh_peer.py --port <by-path> --set-id LAPTOP_A --state '{"sv":1,"id":"LAPTOP_A"}' --watch 60 \\
                       --send DRONE_1 '{"hello":"from laptop"}' --send '*' '{"hello":"all"}'

What it does, in order: open the port (DTR/RTS low; a USB board may still reset when the port opens, so the `hello` is awaited), `info` (printed), check `--expect-mac` (a different board: exit 3
before anything is written), `--set-id` (persisted by the board, then confirmed by `info`), `mesh_config` when a `--channel` /
`--tx-power` / `--state-hz` / `--state-max-age-ms` / `--peer-timeout-ms` / `--announce-ms` is given (not stored by the firmware: the
board uses its defaults, channel 1, until this is sent), `--status` and `--peers` (one request each, printed), the `--send`s, then
`--watch SECONDS` printing every `rx`, `peer_state`, `peer`, `status` and `error` line with the time since start. `--state JSON` sends
`set_state` at `--state-hz` (default 5) during the watch, so the board broadcasts that drone state to the other peers.

No flashing, no reset, nothing but the mesh commands of contract docs/contracts/esp32_uart_protocol.md §8. Only pyserial and
`swarm.esp32` are needed. Exit codes: 0 ok, 1 the board does not answer, 2 bad arguments, 3 not the expected board.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm.esp32 import link as link_mod  # noqa: E402
from swarm.esp32 import protocol  # noqa: E402

EXIT_OK = 0
EXIT_SILENT = 1
EXIT_USAGE = 2
EXIT_WRONG_BOARD = 3

KNOBS = ("channel", "tx_power", "state_hz", "state_max_age_ms", "peer_timeout_ms", "announce_ms")
WIRE_NAME = {"tx_power": "tx_power_dbm"}
REQUEST_S = 2.0  # wait for a direct reply this long
BOOT_WAIT_S = 1.5  # after opening, wait this long for a `hello` (a USB board resets when the port is opened; it says hello within 3 s)
INFO_TRIES = 4  # `info` is asked up to this many times, REQUEST_S apart: a board that is still booting ignores it
SHOWN = ("rx", "peer_state", "peer", "status", "error", "hello", "sent")


class Usage(Exception):
    pass


def json_object(text: str, what: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise Usage(f"{what} is not valid JSON: {exc}") from None
    if not isinstance(value, dict):
        raise Usage(f"{what} must be a JSON object")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", required=True, help="the board's serial port: use the /dev/serial/by-path/... name, never a bare ttyUSBn")
    p.add_argument("--baud", type=int, default=protocol.BAUD_NORMAL)
    p.add_argument("--expect-mac", help="refuse (exit 3) unless the board reports this MAC")
    p.add_argument("--set-id", metavar="ID", help="set the board's mesh id (persisted in its NVS), e.g. LAPTOP_A")
    p.add_argument("--channel", type=int)
    p.add_argument("--tx-power", type=int, help="dBm requested (the driver applies a quantised value, printed in the reply)")
    p.add_argument("--state-hz", type=int, dest="state_hz")
    p.add_argument("--state-max-age-ms", type=int, dest="state_max_age_ms")
    p.add_argument("--peer-timeout-ms", type=int, dest="peer_timeout_ms")
    p.add_argument("--announce-ms", type=int, dest="announce_ms")
    p.add_argument("--status", action="store_true", help="ask for `status` once and print it")
    p.add_argument("--peers", action="store_true", help="ask for `peers` once and print the table")
    p.add_argument("--send", nargs=2, action="append", default=[], metavar=("TO", "JSON"), help="send DATA to a peer id or '*' (repeatable)")
    p.add_argument("--state", metavar="JSON", help="the drone state to broadcast: `set_state` is repeated during --watch")
    p.add_argument("--watch", type=float, default=0.0, metavar="SECONDS", help="print the mesh events for this long (0 = none)")
    p.add_argument("--boot-wait", type=float, default=BOOT_WAIT_S, metavar="SECONDS", help="how long to wait for the hello after opening (default %(default)s)")
    p.add_argument("--json", action="store_true", help="print the lines as JSON only (no time prefix)")
    ns = p.parse_args(argv)
    if ns.set_id is not None and not protocol.valid_id(ns.set_id):
        p.error(f"--set-id {ns.set_id!r}: expected {protocol.ID_PATTERN.pattern}")
    try:
        ns.state_data = json_object(ns.state, "--state") if ns.state is not None else None
        ns.sends = [(to, json_object(data, f"--send {to}")) for to, data in ns.send]
    except Usage as exc:
        p.error(str(exc))
    if ns.watch < 0:
        p.error("--watch must be >= 0")
    return ns


class Peer:
    """The board, one command at a time; events that arrive meanwhile are kept for the watch loop."""

    def __init__(self, link: link_mod.Link, show: Any) -> None:
        self.link = link
        self.show = show
        self._rid = 0

    def await_hello(self, seconds: float) -> None:
        """A USB board resets when its port is opened: print the `hello` and give the firmware a moment to start listening."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            for event in self.link.poll():
                if event.get("evt") in SHOWN:
                    self.show(event)
                if event.get("evt") == "hello":
                    time.sleep(0.2)
                    return

    def request(self, cmd: str, evt: str, **fields: Any) -> dict[str, Any] | None:
        """Send `cmd` (with a rid) and return the `evt` line that carries the same rid (or the first `evt` without one)."""
        self._rid += 1
        rid = self._rid
        self.link.write(protocol.encode_cmd_utf8(cmd, rid=rid, **fields))
        deadline = time.monotonic() + REQUEST_S
        parts: dict[int, list[Any]] = {}
        while time.monotonic() < deadline:
            for event in self.link.poll():
                name = event.get("evt")
                if name == evt and event.get("rid", rid) == rid:
                    if evt != "peers":
                        return event
                    parts[int(event.get("part", 1))] = event.get("peers", [])
                    if len(parts) >= int(event.get("parts", 1)):
                        return {**event, "peers": [e for n in sorted(parts) for e in parts[n]]}
                elif name == "error" and event.get("rid") == rid:
                    self.show(event)
                    return None
                elif name in SHOWN:
                    self.show(event)
        return None


def run(ns: argparse.Namespace, link: link_mod.Link) -> int:
    started = time.monotonic()

    def show(event: dict[str, Any]) -> None:
        text = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        print(text if ns.json else f"{time.monotonic() - started:8.3f} {text}", flush=True)

    peer = Peer(link, show)
    peer.await_hello(ns.boot_wait)
    info = None
    for _ in range(INFO_TRIES):
        info = peer.request("info", "info")
        if info is not None:
            break
    if info is None:
        print(f"ERROR: no answer to info on {ns.port} (is it the right port, and is the board running the mesh firmware?)", file=sys.stderr)
        return EXIT_SILENT
    show(info)
    if ns.expect_mac and str(info.get("mac", "")).upper() != ns.expect_mac.upper():
        print(f"ERROR: the board on {ns.port} is {info.get('mac')}, expected {ns.expect_mac}: nothing was sent", file=sys.stderr)
        return EXIT_WRONG_BOARD
    if info.get("proto", 1) < 2 or "mesh" not in (info.get("caps") or []):
        print(f"ERROR: the firmware has no mesh (proto {info.get('proto')}, caps {info.get('caps')})", file=sys.stderr)
        return EXIT_SILENT

    if ns.set_id is not None and info.get("id") != ns.set_id:
        reply = peer.request("set_id", "id", id=ns.set_id)
        if reply is None or reply.get("id") != ns.set_id:
            print(f"ERROR: set_id {ns.set_id} was not confirmed", file=sys.stderr)
            return EXIT_SILENT
        show(reply)
        info = peer.request("info", "info") or info
        show(info)
    if not info.get("id"):
        print("WARNING: the board has no id, so it stays silent on the mesh: pass --set-id", file=sys.stderr)

    knobs = {WIRE_NAME.get(k, k): getattr(ns, k) for k in KNOBS if getattr(ns, k) is not None}
    if knobs:
        reply = peer.request("mesh_config", "mesh_config", **knobs)
        if reply is None:
            print("ERROR: mesh_config was refused or not answered", file=sys.stderr)
            return EXIT_SILENT
        show(reply)
    if ns.status:
        reply = peer.request("status", "status")
        if reply is None:
            print("ERROR: no answer to status", file=sys.stderr)
            return EXIT_SILENT
        show(reply)
    if ns.peers:
        reply = peer.request("peers", "peers")
        if reply is None:
            print("ERROR: no complete answer to peers", file=sys.stderr)
            return EXIT_SILENT
        show(reply)
    for to, data in ns.sends:
        reply = peer.request("send", "sent", to=to, data=data)
        if reply is None:
            print(f"ERROR: send to {to} was refused or no `sent` came", file=sys.stderr)
            return EXIT_SILENT
        show(reply)

    if ns.watch > 0:
        period = 1.0 / max(1, ns.state_hz or 5)
        next_state = time.monotonic()
        end = time.monotonic() + ns.watch
        while time.monotonic() < end:
            if ns.state_data is not None and time.monotonic() >= next_state:
                link.write(protocol.encode_cmd_utf8("set_state", data=ns.state_data))
                next_state += period
                if next_state < time.monotonic():
                    next_state = time.monotonic() + period
            for event in link.poll():
                if event.get("evt") in SHOWN:
                    show(event)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    try:
        link = link_mod.Link(link_mod.open_port(ns.port, ns.baud), base_baud=ns.baud)
    except link_mod.LinkError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_SILENT
    try:
        link.drain()
        return run(ns, link)
    except KeyboardInterrupt:
        return EXIT_OK
    finally:
        link.close()


if __name__ == "__main__":
    raise SystemExit(main())
