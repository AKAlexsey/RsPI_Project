import time
import signal
import sys
import os
import numpy as np
import collections
from vl53l5cx_ctypes import VL53L5CX

running = True

def handle_sigint(signum, frame):
    global running
    running = False

# Catch Ctrl+C as a flag, not a raised exception mid-ctypes-call
signal.signal(signal.SIGINT, handle_sigint)

print("Initializing sensor (do not Ctrl+C during this step)...")
sensor = VL53L5CX()
sensor.set_resolution(8 * 8)
sensor.set_ranging_frequency_hz(10)
sensor.start_ranging()
print("Ranging started. Press Ctrl+C to stop cleanly.")

def print_grid(name, grid, fmt="{:5d}"):
    print(f"--- {name} ---")
    for row in grid:
        print(" ".join(fmt.format(v) for v in row))
    print()

try:
    while running:
        if sensor.data_ready():
            data = sensor.get_data()
            print("Total data length: ", np.array(data.distance_mm).shape)
            dist   = np.fliplr(np.array(data.distance_mm).reshape(8, 8))
            status = np.fliplr(np.array(data.target_status).reshape(8, 8))
            masked = np.where(status == 255, -1, dist)

            print("status counts:", collections.Counter(status.flatten().tolist()))

            print_grid("Status grid", status)
            print_grid("Distance (255 blanked)", masked)
            print("=" * 60)

        time.sleep(0.5)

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
