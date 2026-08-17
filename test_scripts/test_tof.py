import time
import numpy as np
from vl53l5cx_ctypes import VL53L5CX

sensor = VL53L5CX()

sensor.set_resolution(8 * 8)
sensor.set_ranging_frequency_hz(10)
sensor.start_ranging()

try:
    while True:
        if sensor.data_ready():
            data = sensor.get_data()
            arr = np.array(data.distance_mm)

            print(f"raw shape: {arr.shape}")  # sanity check, remove once confirmed

            grid = arr.reshape(8, 8)

            print("Distance grid (mm):")
            for row in grid:
                print(" ".join(f"{v:5d}" for v in row))
            print("-" * 50)

        time.sleep(0.3)
except KeyboardInterrupt:
    sensor.stop_ranging()
