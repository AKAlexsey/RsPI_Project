"""swarm-wifi-guard.service: `python -m swarm.wifi_guard` (spec 8).

Every tick (`poll_s`): send the onboard-computer heartbeat once per second, read the newest autopilot heartbeat, read the jumper and the
rfkill state, let `GuardLogic` decide, apply the action, write the state file. Everything hardware-facing is injected, so the
loop runs on the laptop against fakes (tests/test_wifi_guard_daemon.py).

Logging goes to journald through stderr and stays low-volume: the start line, every change of the wanted Wi-Fi state, every
rfkill call, and each warning/error once when its condition begins.
"""

from __future__ import annotations

import datetime
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from swarm.wifi_guard import logic, settings as settings_mod
from swarm.wifi_guard.jumper import Jumper
from swarm.wifi_guard.logic import ACTION_BLOCK, ACTION_NONE, ACTION_UNBLOCK, ENFORCE, MONITOR, OFF, WIFI_OFF, Decision, Heartbeat
from swarm.wifi_guard.mavsource import MavlinkSource
from swarm.wifi_guard.rfkill import Rfkill, RfkillError
from swarm.wifi_guard.state import StateWriter

HEARTBEAT_INTERVAL_S = 1.0
NAME = "swarm.wifi_guard"


def iso_now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


class Guard:
    def __init__(self, mode: str, config: logic.Config, source: Any, jumper: Any, rfkill: Any, writer: Any, *,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 stamp: Callable[[], str] = iso_now, log: logging.Logger | None = None) -> None:
        self.mode = mode
        self.logic = logic.GuardLogic(config)
        self.source, self.jumper, self.rfkill, self.writer = source, jumper, rfkill, writer
        self.clock, self.wall, self.stamp = clock, wall, stamp
        self.log = log or logging.getLogger(NAME)
        self._heartbeat: Heartbeat | None = None
        self._next_beat = 0.0
        self._last_transition: dict[str, Any] | None = None
        self._last_errors: dict[str, str] = {}

    # ---- one tick ----
    def tick(self) -> Decision:
        now = self.clock()
        if now >= self._next_beat:
            self.source.beat()
            self._next_beat = now + HEARTBEAT_INTERVAL_S
        armed = self.source.poll()
        if armed is not None:
            self._heartbeat = Heartbeat(at=now, armed=armed)

        jumper = self.jumper.read()
        self._note_error("jumper", getattr(self.jumper, "last_error", ""))
        self._note_error("mavlink", getattr(self.source, "last_error", ""))
        before = self.rfkill.state()
        decision = self.logic.decide(self.mode, now, self._heartbeat, jumper, before)

        if decision.notice is not None:
            level, text = decision.notice
            self.log.log(logging.ERROR if level == "error" else logging.WARNING, "%s", text)
        applied = self._apply(decision) if decision.action != ACTION_NONE else False
        self._log_change(decision)
        if decision.changed or applied:
            self._last_transition = {"wifi": decision.wifi, "reason": decision.reason, "at": self.stamp(),
                                     "applied": applied, "action": decision.action if applied else ACTION_NONE}

        after = self.rfkill.state() if applied else before
        self.writer.write({
            "mode": self.mode,
            "armed": None if self._heartbeat is None else self._heartbeat.armed,
            "heartbeat_age_s": None if self._heartbeat is None else round(now - self._heartbeat.at, 1),
            "jumper": jumper,
            "wifi": after,
            "wifi_wanted": decision.wifi,
            "reason": decision.reason,
            "last_transition": self._last_transition,
            "updated": round(self.wall(), 1),
        }, now)
        return decision

    def _apply(self, decision: Decision) -> bool:
        try:
            if decision.action == ACTION_BLOCK:
                self.rfkill.block()
            elif decision.action == ACTION_UNBLOCK:
                self.rfkill.unblock()
        except RfkillError as exc:
            self._note_error("rfkill", str(exc))
            return False
        self._last_errors.pop("rfkill", None)
        self.log.info("rfkill %s wifi (%s)", decision.action, decision.reason)
        return True

    def _log_change(self, decision: Decision) -> None:
        if not decision.changed:
            return
        if self.mode == MONITOR:
            verb = "block" if decision.wifi == WIFI_OFF else "unblock"
            self.log.info("would %s wifi: %s", verb, decision.reason)
        else:
            self.log.info("wifi wanted %s: %s", decision.wifi, decision.reason)

    def _note_error(self, key: str, message: str) -> None:
        """Log an adapter error once per distinct message (a missing router would otherwise log every tick)."""
        if not message:
            self._last_errors.pop(key, None)
        elif self._last_errors.get(key) != message:
            self._last_errors[key] = message
            self.log.error("%s: %s", key, message)

    # ---- stop ----
    def shutdown(self) -> None:
        """Enforce mode leaves Wi-Fi on when it stops (ExecStopPost does the same; this covers a stop from the signal handler)."""
        if self.mode == ENFORCE:
            try:
                self.rfkill.unblock()
                self.log.info("stopping: wifi unblocked")
            except RfkillError as exc:
                self.log.error("stopping: cannot unblock wifi: %s", exc)
        self.source.close()
        self.jumper.close()


def run_loop(guard: Guard, stop: threading.Event, poll_s: float, log: logging.Logger) -> None:
    """Tick until `stop` is set; a failing tick is logged and the loop goes on; the guard is shut down on the way out."""
    failing = False
    try:
        while not stop.is_set():
            try:
                guard.tick()
                failing = False
            except Exception:  # noqa: BLE001 - a bug in one tick must not stop the guard; systemd would restart it anyway
                if not failing:  # one traceback per outage, not one per tick
                    log.exception("tick failed")
                failing = True
            stop.wait(poll_s)
    finally:
        guard.shutdown()


def read_mode(path: str, log: logging.Logger) -> str:
    mode = settings_mod.read_mode(path)
    if mode is None:
        log.error("%s is missing or not one of off/monitor/enforce: running as off (Wi-Fi is never blocked)", path)
        return OFF
    return mode


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    log = logging.getLogger(NAME)
    try:
        cfg = settings_mod.resolve(environ)
    except settings_mod.SettingsError as exc:
        log.error("settings: %s", exc)
        return 2

    mode = read_mode(cfg.mode_file, log)
    guard = Guard(
        mode, cfg.logic_config, MavlinkSource(cfg.mavlink_host, cfg.mavlink_port), Jumper(cfg.gpio_chip, cfg.jumper_gpio),
        Rfkill(cfg.rfkill_binary, cfg.rfkill_type), StateWriter(cfg.state_file, on_error=log.error), log=log,
    )
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    log.info("started: mode=%s mavlink=udpout:%s:%d jumper=GPIO%d on %s disarm_delay=%gs heartbeat_timeout=%gs poll=%gs",
             mode, cfg.mavlink_host, cfg.mavlink_port, cfg.jumper_gpio, cfg.gpio_chip, cfg.disarm_delay_s,
             cfg.heartbeat_timeout_s, cfg.poll_s)
    run_loop(guard, stop, cfg.poll_s, log)
    log.info("stopped")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
