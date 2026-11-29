#!/usr/bin/env python3
"""Print the JSON events the ESP32 sends over the UART, one per line (spec 4.9).

    swarm-run esp32_monitor.py                 # until Ctrl+C
    swarm-run esp32_monitor.py --duration 5    # for 5 seconds
    swarm-run esp32_monitor.py --raw           # also show the lines that are not JSON (ROM banner, plain text)

Non-JSON lines are ignored (counted on stderr at the end). Refuses to run while a swarm service owns the port.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import signal
import sys
import time
from datetime import datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import config, devices, serialline  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--port", default=config.get("ESP32_PORT", "/dev/serial0"), help="UART device (default ESP32_PORT from drone.env)")
    p.add_argument("--baud", type=int, default=int(config.get("ESP32_BAUD", "115200")))
    p.add_argument("--duration", type=float, default=0.0, help="stop after this many seconds (default 0 = until Ctrl+C)")
    p.add_argument("--raw", action="store_true", help="print non-JSON lines too, prefixed with '# '")
    p.add_argument("--timestamps", action="store_true", help="prefix each line with the local time")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    devices.require_free(args.port)

    import serial

    stop = False

    def on_signal(*_: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    try:
        ser = serial.Serial(args.port, args.baud, timeout=0.5)
    except (OSError, serial.SerialException) as exc:
        print(f"ERROR: cannot open {args.port}: {exc}", file=sys.stderr)
        return 1

    events = ignored = 0
    end = time.monotonic() + args.duration if args.duration > 0 else None
    print(f"# monitoring {args.port} @ {args.baud} (JSON lines only){'' if end else ', Ctrl+C to stop'}", file=sys.stderr)
    with ser:
        ser.reset_input_buffer()
        reader = serialline.LineReader(ser)
        while not stop and (end is None or time.monotonic() < end):
            for text in reader.poll():
                event = serialline.parse_json_line(text)
                stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3] + " " if args.timestamps else ""
                if event is None:
                    ignored += 1
                    if args.raw:
                        print(f"{stamp}# {text}", flush=True)
                    continue
                events += 1
                print(f"{stamp}{json.dumps(event, separators=(',', ':'))}", flush=True)
    print(f"# {events} JSON event(s), {ignored} non-JSON line(s) ignored", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
