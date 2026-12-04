"""Wi-Fi flight guard (spec section 8): switch the Pi's Wi-Fi off while the FC is armed.

Modules: logic (pure decisions), rfkill / jumper / mavsource (the three hardware adapters), settings, state,
daemon (`python -m swarm.wifi_guard`, unit swarm-wifi-guard.service), cli (`wifi-guard off|monitor|enforce|status`).
Keep this package import light: `pymavlink` and `gpiod` are imported inside the adapters, not here.
"""
