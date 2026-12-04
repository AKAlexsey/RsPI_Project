"""Pure logic: the wanted file, the comparison with the FC's dump, the write order and the reboot patterns."""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from swarm.fcparams import values
from swarm.fcparams.client import SYSID_PARAMS, Param
from swarm.fcparams.errors import Refused, UsageError
from swarm.fcparams.settings import MAVLINK_SYSID_MAX, MAVLINK_SYSID_MIN


@dataclass(frozen=True)
class Entry:
    name: str
    ptype: int
    fc_value: float
    wanted: values.Number

    @property
    def in_sync(self) -> bool:
        return values.values_equal(self.ptype, self.fc_value, self.wanted)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": values.type_name(self.ptype),
            "fc": values.json_value(self.ptype, self.fc_value),
            "wanted": values.json_value(self.ptype, float(self.wanted)) if not isinstance(self.wanted, int) else self.wanted,
        }


def parse_wanted(text: str) -> dict[str, Any]:
    """JSON object (`{"NAME": value}`, written by the fc_params role) or Mission Planner `.param` text."""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise UsageError(f"the wanted file is not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise UsageError("the wanted JSON must be an object of NAME: value")
        return data
    try:
        return dict(values.parse_param_text(text))
    except values.InvalidValue as exc:
        raise UsageError(f"the wanted file: {exc}") from None


def check_wanted(wanted: Mapping[str, Any]) -> None:
    """Names and numbers that can never be valid are refused before the FC is even asked (exit 4)."""
    problems = []
    for name, raw in wanted.items():
        try:
            values.check_name(str(name))
            values.parse_number(raw)
        except values.InvalidValue as exc:
            problems.append(f"{name}: {exc}")
    if problems:
        raise Refused("invalid wanted value: " + "; ".join(problems), reason="invalid_value", invalid=problems)


def plan(wanted: Mapping[str, Any], fc: Mapping[str, Param]) -> list[Entry]:
    """Compare the wanted values with the FC's own list. A name the FC doesn't have refuses everything, as does any value
    that doesn't fit the FC's type (an integer parameter with 1.5, an INT8 with 300)."""
    check_wanted(wanted)
    unknown = sorted(name for name in wanted if name not in fc)
    if unknown:
        raise Refused(
            f"the FC has no parameter {', '.join(unknown)}: nothing is written (check the names against `fc-params dump`)",
            reason="unknown_parameter", unknown=unknown,
        )
    entries, problems = [], []
    for name in sorted(wanted):
        param = fc[name]
        try:
            normalised = values.normalise(param.ptype, wanted[name])
            if name in SYSID_PARAMS and not MAVLINK_SYSID_MIN <= normalised <= MAVLINK_SYSID_MAX:
                raise values.InvalidValue(f"vehicle id must be in {MAVLINK_SYSID_MIN}..{MAVLINK_SYSID_MAX}")
            entries.append(Entry(name, param.ptype, param.value, normalised))
        except values.InvalidValue as exc:
            problems.append(f"{name}: {exc}")
    if problems:
        raise Refused("invalid wanted value: " + "; ".join(problems), reason="invalid_value", invalid=problems)
    return entries


def differences(entries: Iterable[Entry]) -> list[Entry]:
    return [entry for entry in entries if not entry.in_sync]


def write_order(entries: Iterable[Entry]) -> list[Entry]:
    """By name, the vehicle id parameter (MAV_SYSID / SYSID_THISMAV) last: once it changes, the FC answers to the new id only."""
    return sorted(entries, key=lambda entry: (entry.name in SYSID_PARAMS, entry.name))


def reboot_required(names: Iterable[str], patterns: Iterable[str]) -> list[str]:
    patterns = tuple(patterns)
    return sorted(name for name in names if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns))


def format_dump(params: Mapping[str, Param]) -> str:
    """Mission Planner `.param` text: `NAME,VALUE`, sorted by name."""
    return "".join(f"{name},{values.format_value(params[name].ptype, params[name].value)}\n" for name in sorted(params))
