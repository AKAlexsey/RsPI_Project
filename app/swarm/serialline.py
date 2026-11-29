"""Line helpers for the ESP32 UART link (spec 1.3.2): JSON lines, everything else is ignored.

The ROM bootloader prints a banner at 74880 baud that arrives as garbage at 115200, and the legacy test
firmware prints plain text; the parser must tolerate both.
"""

from __future__ import annotations

import json
from typing import Any


def decode_line(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").strip("\r\n \t\x00")


def parse_json_line(line: str) -> dict[str, Any] | None:
    """The JSON object in `line`, or None for anything that is not a JSON object (banner, text, garbage)."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class LineReader:
    """Reassembles complete lines from a pyserial port that is opened with a short read timeout.

    `ser.readline()` with a timeout can return half a line; this keeps the remainder for the next call.
    """

    def __init__(self, ser: Any) -> None:
        self._ser = ser
        self._buf = b""

    def poll(self) -> list[str]:
        """Read what is available (blocks at most the port timeout); return the complete non-empty lines."""
        data = self._ser.read(max(1, getattr(self._ser, "in_waiting", 0)))
        if not data:
            return []
        self._buf += data
        *complete, self._buf = self._buf.split(b"\n")
        lines = [decode_line(chunk) for chunk in complete]
        return [line for line in lines if line]
