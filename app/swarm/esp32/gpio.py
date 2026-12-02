"""ESP32 reset line through libgpiod v2 (spec 4.8.1, contract section 1).

Rules (spec 1.2, 4.8.1):
- GPIO lines are driven only while a command runs and are inputs (no bias, high-Z) at rest;
- EN is only ever driven LOW (reset) and never high: the line goes from low straight to input;
- on recent Raspberry Pi kernels an output line stays driven after the request is released, so every release
  first reconfigures the line to an input;
- GPIO24 (IO0 strap, bootloader method) is touched only when the caller passes it in.

`gpiod` is imported inside the functions: it is not installed on the laptop and the tests inject a fake.
"""

from __future__ import annotations

import importlib
import time
from collections.abc import Callable, Iterable
from typing import Any

CONSUMER = "esp32ctl"
EN_PULSE_S = 0.1


class GpioError(Exception):
    pass


def chip_path(chip: str) -> str:
    """'gpiochip0', '0' or '/dev/gpiochip0' -> '/dev/gpiochip0'."""
    if chip.startswith("/"):
        return chip
    return f"/dev/{chip}" if chip.startswith("gpiochip") else f"/dev/gpiochip{chip}"


def _import_gpiod() -> Any:
    try:
        import gpiod  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GpioError("python gpiod (libgpiod v2 bindings) is not installed; use --no-gpio on a laptop") from exc
    return gpiod


def _enums(gpiod: Any) -> Any:
    """The `gpiod.line` module (Direction, Value, Bias); a fake `gpiod` passes its own."""
    return getattr(gpiod, "line", None) or importlib.import_module("gpiod.line")


def _input_settings(gpiod: Any) -> Any:
    enums = _enums(gpiod)
    return gpiod.LineSettings(direction=enums.Direction.INPUT, bias=enums.Bias.DISABLED)


def _request(gpiod: Any, chip: str, config: dict[int, Any]) -> Any:
    try:
        return gpiod.request_lines(chip_path(chip), consumer=CONSUMER, config=config)
    except OSError as exc:
        raise GpioError(f"cannot request GPIO lines {sorted(config)} on {chip_path(chip)}: {exc}") from exc


def _to_input_and_release(gpiod: Any, request: Any, lines: Iterable[int]) -> None:
    """Reconfigure to input (no bias) and release; the release happens even if the reconfigure fails."""
    try:
        request.reconfigure_lines(config={line: _input_settings(gpiod) for line in lines})
    finally:
        request.release()


def reset(chip: str, en_line: int, *, pulse_s: float = EN_PULSE_S, boot_line: int | None = None,
          sleep: Callable[[float], None] = time.sleep, gpiod: Any = None) -> None:
    """Pulse EN low for `pulse_s`, then leave it as an input (high-Z).

    `boot_line`, only for the bootloader method, is released as an input first so the ESP32 starts normally.
    """
    gpiod = gpiod or _import_gpiod()
    enums = _enums(gpiod)

    if boot_line is not None:
        release(chip, [boot_line], gpiod=gpiod)
    request = _request(gpiod, chip, {en_line: gpiod.LineSettings(direction=enums.Direction.OUTPUT, output_value=enums.Value.INACTIVE)})
    try:
        sleep(pulse_s)
    finally:
        _to_input_and_release(gpiod, request, [en_line])


def release(chip: str, lines: Iterable[int], *, gpiod: Any = None) -> None:
    """Make `lines` inputs without bias and let go of them: the resting state."""
    lines = list(lines)
    gpiod = gpiod or _import_gpiod()
    request = _request(gpiod, chip, {line: _input_settings(gpiod) for line in lines})
    request.release()
