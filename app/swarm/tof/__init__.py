"""swarm.tof - the ToF sensor array service (owns /dev/i2c-1). Run with `python -m swarm.tof`.

Modules: `config` (tof.yaml loader and validator), `geometry` (pure zone geometry, shared with the API), `sensors`
(the I2C / VL53L5CX hardware layer), `service` (the main loop and the bus topics). This file imports nothing on
purpose: `swarm.tof.config` and `swarm.tof.geometry` must load without zmq, smbus2 or the sensor driver.
"""

NAME = "tof"
