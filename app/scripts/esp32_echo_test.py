#!/usr/bin/env python3
"""Send a line to the ESP32 over the UART and report what comes back (spec 4.9).

    swarm-run esp32_echo_test.py
    swarm-run esp32_echo_test.py --send '{"cmd":"info"}' --count 3

Works with any firmware: an echoing firmware (legacy heart_beat sketch answers "ESP32 got: <text>") gives PASS;
a firmware that only sends heartbeats or JSON events is reported as "link alive, no echo"; silence means
wiring/power/baud/firmware (exit 1). Refuses to run while a swarm service owns the port (run `swarm-stop`).
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import config, devices, serialline  # noqa: E402

EXIT_NO_DATA = 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--port", default=config.get("ESP32_PORT", "/dev/serial0"), help="UART device (default ESP32_PORT from drone.env)")
    p.add_argument("--baud", type=int, default=int(config.get("ESP32_BAUD", "115200")))
    p.add_argument("--send", default="swarm-echo-test", help="line to send (default 'swarm-echo-test')")
    p.add_argument("--count", type=int, default=3, help="how many times to send it (default 3)")
    p.add_argument("--listen", type=float, default=2.5, help="seconds to listen for unsolicited lines first (default 2.5)")
    p.add_argument("--wait", type=float, default=1.5, help="seconds to wait for a reply after each send (default 1.5)")
    return p.parse_args(argv)


def read_lines(reader: serialline.LineReader, seconds: float) -> list[str]:
    """Collect complete lines for `seconds`."""
    lines: list[str] = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        lines.extend(reader.poll())
    return lines


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    devices.require_free(args.port)

    import serial

    try:
        ser = serial.Serial(args.port, args.baud, timeout=0.2)
    except (OSError, serial.SerialException) as exc:
        print(f"ERROR: cannot open {args.port}: {exc}", file=sys.stderr)
        return 1

    with ser:
        print(f"{args.port} @ {args.baud} 8N1")
        ser.reset_input_buffer()
        reader = serialline.LineReader(ser)
        print(f"listening {args.listen:.1f} s for unsolicited lines ...")
        unsolicited = read_lines(reader, args.listen)
        for line in unsolicited:
            print(f"  heard: {line}")
        if not unsolicited:
            print("  (nothing)")

        echoes = other = 0
        for i in range(1, args.count + 1):
            ser.write((args.send + "\n").encode("utf-8"))
            ser.flush()
            print(f"[{i}/{args.count}] sent: {args.send}")
            replies = read_lines(reader, args.wait)
            for line in replies:
                is_echo = args.send in line
                echoes += is_echo
                other += not is_echo
                print(f"  {'ECHO' if is_echo else 'recv'}: {line}")
            if not replies:
                print("  (no reply)")

    heard = len(unsolicited) + other
    if echoes:
        print(f"PASS: {echoes} echo(es) of the sent line received")
        return 0
    if heard:
        print(f"LINK ALIVE, NO ECHO: {heard} line(s) heard but none contained the sent text "
              "(firmware without echo - heartbeat/JSON events only)")
        return 0
    print(f"NO DATA: nothing received on {args.port} @ {args.baud}. Check ESP32 power, TX/RX wiring (Pi GPIO14 -> ESP32 RX0, "
          "Pi GPIO15 <- ESP32 TX0), baud rate and that the firmware writes to UART0.")
    return EXIT_NO_DATA


if __name__ == "__main__":
    raise SystemExit(main())
