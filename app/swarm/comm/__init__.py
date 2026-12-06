"""swarm.comm - `swarm-comm`, the ESP32 mesh gateway (owns /dev/serial0). Run with `python -m swarm.comm`.

The bus namespace is `esp32` (docs/contracts/swarm_bus.md §8), not `comm`.

Modules: `settings` (env file knobs, validated), `uart` (the UART v2 client: commands, peer parts, payload conversions),
`state` (the drone state v1 builder, pure), `service` (the main loop, topics and commands). This file imports nothing on
purpose: `swarm.comm.settings`, `uart` and `state` must load without zmq or pyserial.
"""

NAME = "esp32"  # the bus namespace; the systemd unit is swarm-comm
