"""Wire format of contract v1 (docs/contracts/esp32_uart_protocol.md): JSON lines, binary OTA frames, contract timing.

Pure functions, no I/O. Everything that is not a JSON object is ignored on receive (ROM banner, stray text).
"""

from __future__ import annotations

import json
import re
import struct
import zlib
from dataclasses import dataclass
from typing import Any

from swarm import serialline

PROTO = 1
MAX_LINE = 512  # bytes, terminator included
FRAME_START = 0xA5
FRAME_OVERHEAD = 1 + 4 + 2 + 4  # start byte, seq, len, crc32
BAUD_NORMAL = 115200
OTA_BAUDS = (115200, 230400, 460800, 921600)
CHUNK_MIN = 256
CHUNK_MAX = 4096
ID_PATTERN = re.compile(r"^[A-Z0-9_]{1,16}$")
MAC_PATTERN = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ProtocolError(ValueError):
    """A message that cannot be sent as the contract demands."""


@dataclass(frozen=True)
class Timeouts:
    """Every timing of the host side in one place. Defaults are the contract values (section 6); tests shorten them."""

    info_try_s: float = 1.0  # one try of info/ping/set_id; the device answers within 500 / 200 ms
    info_tries: int = 3  # "may resend up to 3 times at 1 s to ride out a boot"
    set_id_s: float = 2.0  # NVS write; the contract names no limit for the reply
    ready_s: float = 2.0  # ota_ready after ota_begin
    switch_delay_s: float = 0.1  # after reading ota_ready, before the first frame at the new baud
    ack_s: float = 1.0  # one try of a frame
    max_tries: int = 5  # failed tries of the same seq before the abort
    parser_reset_s: float = 0.25  # silence before ota_abort: the device parser resets after a 200 ms gap
    abort_reply_s: float = 1.0
    abort_tries: int = 2
    alive_s: float = 3.0  # after an abort, at 115200: nothing answers within this long -> reset the board
    alive_try_s: float = 1.0
    end_s: float = 10.0  # ota_ok after ota_end (the contract names no limit; 10 s is the device's own silence limit)
    hello_s: float = 10.0  # hello after ota_ok
    confirm_s: float = 1.0  # one try of ota_confirm (idempotent, so it may be repeated)
    confirm_tries: int = 3
    hello_after_reset_s: float = 5.0  # `reset --wait-hello` (contract: hello within 3 s)


def encode_cmd(cmd: str, **fields: Any) -> bytes:
    """One JSON object line with `cmd`; raises ProtocolError if it does not fit the 512-byte limit."""
    line = json.dumps({"cmd": cmd, **fields}, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(line) > MAX_LINE:
        raise ProtocolError(f"{cmd}: line is {len(line)} bytes, the limit is {MAX_LINE}")
    return line


def encode_cmd_utf8(cmd: str, **fields: Any) -> bytes:
    """Like `encode_cmd`, but non-ASCII text goes out as raw UTF-8 instead of `\\uXXXX` escapes.

    The mesh commands (`send`, `set_state`) carry a `data` object whose limit is 180 bytes of compact UTF-8 JSON (UART v2
    §8.1, the same rule as `swarm.api`); escaping would make a line longer than the number the caller checked.
    """
    line = json.dumps({"cmd": cmd, **fields}, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    if len(line) > MAX_LINE:
        raise ProtocolError(f"{cmd}: line is {len(line)} bytes, the limit is {MAX_LINE}")
    return line


def decode_line(raw: str | bytes) -> dict[str, Any] | None:
    """The JSON object in a received line (terminator already removed), or None.

    None for anything that is not a JSON object and for lines longer than the limit (terminator counted).
    """
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    if len(data.rstrip(b"\r\n")) + 1 > MAX_LINE:
        return None
    return serialline.parse_json_line(serialline.decode_line(data))


def crc32(data: bytes) -> int:
    """zlib-compatible CRC-32 (contract 5.3); crc32(b"123456789") == 0xCBF43926."""
    return zlib.crc32(data) & 0xFFFFFFFF


def build_frame(seq: int, data: bytes) -> bytes:
    """0xA5 | seq u32 LE | len u16 LE | data | crc32 u32 LE (over seq | len | data)."""
    if not 1 <= len(data) <= 0xFFFF:
        raise ProtocolError(f"frame data length {len(data)} out of range")
    if not 0 <= seq <= 0xFFFFFFFF:
        raise ProtocolError(f"frame seq {seq} out of range")
    body = struct.pack("<IH", seq, len(data)) + data
    return bytes([FRAME_START]) + body + struct.pack("<I", crc32(body))


def valid_id(value: str) -> bool:
    return bool(ID_PATTERN.fullmatch(value))
