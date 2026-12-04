"""Wi-Fi guard decision logic (spec 8.3): pure, no I/O, no clock reads, no MAVLink.

`GuardLogic.decide()` is called once per tick with everything it needs (mode, `now`, the last FC heartbeat, the ground-mode
jumper, the current rfkill state) and returns what Wi-Fi should be, which rfkill action to take and why.

Rules, in order of priority (`enforce`; `monitor` computes the same but never acts; `off` only unblocks):
  1. jumper fitted           -> Wi-Fi on (a warning if the FC is armed);
  2. jumper unreadable       -> treated as fitted: Wi-Fi on, an error is logged;
  3. no / stale heartbeat    -> Wi-Fi on (bench, FC unplugged, router down: never lock the developer out);
  4. armed                   -> Wi-Fi off immediately;
  5. disarmed                -> Wi-Fi back on only after `disarm_delay_s` of continuous disarmed heartbeats; before that the
                                previous state is kept, so an arm/disarm flicker never toggles the radio.
Why "on" wins every doubt: losing Wi-Fi in flight is a coexistence matter, a locked-out developer is not.
"""

from __future__ import annotations

from dataclasses import dataclass

OFF, MONITOR, ENFORCE = "off", "monitor", "enforce"
MODES = (OFF, MONITOR, ENFORCE)

WIFI_ON, WIFI_OFF = "on", "off"  # desired state of the radio

BLOCKED, UNBLOCKED, RFKILL_UNKNOWN = "blocked", "unblocked", "unknown"  # what rfkill says
ACTION_BLOCK, ACTION_UNBLOCK, ACTION_NONE = "block", "unblock", "none"

JUMPER_FITTED, JUMPER_NOT_FITTED, JUMPER_UNKNOWN = "fitted", "not_fitted", "unknown"

# Stable strings (no numbers in them): the daemon logs only when the desired state changes, and the state file shows them.
REASON_ARMED = "armed"
REASON_DISARMED = "disarmed long enough"
REASON_DISARM_WAIT = "disarmed, waiting for the disarm delay"
REASON_DISARMED_ON = "disarmed"
REASON_NO_HEARTBEAT = "no FC heartbeat yet"
REASON_HEARTBEAT_LOST = "FC heartbeat lost"
REASON_JUMPER = "ground-mode jumper fitted"
REASON_JUMPER_UNKNOWN = "ground-mode jumper unreadable, treated as fitted"
REASON_MODE_OFF = "mode off"
REASON_MODE_LEFT_ENFORCE = "mode left enforce"
REASON_STARTUP = "start"


@dataclass(frozen=True)
class Heartbeat:
    """The newest autopilot heartbeat: when it arrived (monotonic seconds) and its armed flag."""

    at: float
    armed: bool


@dataclass(frozen=True)
class Config:
    disarm_delay_s: float = 10.0
    heartbeat_timeout_s: float = 3.0


@dataclass(frozen=True)
class Decision:
    wifi: str  # WIFI_ON / WIFI_OFF: what the radio should be (monitor: what it would be)
    action: str  # ACTION_*: the rfkill call to make now
    reason: str
    changed: bool  # `wifi` differs from the previous tick (the daemon logs only on this)
    notice: tuple[str, str] | None = None  # (level, text), set only on the tick where the condition begins


class GuardLogic:
    def __init__(self, config: Config | None = None) -> None:
        self.config = config or Config()
        self._mode: str | None = None
        self._wifi = WIFI_ON
        self._disarmed_since: float | None = None
        self._notice_key: tuple[str, str] | None = None
        self._commanded: str | None = None  # last wifi state we sent to rfkill (used while rfkill state is unreadable)
        self._off_attempted = False  # off mode: one unblock per "found blocked" occurrence

    def decide(self, mode: str, now: float, heartbeat: Heartbeat | None, jumper: str, rfkill_state: str) -> Decision:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
        if jumper not in (JUMPER_FITTED, JUMPER_NOT_FITTED, JUMPER_UNKNOWN):
            raise ValueError(f"unknown jumper state {jumper!r}")
        if rfkill_state not in (BLOCKED, UNBLOCKED, RFKILL_UNKNOWN):
            raise ValueError(f"unknown rfkill state {rfkill_state!r}")

        left_enforce = self._mode == ENFORCE and mode != ENFORCE
        if mode != self._mode:
            self._wifi, self._disarmed_since, self._notice_key, self._commanded = WIFI_ON, None, None, None
            self._off_attempted = False
        self._mode = mode

        if mode == OFF:
            return self._decide_off(left_enforce, rfkill_state)

        previous = self._wifi
        wifi, reason, notice = self._evaluate(now, heartbeat, jumper)
        self._wifi = wifi
        changed = wifi != previous
        notice = self._new_notice(notice)

        if mode == MONITOR:
            action = ACTION_NONE
            if left_enforce and rfkill_state != UNBLOCKED:
                action, reason = ACTION_UNBLOCK, REASON_MODE_LEFT_ENFORCE  # spec 8.3: leaving enforce restores Wi-Fi
            return Decision(wifi, action, reason, changed, notice)

        return Decision(wifi, self._enforce_action(wifi, rfkill_state), reason, changed, notice)

    # ---- off: never blocks; finding Wi-Fi blocked (or just having left enforce) unblocks once ----
    def _decide_off(self, left_enforce: bool, rfkill_state: str) -> Decision:
        if rfkill_state == UNBLOCKED:
            self._off_attempted = False
        action, reason = ACTION_NONE, REASON_MODE_OFF
        if left_enforce and rfkill_state != UNBLOCKED:
            action, reason, self._off_attempted = ACTION_UNBLOCK, REASON_MODE_LEFT_ENFORCE, True
        elif rfkill_state == BLOCKED and not self._off_attempted:
            action, self._off_attempted = ACTION_UNBLOCK, True
        return Decision(WIFI_ON, action, reason, False)

    # ---- monitor / enforce: the desired radio state ----
    def _evaluate(self, now: float, heartbeat: Heartbeat | None, jumper: str) -> tuple[str, str, tuple[str, str] | None]:
        fresh = heartbeat is not None and now - heartbeat.at <= self.config.heartbeat_timeout_s
        armed = bool(fresh and heartbeat is not None and heartbeat.armed)

        # The disarmed streak depends on the FC alone, not on the jumper: a jumper that is removed later must not restart it.
        if not fresh or armed:
            self._disarmed_since = None
        elif self._disarmed_since is None:
            self._disarmed_since = now

        if jumper == JUMPER_FITTED:
            notice = ("warning", "ground-mode jumper fitted while armed: Wi-Fi forced on") if armed else None
            return WIFI_ON, REASON_JUMPER, notice
        if jumper == JUMPER_UNKNOWN:
            return WIFI_ON, REASON_JUMPER_UNKNOWN, ("error", "ground-mode jumper unreadable: treated as fitted, Wi-Fi stays on")
        if not fresh:
            return WIFI_ON, (REASON_NO_HEARTBEAT if heartbeat is None else REASON_HEARTBEAT_LOST), None
        if armed:
            return WIFI_OFF, REASON_ARMED, None
        assert self._disarmed_since is not None
        if now - self._disarmed_since >= self.config.disarm_delay_s:
            return WIFI_ON, REASON_DISARMED, None
        # Inside the delay: keep what we had (off after an arming, on if it never went off).
        return self._wifi, (REASON_DISARM_WAIT if self._wifi == WIFI_OFF else REASON_DISARMED_ON), None

    def _new_notice(self, notice: tuple[str, str] | None) -> tuple[str, str] | None:
        if notice is None:
            self._notice_key = None
            return None
        if notice == self._notice_key:
            return None
        self._notice_key = notice
        return notice

    def _enforce_action(self, wifi: str, rfkill_state: str) -> str:
        want = ACTION_BLOCK if wifi == WIFI_OFF else ACTION_UNBLOCK
        if rfkill_state == BLOCKED:
            action = ACTION_UNBLOCK if wifi == WIFI_ON else ACTION_NONE
        elif rfkill_state == UNBLOCKED:
            action = ACTION_BLOCK if wifi == WIFI_OFF else ACTION_NONE
        else:
            # State unreadable: act only when the wanted state differs from the one we commanded last, never every tick.
            action = want if self._commanded != wifi else ACTION_NONE
        if action != ACTION_NONE:
            self._commanded = wifi
        return action
