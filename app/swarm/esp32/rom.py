"""esptool against the ESP32 ROM bootloader (bootloader flash method, spec 4.8.1, docs N12).

The caller (cli.py) holds IO0 low through `gpio.bootloader()` while one command here runs. Every command uses
`--before no-reset --after no-reset`: the reset sequence is ours (GPIO), esptool must not touch DTR/RTS or reset the chip.
esptool is the one in the venv (`python -m esptool`, requirements.txt pins v5, hyphenated commands).
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass

ESPTOOL = (sys.executable, "-m", "esptool")
CHIP = "esp32"
ROM_BAUD = 115200
PROBE_TIMEOUT_S = 30.0  # chip-id / read-mac: esptool's own connect retries end well before this
ERASE_TIMEOUT_S = 120.0
WRITE_BASE_TIMEOUT_S = 60.0
WRITE_BYTES_PER_S = 5000  # a pessimistic floor, below 115200 baud uncompressed
MAC_PATTERN = re.compile(r"^\s*MAC:\s*((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\s*$", re.MULTILINE)


class RomError(Exception):
    """esptool failed, timed out or could not be started."""


@dataclass(frozen=True)
class Result:
    stdout: str


def argv(port: str, baud: int, *command: str) -> list[str]:
    return [*ESPTOOL, "--chip", CHIP, "--port", port, "--baud", str(baud), "--before", "no-reset", "--after", "no-reset", *command]


def write_timeout(size: int) -> float:
    return WRITE_BASE_TIMEOUT_S + size / WRITE_BYTES_PER_S


def run(args: Sequence[str], timeout: float, what: str = "esptool") -> Result:
    """Run esptool; stdout and stderr are captured (the tail goes into the error). Never hangs: `timeout` kills the child."""
    try:
        done = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise RomError(f"{what} timed out after {timeout:g} s") from None
    except OSError as exc:
        raise RomError(f"cannot run esptool: {exc}") from None
    if done.returncode != 0:
        tail = " | ".join(((done.stderr or "") + "\n" + (done.stdout or "")).strip().splitlines()[-3:])
        raise RomError(f"{what} failed (rc {done.returncode}): {tail}")
    return Result(done.stdout or "")


def parse_mac(output: str) -> str | None:
    match = MAC_PATTERN.search(output)
    return match.group(1).upper() if match else None
