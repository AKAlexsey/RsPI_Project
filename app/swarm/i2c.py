"""I2C helpers shared by the scripts and, later, by swarm.tof: bus scan and TCA9548A channel selection.

`bus` is any object with the smbus2.SMBus methods used here (write_byte, read_byte, write_quick).
"""

from __future__ import annotations

from collections.abc import Iterable

DEFAULT_BUS = 1
DEFAULT_MUX_ADDR = 0x70
MUX_CHANNELS = 8
FIRST_ADDR, LAST_ADDR = 0x03, 0x77

KNOWN_DEVICES = {
    0x29: "VL53L5CX ToF (default address)",
    0x70: "TCA9548A mux (default address)",
}


def probe(bus, addr: int) -> bool:
    """True if a device ACKs at `addr`. Same method mix as i2cdetect: read for EEPROM ranges, quick-write otherwise."""
    try:
        if 0x30 <= addr <= 0x37 or 0x50 <= addr <= 0x5F:
            bus.read_byte(addr)
        else:
            bus.write_quick(addr)
        return True
    except OSError:
        return False


def scan(bus, skip: Iterable[int] = ()) -> list[int]:
    skipped = set(skip)
    return [a for a in range(FIRST_ADDR, LAST_ADDR + 1) if a not in skipped and probe(bus, a)]


def validate_channel(channel: int) -> int:
    if not 0 <= channel < MUX_CHANNELS:
        raise ValueError(f"mux channel must be 0..{MUX_CHANNELS - 1}, got {channel}")
    return channel


def select_channel(bus, mux_addr: int, channel: int) -> None:
    """Enable exactly one TCA9548A channel (the control register is a bit mask)."""
    bus.write_byte(mux_addr, 1 << validate_channel(channel))


def disable_all(bus, mux_addr: int) -> None:
    bus.write_byte(mux_addr, 0x00)


def parse_channels(text: str) -> list[int]:
    """'0-5' -> [0..5]; '0,2,4' -> [0,2,4]; '3' -> [3]."""
    channels: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            low, _, high = part.partition("-")
            channels.extend(range(int(low), int(high) + 1))
        else:
            channels.append(int(part))
    bad = [c for c in channels if not 0 <= c < MUX_CHANNELS]
    if bad or not channels:
        raise ValueError(f"invalid mux channel list {text!r} (valid: 0..{MUX_CHANNELS - 1})")
    return channels


def label(addr: int) -> str:
    return KNOWN_DEVICES.get(addr, "unknown")
