"""Swarm drone companion-computer software (iteration 1: Python, stubs for the service modules).

Keep this package import light: it is imported by shell helpers (swarm-status) and by the device test scripts.
Module boundaries (spec 1.3.4): comm (ESP32 link), tof (ToF array), fc (flight controller), logic (behaviour);
they talk to each other only through swarm.bus (ZeroMQ PUB/SUB), never through shared globals.
"""

__version__ = "0.1.0"
