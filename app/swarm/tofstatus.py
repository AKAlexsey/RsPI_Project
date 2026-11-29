"""VL53L5CX target-status codes, as defined by ST's ULD driver (UM2884) and used by the legacy test_tof_4x4.py."""

from __future__ import annotations

VALID = (5,)                  # range valid, 100% confidence
VALID_LOWER_CONFIDENCE = (6, 9)  # 6 = valid (wrap-around check not done), 9 = valid with large pulse (may be a merged target)
SUSPECT = (13,)               # target detected but data inconsistent: crosstalk / cover-glass reflection / multipath
NO_TARGET = 255

TEXT = {
    0: "range not updated",
    1: "signal too low",
    2: "target phase error",
    3: "sigma too high",
    4: "target consistency failed",
    5: "valid (100% confidence)",
    6: "valid, wrap-around check not done",
    7: "rate consistency failed",
    8: "signal rate too low for the range",
    9: "valid, large pulse (maybe merged targets)",
    10: "valid but no target at previous range",
    11: "measurement consistency failed",
    12: "target blurred by another one (sharpener)",
    13: "target found but INCONSISTENT - suspect: crosstalk / cover-glass reflection / multipath",
    255: "no target detected",
}

LEGEND = (
    "status 5 = valid (use these); 6/9 = valid, lower confidence; "
    "13 = target found but inconsistent (suspect crosstalk or a reflection - do not trust); 255 = no target"
)


def is_usable(status: int) -> bool:
    return status in VALID or status in VALID_LOWER_CONFIDENCE


def describe(status: int) -> str:
    return TEXT.get(status, f"status {status} (see ST UM2884)")
