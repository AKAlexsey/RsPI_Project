"""Parameter values: wire types, the exact comparison used for idempotency, and the text formats.

MAVLink carries every parameter value as a float32 plus a MAV_PARAM_TYPE. ArduPilot sends integer parameters as the
*cast* numeric value (not the bit pattern), so an integer parameter is compared as an integer and a REAL32 parameter after
rounding the wanted value to float32 (struct '<f'): `0.1` read back from the FC is 0.10000000149011612, and must count as in sync.
"""

from __future__ import annotations

import math
import re
import struct
from decimal import Decimal
from typing import Any

MAV_PARAM_TYPE_REAL32 = 9
MAV_PARAM_TYPE_REAL64 = 10
INT_RANGES: dict[int, tuple[int, int]] = {
    1: (0, 2**8 - 1),       # UINT8
    2: (-(2**7), 2**7 - 1),  # INT8
    3: (0, 2**16 - 1),      # UINT16
    4: (-(2**15), 2**15 - 1),  # INT16
    5: (0, 2**32 - 1),      # UINT32
    6: (-(2**31), 2**31 - 1),  # INT32
    7: (0, 2**64 - 1),      # UINT64
    8: (-(2**63), 2**63 - 1),  # INT64
}
TYPE_NAMES = {1: "UINT8", 2: "INT8", 3: "UINT16", 4: "INT16", 5: "UINT32", 6: "INT32", 7: "UINT64", 8: "INT64", 9: "REAL32", 10: "REAL64"}
NAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,16}$")
LINE_PATTERN = re.compile(r"^([A-Za-z0-9_]+)\s*[,=\s]\s*(\S+)$")

Number = int | float


class InvalidValue(ValueError):
    """A wanted name or value that can never be written (exit 4)."""


def f32(value: float) -> float:
    """Round to the nearest float32."""
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        raise InvalidValue(f"{value!r} does not fit a float32") from None


def type_name(ptype: int) -> str:
    return TYPE_NAMES.get(ptype, f"type{ptype}")


def parse_number(raw: Any) -> Number:
    """int / float / numeric string -> int or float. Booleans, NaN and infinities are rejected."""
    if isinstance(raw, bool) or raw is None:
        raise InvalidValue(f"{raw!r} is not a number")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        number: Number = raw
    elif isinstance(raw, str):
        text = raw.strip()
        try:
            number = int(text, 10)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                raise InvalidValue(f"{raw!r} is not a number") from None
    else:
        raise InvalidValue(f"{raw!r} is not a number")
    if isinstance(number, float) and not math.isfinite(number):
        raise InvalidValue(f"{raw!r} is not a finite number")
    return number


def normalise(ptype: int, raw: Any) -> Number:
    """The wanted value as the FC will store it: an int for integer types, the float32-rounded float for REAL32."""
    number = parse_number(raw)
    if ptype in INT_RANGES:
        if isinstance(number, float):
            if not number.is_integer():
                raise InvalidValue(f"{number!r} is not an integer, the parameter is {type_name(ptype)}")
            number = int(number)
        low, high = INT_RANGES[ptype]
        if not low <= number <= high:
            raise InvalidValue(f"{number} is outside {low}..{high} of {type_name(ptype)}")
        return number
    if ptype == MAV_PARAM_TYPE_REAL32:
        return f32(float(number))
    if ptype == MAV_PARAM_TYPE_REAL64:
        return float(number)
    raise InvalidValue(f"unknown MAV_PARAM_TYPE {ptype}")


def values_equal(ptype: int, fc_value: float, wanted: Number) -> bool:
    """`wanted` is the result of normalise(). Exact for integers; REAL32 compares float32 with float32."""
    if isinstance(fc_value, float) and math.isnan(fc_value):
        return isinstance(wanted, float) and math.isnan(wanted)
    if ptype in INT_RANGES:
        if not math.isfinite(fc_value):
            return False
        return int(round(fc_value)) == int(wanted)
    if ptype == MAV_PARAM_TYPE_REAL32:
        return f32(float(fc_value)) == f32(float(wanted))
    return float(fc_value) == float(wanted)


def _shortest_float32(value: float) -> str:
    if value == 0:
        return "-0.0" if math.copysign(1, value) < 0 else "0"
    for digits in range(1, 10):
        text = "%.*g" % (digits, value)
        try:
            if f32(float(text)) == value:
                break
        except InvalidValue:
            # A rounded decimal near float32's maximum can overflow; more digits recover the finite value.
            continue
    # Expand the exact decimal, without the default six-place rounding of float's "f" formatter.
    return format(Decimal(text), "f")



def format_value(ptype: int, value: float) -> str:
    """Text of a value as stored by the FC: integers without a fraction, REAL32 in its shortest exact form."""
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    if ptype in INT_RANGES:
        return str(int(round(value)))
    if ptype == MAV_PARAM_TYPE_REAL32:
        return _shortest_float32(f32(value))
    return repr(float(value))


def json_value(ptype: int, value: float) -> Number | str:
    """A value for the --json output: an int for integer types, a float otherwise."""
    if isinstance(value, float) and not math.isfinite(value):
        return format_value(ptype, value)
    if ptype in INT_RANGES:
        return int(round(value))
    if ptype == MAV_PARAM_TYPE_REAL32:
        return float(_shortest_float32(f32(value)))
    return float(value)


def check_name(name: str) -> str:
    if not NAME_PATTERN.match(name):
        raise InvalidValue(f"{name!r} is not a parameter name (1-16 letters, digits or _)")
    return name


def parse_param_text(text: str) -> dict[str, str]:
    """Mission Planner .param text (`NAME,VALUE`; `NAME VALUE` and `NAME=VALUE` also accepted, `#` comments)."""
    wanted: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = LINE_PATTERN.match(line)
        if match is None:
            raise InvalidValue(f"line {number}: {line!r} is not 'NAME,VALUE'")
        name, value = match.groups()
        if name in wanted:
            raise InvalidValue(f"line {number}: {name} is given twice")
        wanted[name] = value
    return wanted
