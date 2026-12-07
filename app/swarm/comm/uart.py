"""The UART v2 client of swarm-comm (docs/contracts/esp32_uart_protocol.md §2-§4, §8, §11) on top of `swarm.esp32.link`.

Three parts:

* `Uart` - the port: `poll()` reads once and returns the received events, `send()` writes one command line. A failing port
  raises `PortError`; the service closes it and reopens with a backoff.
* `PeerParts` - reassembles the numbered `peers` reply (§8.1a): the parts 1..N of one request, all with its `rid`. A missing,
  duplicated or out-of-range part makes the whole reply unusable, and the service asks again at the next tick.
* Pure converters from firmware events to bus payloads (swarm_bus.md §8) with the unit changes: `rssi` -> `rssi_dbm`,
  `last_seen_ms` -> `last_seen_s`, `uptime_ms` -> `uptime_s`. A malformed event gives None; the caller drops it and logs once.

The `data` of `send` / `set_state` is written as raw UTF-8 and measured as compact UTF-8 JSON, exactly as `swarm.api` measures
it, so the two limits (180 bytes) agree for non-ASCII text.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from swarm.comm import state as state_mod
from swarm.esp32 import link as link_mod
from swarm.esp32 import protocol

MAX_DATA_BYTES = state_mod.MAX_STATE_BYTES  # 180
MAX_PARTS = 16  # the firmware's table holds 16 peers; at least one per line


class PortError(Exception):
    """The serial port failed (unplugged, I/O error) or cannot be opened."""


class Uart:
    def __init__(self, link: link_mod.Link) -> None:
        self.link = link

    @classmethod
    def open(cls, path: str, baud: int) -> Uart:
        try:
            ser = link_mod.open_port(path, baud)
        except link_mod.LinkError as exc:
            raise PortError(str(exc)) from exc
        uart = cls(link_mod.Link(ser, base_baud=baud))
        uart.link.drain()
        return uart

    def poll(self) -> list[dict[str, Any]]:
        """Block for at most the port's read timeout, then return every complete event received (possibly none)."""
        try:
            return self.link.poll()
        except OSError as exc:  # pyserial's SerialException (also a closed or unplugged port) is an OSError
            raise PortError(f"read failed: {exc}") from exc

    def send(self, cmd: str, **fields: Any) -> None:
        line = protocol.encode_cmd_utf8(cmd, **fields)  # ProtocolError / ValueError here is a caller bug, not a port failure
        try:
            self.link.write(line)
        except OSError as exc:
            raise PortError(f"write failed: {exc}") from exc

    def close(self) -> None:
        self.link.close()


Opener = Callable[[], Uart]


# ---- data checks ---------------------------------------------------------------------------------------------------------


def check_send(to: Any, data: Any) -> str | None:
    """Why `send(to, data)` would be refused (the same rules as `swarm.api`), or None when it is fine."""
    if not isinstance(to, str) or not to:
        return f"`to` must be a non-empty string (a peer id or '*'), got {to!r}"
    if not isinstance(data, dict):
        return f"`data` must be a JSON object, got {type(data).__name__}"
    try:
        size = state_mod.encoded_size(data)
    except (TypeError, ValueError) as exc:
        return f"`data` is not JSON-serializable: {exc}"
    if size > MAX_DATA_BYTES:
        return f"`data` is {size} bytes as compact JSON, the limit is {MAX_DATA_BYTES}"
    return None


# ---- the `peers` reply in numbered parts (§8.1a) -----------------------------------------------------------------------


class PeerParts:
    """Collects the parts of one `peers` request. `add()` returns the complete list of raw entries, or None."""

    def __init__(self) -> None:
        self.rid: int | None = None
        self.reason: str | None = None  # why the current reply is unusable (set once, cleared by `begin`)
        self._parts: dict[int, list[Any]] = {}
        self._total: int | None = None

    def begin(self, rid: int) -> str | None:
        """Start collecting the reply to request `rid`. Returns why the previous one was unusable or unfinished, if it was."""
        problem = self.reason
        if problem is None and self.rid is not None:  # still waiting: the previous request never completed
            if self._total is None:
                problem = "no reply"
            else:
                problem = f"parts {sorted(set(range(1, self._total + 1)) - set(self._parts))} of {self._total} never arrived"
        self.rid, self.reason, self._parts, self._total = rid, None, {}, None
        return problem

    def add(self, event: dict[str, Any]) -> list[Any] | None:
        """Take one `peers` event. The complete entry list is returned once, when the last part of the current request arrives."""
        if self.rid is None or event.get("rid") != self.rid or self.reason is not None:
            return None  # an old request, or a reply we already gave up on
        part, parts, entries = event.get("part"), event.get("parts"), event.get("peers")
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (part, parts)) or not isinstance(entries, list):
            self.reason = "a peers line without integer part/parts or a peers list"
        elif not 1 <= parts <= MAX_PARTS or not 1 <= part <= parts:
            self.reason = f"part {part} of {parts} is out of range"
        elif self._total is not None and parts != self._total:
            self.reason = f"parts changed from {self._total} to {parts} within one reply"
        elif part in self._parts:
            self.reason = f"part {part} arrived twice"
        if self.reason is not None:
            return None
        self._total = parts
        self._parts[part] = entries
        if len(self._parts) < parts:
            return None
        merged = [entry for index in sorted(self._parts) for entry in self._parts[index]]
        self.rid = None  # done: later lines of this rid are ignored
        return merged

    @property
    def waiting(self) -> bool:
        return self.rid is not None and self.reason is None


# ---- event -> bus payload converters ---------------------------------------------------------------------------------------


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def peer_entry(raw: Any) -> dict[str, Any] | None:
    """One entry of `esp32.peers`: id, mac, rssi_dbm, last_seen_s, state (swarm_bus.md §8)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or raw.get("state") not in ("active", "lost"):
        return None
    last_seen_ms = _number(raw.get("last_seen_ms"))
    rssi = _number(raw.get("rssi"))
    return {
        "id": raw["id"],
        "mac": raw["mac"] if isinstance(raw.get("mac"), str) else None,
        "rssi_dbm": rssi,
        "last_seen_s": None if last_seen_ms is None else round(last_seen_ms / 1000.0, 3),
        "state": raw["state"],
    }


def peer_table(entries: list[Any]) -> list[dict[str, Any]] | None:
    """The converted peer table, or None when any entry is malformed (the whole reply is then dropped)."""
    table = [peer_entry(entry) for entry in entries]
    return None if any(entry is None for entry in table) else table  # type: ignore[return-value]


def link_fields(info: dict[str, Any]) -> dict[str, Any]:
    """`connected` + the identity fields of `esp32.link` from an `info` event."""
    caps = info.get("caps")
    uptime_ms = _number(info.get("uptime_ms"))
    return {
        "connected": True,
        "proto": info.get("proto") if isinstance(info.get("proto"), int) else None,
        "fw": info.get("fw") if isinstance(info.get("fw"), str) else None,
        "id": info.get("id") if isinstance(info.get("id"), str) else None,
        "mac": info.get("mac") if isinstance(info.get("mac"), str) else None,
        "caps": [c for c in caps if isinstance(c, str)] if isinstance(caps, list) else ["ota"],  # no caps = v1 = ["ota"] (§3)
        "uptime_s": None if uptime_ms is None else round(uptime_ms / 1000.0, 3),
    }


def has_mesh(info: dict[str, Any]) -> bool:
    return isinstance(info.get("proto"), int) and info["proto"] >= 2 and isinstance(info.get("caps"), list) and "mesh" in info["caps"]


def rx_payload(event: dict[str, Any]) -> dict[str, Any] | None:
    """`esp32.rx` from an `rx` event; `to` is kept as sent ("*" or this drone's id)."""
    if not isinstance(event.get("from"), str) or not isinstance(event.get("data"), dict):
        return None
    seq = event.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int):
        return None
    payload: dict[str, Any] = {
        "from": event["from"], "mac": event.get("mac") if isinstance(event.get("mac"), str) else None, "rssi_dbm": _number(event.get("rssi")),
        "seq": seq, "data": event["data"],
    }  # fmt: skip
    if isinstance(event.get("to"), str):
        payload["to"] = event["to"]
    return payload


def peer_state_payload(event: dict[str, Any]) -> dict[str, Any] | None:
    """`esp32.peer_state` from a `peer_state` event, as received."""
    age_ms = _number(event.get("age_ms"))
    if not isinstance(event.get("from"), str) or not isinstance(event.get("data"), dict) or age_ms is None:
        return None
    return {
        "from": event["from"], "mac": event.get("mac") if isinstance(event.get("mac"), str) else None,
        "rssi_dbm": _number(event.get("rssi")), "age_ms": age_ms, "data": event["data"],
    }  # fmt: skip


STATUS_COUNTERS = ("tx_ok", "tx_fail", "rx", "uart_drops", "state_stale", "channel", "tx_power_dbm")


def status_payload(event: dict[str, Any]) -> dict[str, Any]:
    """`esp32.status`: the firmware counters; `tx_power_dbm` is the driver's effective value, published as received."""
    return {name: _number(event.get(name)) for name in STATUS_COUNTERS}


def tx_payload(event: dict[str, Any], to: str | None) -> dict[str, Any] | None:
    """`esp32.tx` from a `sent` event (`to` is what the service remembered for its `rid`)."""
    seq = event.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or not isinstance(event.get("ok"), bool):
        return None
    reason = event.get("reason")
    return {"seq": seq, "to": to, "ok": event["ok"], "reason": reason if isinstance(reason, str) else None}


# ---- track E: U5 - UWB (docs/contracts/uwb_ranging.md §6, §7) -------------------------------------------------------------

STALE_AFTER_MS_TOTAL = 3000  # `esp32.ranges` stale_after_ms = this // report_hz (uwb_ranging.md §7)
MAX_QUALITY = 100
UWB_CONFIG_FIELDS = ("enable", "channel", "slot_ms", "guard_ms", "sched_ms", "reply_delay_us", "ant_delay", "filter_n", "gate_m", "max_range_m", "report_hz")


def has_uwb(info: dict[str, Any]) -> bool:
    """The firmware reports the `"uwb"` capability (the DW3000 answered with the right DEV_ID since boot)."""
    caps = info.get("caps")
    return isinstance(caps, list) and "uwb" in caps


def uwb_effective(event: dict[str, Any]) -> dict[str, Any]:
    """The effective values of a `uwb_config` reply (the fields of §5 that arrived with a sane type)."""
    out: dict[str, Any] = {}
    for name in UWB_CONFIG_FIELDS:
        value = event.get(name)
        if name == "enable":
            if isinstance(value, bool):
                out[name] = value
        elif _number(value) is not None and math.isfinite(value):
            out[name] = value
    return out


def uwb_status(event: dict[str, Any]) -> dict[str, Any] | None:
    """The `uwb` object of a `status` event as received, or None when the firmware sends none (or not an object)."""
    value = event.get("uwb")
    return dict(value) if isinstance(value, dict) else None


def range_entry(raw: Any) -> dict[str, Any] | None:
    """One entry of `esp32.ranges`, or None when it is malformed (peer not a non-empty string, distance not finite,
    quality not an integer in 0..100, age_ms negative or not a number)."""
    if not isinstance(raw, dict):
        return None
    peer, distance, quality, age = raw.get("peer"), _number(raw.get("distance_m")), raw.get("quality"), _number(raw.get("age_ms"))
    if not isinstance(peer, str) or not peer or distance is None or not math.isfinite(distance):
        return None
    if isinstance(quality, bool) or not isinstance(quality, int) or not 0 <= quality <= MAX_QUALITY:
        return None
    if age is None or not math.isfinite(age) or age < 0:
        return None
    return {"peer": peer, "distance_m": distance, "quality": quality, "age_ms": age}


def ranges_payload(event: dict[str, Any], report_hz: int) -> tuple[dict[str, Any] | None, int]:
    """(`esp32.ranges` payload, number of dropped entries) from a `ranges` event; the payload is None when `r` is not a list.

    An empty `r` gives `ranges: []`. `stale_after_ms` is 3000 // report_hz (report_hz is the effective one, or the setting).
    """
    entries = event.get("r")
    if not isinstance(entries, list):
        return None, 0
    kept = [e for e in (range_entry(raw) for raw in entries) if e is not None]
    return {"ranges": kept, "stale_after_ms": STALE_AFTER_MS_TOTAL // max(1, report_hz)}, len(entries) - len(kept)
