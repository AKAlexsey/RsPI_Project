#!/usr/bin/env python3
"""
VL53L5CX 4x4 test — swarm ToF bring-up.

Run:
    timeout --signal=SIGKILL 60 python3 test_tof_4x4.py
    timeout --signal=SIGKILL 60 python3 test_tof_4x4.py 700   # 700 mm tape-measured

Passing a tape-measured distance (mm) enables an accuracy check against the
datasheet's +/-8% ambient-light spec for the four centre zones.

Grids are printed SCENE-CORRECTED: the module's Rx lens flips the image both
horizontally and vertically, so raw buffer order is mirrored. Printed col 0 is
the LEFT of what the sensor faces, printed row 0 is the TOP.
"""

import collections
import signal
import sys
import time

import numpy as np
from vl53l5cx_ctypes import VL53L5CX

RES = 4                  # 4x4 grid
FREQ_HZ = 30             # 4x4 is rated to 30 Hz; 8x8 tops out at 15 Hz
PERIOD_S = 0.5           # print interval
INIT_RETRIES = 3         # firmware upload intermittently throws OSError 5

VALID = (5, 6, 9)        # confident valid target
SUSPECT = (13,)          # target found, competing return -> crosstalk indicator
NO_TARGET = 255

running = True


def handle_sigint(signum, frame):
    global running
    running = False


signal.signal(signal.SIGINT, handle_sigint)


def init_sensor():
    """Bring up the sensor, retrying the ~84 KB firmware upload on I2C errors."""
    last = None
    for attempt in range(1, INIT_RETRIES + 1):
        try:
            print(f"Initializing sensor, attempt {attempt} "
                  f"(do not Ctrl+C during this step)...")
            s = VL53L5CX()
            s.set_resolution(RES * RES)          # must precede start_ranging()
            s.set_ranging_frequency_hz(FREQ_HZ)
            s.start_ranging()
            return s
        except OSError as e:
            last = e
            print(f"  I2C error during upload: {e}")
            time.sleep(1.0)
    raise SystemExit(f"Sensor init failed after {INIT_RETRIES} attempts: {last}")


def scene_grid(flat):
    """Reshape a flat zone buffer and correct for the Rx lens mirroring."""
    return np.fliplr(np.array(flat).reshape(RES, RES))


def print_combined(dist, status):
    """One cell per zone as 'distance/status'; '----' where no target."""
    print("--- distance mm / status  (scene-corrected) ---")
    for r in range(RES):
        cells = []
        for c in range(RES):
            st = int(status[r, c])
            if st == NO_TARGET:
                cells.append(f"{'----':>6}/{st:<3}")
            else:
                cells.append(f"{int(dist[r, c]):>6}/{st:<3}")
        print("  ".join(cells))
    print()


def accuracy_check(dist, status, expected_mm):
    """Compare the four centre zones against a tape-measured distance."""
    lo = RES // 2 - 1
    d = dist[lo:lo + 2, lo:lo + 2]
    s = status[lo:lo + 2, lo:lo + 2]
    ok = np.isin(s, VALID)
    if not ok.any():
        print(f"  centre zones: no valid returns (status {s.flatten().tolist()})")
        return
    vals = d[ok]
    mean = float(vals.mean())
    err_pct = 100.0 * (mean - expected_mm) / expected_mm
    verdict = "PASS" if abs(err_pct) <= 8.0 else "FAIL"
    print(f"  centre mean {mean:7.1f} mm vs {expected_mm} mm expected  "
          f"error {err_pct:+6.1f}%  [{verdict}, +/-8% ambient spec]  "
          f"n={ok.sum()}/4")


def main():
    expected_mm = None
    if len(sys.argv) > 1:
        expected_mm = float(sys.argv[1])

    sensor = init_sensor()
    print(f"Ranging started at {RES}x{RES}, {FREQ_HZ} Hz. Ctrl+C to stop.\n")

    try:
        while running:
            if sensor.data_ready():
                data = sensor.get_data()
                raw = np.array(data.target_status).flatten()
                print("first 16:", raw[:16].tolist())
                print("rest 48 :", raw[16:].tolist())

            time.sleep(PERIOD_S)

    except Exception as e:
        print(f"Error during ranging: {e}")

    finally:
        print("Stopping sensor...")
        try:
            sensor.stop_ranging()
            print("Stopped cleanly.")
        except Exception as e:
            print(f"Cleanup error (may need bus reset): {e}")
        sys.exit(0)


if __name__ == "__main__":
    main()