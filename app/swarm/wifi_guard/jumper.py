"""Ground-mode jumper on GPIO26 (spec 1.2): libgpiod v2 input with the internal pull-up, low = jumper fitted.

The line is requested once and kept for the life of the process, then re-requested after any error. Any failure reads
as 'unknown', which the logic treats as 'fitted' (Wi-Fi on). `gpiod` is imported lazily: it does not exist on the laptop.
"""

from __future__ import annotations

import importlib
from typing import Any

from swarm.esp32.gpio import chip_path
from swarm.wifi_guard.logic import JUMPER_FITTED, JUMPER_NOT_FITTED, JUMPER_UNKNOWN

CONSUMER = "swarm-wifi-guard"


class Jumper:
    def __init__(self, chip: str, line: int, gpiod: Any = None) -> None:
        self.chip = chip
        self.line = line
        self._gpiod = gpiod
        self._request: Any = None
        self._enums: Any = None
        self.last_error = ""

    def _open(self) -> Any:
        gpiod = self._gpiod or importlib.import_module("gpiod")
        enums = getattr(gpiod, "line", None) or importlib.import_module("gpiod.line")
        settings = gpiod.LineSettings(direction=enums.Direction.INPUT, bias=enums.Bias.PULL_UP)
        self._enums = enums
        return gpiod.request_lines(chip_path(self.chip), consumer=CONSUMER, config={self.line: settings})

    def read(self) -> str:
        try:
            if self._request is None:
                self._request = self._open()
            value = self._request.get_value(self.line)
        except Exception as exc:  # noqa: BLE001 - gpiod raises OSError, ImportError, ValueError...; all mean "cannot tell"
            self.last_error = f"GPIO{self.line} on {self.chip}: {exc}"
            self.close()
            return JUMPER_UNKNOWN
        self.last_error = ""
        return JUMPER_FITTED if value == self._enums.Value.INACTIVE else JUMPER_NOT_FITTED

    def close(self) -> None:
        request, self._request = self._request, None
        if request is not None:
            try:
                request.release()
            except Exception:  # noqa: BLE001, S110 - releasing a broken request must not raise
                pass
