#!/usr/bin/env python3
"""Measure the `fc.*` topics of swarm-fc on the bus: message count, rate and the longest gap per topic (read-only).

    swarm-run fc_bus_rates.py                    # 60 s, a table of every fc.* topic
    swarm-run fc_bus_rates.py --seconds 10 --sample
    swarm-run fc_bus_rates.py --json             # the same as one JSON object

It only subscribes to the telemetry of the drone it runs on (contract docs/contracts/swarm_bus.md §4.1); it sends nothing, to the bus
or to the FC, so it is safe while the services run. Run it on the Pi. A topic that the service never published shows as `absent`
(expected for `fc.lidar_altitude` / `fc.flow` / `fc.gps` while the FC has no such sensor). `--sample` also prints the first payload of
each topic. Exit 0 when at least one message arrived, 1 when nothing arrived (is swarm-fc running?), 2 on bad usage.
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys
import time
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import bus  # noqa: E402

NAMESPACE = "fc"
PREFIX = "fc."
# The topics of contract §4.1, in the order of the table; others that show up are listed after them.
KNOWN_TOPICS = ("fc.status", "fc.attitude", "fc.local_position", "fc.lidar_altitude", "fc.flow", "fc.battery", "fc.gps", "fc.event",
                "fc.service")
EXIT_OK = 0
EXIT_NOTHING = 1
EXIT_USAGE = 2


class RateStats:
    """Arrival times per topic (any clock, in seconds); `summary` is the table. Pure, so it is tested without a bus."""

    def __init__(self) -> None:
        self.times: dict[str, list[float]] = {}
        self.samples: dict[str, Any] = {}

    def add(self, topic: str, at: float, payload: Any = None) -> None:
        self.times.setdefault(topic, []).append(at)
        self.samples.setdefault(topic, payload)

    def summary(self, duration_s: float, expected: tuple[str, ...] = KNOWN_TOPICS) -> list[dict[str, Any]]:
        rows = []
        for topic in list(expected) + sorted(set(self.times) - set(expected)):
            stamps = self.times.get(topic, [])
            gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
            rows.append({
                "topic": topic,
                "count": len(stamps),
                "hz": round(len(stamps) / duration_s, 2) if duration_s > 0 else 0.0,
                "max_gap_s": round(max(gaps), 3) if gaps else None,
            })
        return rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--seconds", type=float, default=60.0, help="how long to listen (default 60)")
    p.add_argument("--sample", action="store_true", help="print the first payload of every topic after the table")
    p.add_argument("--json", action="store_true", help="print one JSON object instead of the table")
    ns = p.parse_args(argv)
    if not math.isfinite(ns.seconds) or ns.seconds <= 0:
        p.error("--seconds must be > 0")
    return ns


def collect(seconds: float, clock=time.monotonic) -> tuple[RateStats, float]:
    stats = RateStats()
    with bus.Subscriber(NAMESPACE, topics=[PREFIX]) as sub:
        start = clock()
        end = start + seconds
        while (now := clock()) < end:
            got = sub.recv(max(1, min(200, int((end - now) * 1000))))
            if got is not None:
                stats.add(got[0], clock(), got[1])
        return stats, clock() - start


def format_table(rows: list[dict[str, Any]], duration_s: float) -> str:
    lines = [f"fc.* topics over {duration_s:.1f} s", f"{'topic':<20}{'count':>7}{'Hz':>9}{'max gap (s)':>14}"]
    for row in rows:
        if row["count"] == 0:
            lines.append(f"{row['topic']:<20}{0:>7}{'absent':>9}{'-':>14}")
        else:
            gap = f"{row['max_gap_s']:.3f}" if row["max_gap_s"] is not None else "-"
            lines.append(f"{row['topic']:<20}{row['count']:>7}{row['hz']:>9.2f}{gap:>14}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    try:
        stats, elapsed = collect(ns.seconds)
    except Exception as exc:  # noqa: BLE001 - e.g. no /run/swarm on a machine that is not the drone
        print(f"ERROR: cannot listen on the bus: {exc}", file=sys.stderr)
        return EXIT_USAGE
    rows = stats.summary(elapsed)
    if ns.json:
        print(json.dumps({"seconds": round(elapsed, 2), "topics": rows, "samples": stats.samples if ns.sample else None}, sort_keys=True))
    else:
        print(format_table(rows, elapsed))
        if ns.sample:
            for topic in [r["topic"] for r in rows if r["count"]]:
                print(f"\n{topic}: {json.dumps(stats.samples[topic], sort_keys=True)}")
    return EXIT_OK if stats.times else EXIT_NOTHING


if __name__ == "__main__":
    raise SystemExit(main())
