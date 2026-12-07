"""swarm-comm: the ESP32 mesh gateway (bus namespace `esp32`; contract docs/contracts/swarm_bus.md §6-§8, §8.1;
UART protocol docs/contracts/esp32_uart_protocol.md v2).

One loop in the main thread does everything: read the UART (at most one short port timeout), answer commands
(`CommandServer.poll(0)`), read the `fc.*` topics of this drone, then run the timers.

**Link phases** (`CommService.phase`):

    closed   no port (never opened, or lost); reopened with a backoff of 1 s up to 10 s. The service never crash-loops.
    info     `info` is being asked (3 tries of 1 s, then every 2 s for as long as the ESP32 stays silent)
    config   `mesh_config` was sent with the configured knobs; waiting for the effective values
    up       the normal state: `peers` every 1 s, `set_state` at `state_hz`, events published

Every unsolicited `hello` (an ESP32 reset), a link silent for over 10 s (the firmware sends `status` every 5 s; three unanswered
`info` probes), or an `uptime` that went backwards starts again at `info`: `mesh_config` is not stored in the firmware, so it is
sent after every reset. Requests in flight are answered `device_unavailable`.

**Topics** (all with `v`, `ts_ms`; units converted, see `swarm.comm.uart`): `esp32.link`, `esp32.peers`, `esp32.rx` (with `to`),
`esp32.peer_state`, `esp32.tx`, `esp32.status`, `esp32.service`. **Commands:** `send` (a DEFERRED reply with `{"seq"}` when the
firmware's `sent` line arrives, never blocks the loop, no retries here) and `peers`, plus the common ones.

**State broadcast:** every `1/state_hz` s the drone state v1 (`swarm.comm.state`) goes out as UART `set_state`, only while the link
is up, the firmware has the mesh and its id is set (and equals DRONE_ID when that is known). The firmware stops broadcasting by
itself when the Pi stops sending (`state_max_age_ms`).

**`esp32.service`:** `ok` = link up, proto 2 with mesh, id == DRONE_ID; `degraded` = no ESP32 answer, no mesh, an empty or
mismatching id, a `dup_id`, a rejected `mesh_config` or a setting problem; `error` = the port cannot be opened (or a setting cannot be
parsed). `swarm-comm` never writes the id: that is `esp32ctl set-id` (or the role).

**UWB (track E: U5, docs/contracts/uwb_ranging.md §6-§7):** when `info.caps` has `"uwb"`, every (re)initialisation sends `uwb_config`
with all §5 fields from the settings right after the `mesh_config` answer; the firmware does not store it. A firmware whose
`status.uwb.state` turns `ready`/`ranging` while the link has no `"uwb"` cap gets one new `info` (at most every `late_info_s`), and
`uwb_config` follows once the cap is there. `ranges` lines become `esp32.ranges`; `status.uwb` is added to `esp32.status` when the
firmware sends it. UWB never makes `esp32.service` `error` and never restarts the mesh initialisation: it only adds `degraded`
reasons (a rejected or unanswered `uwb_config`; a missing module when `ESP32_UWB_REQUIRE` is set). A firmware without `"uwb"` sees
no UWB traffic at all.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from swarm import bus, runtime
from swarm import config as env_config
from swarm.comm import NAME, settings as settings_mod, state as state_mod, uart as uart_mod
from swarm.comm.settings import CommSettings, SettingsError
from swarm.comm.uart import PortError, Uart
from swarm.esp32 import protocol

VERSION = "1.0.0"
LOGGER = "swarm.comm"
PHASES = ("closed", "info", "config", "up")

log = logging.getLogger(LOGGER)


@dataclass(frozen=True)
class Timings:
    """Every timing of the service in one place. The defaults are the contract values; the tests shorten them."""

    info_try_s: float = 1.0  # one try of `info` (the device answers within 500 ms)
    info_tries: int = 3  # then the ESP32 counts as silent and `info` is repeated every `down_retry_s`
    down_retry_s: float = 2.0
    config_try_s: float = 1.0  # `mesh_config` is answered within 200 ms
    config_tries: int = 3
    silent_s: float = 10.0  # no line at all for this long (the firmware sends `status` every 5 s): probe with `info`
    probe_s: float = 2.0
    probe_tries: int = 3
    peers_s: float = 1.0  # the `peers` request period (and the publish period of `esp32.peers`)
    peers_min_gap_s: float = 0.2  # an extra request after a `peer` event, at most this often
    link_s: float = 5.0  # `esp32.link` is also published at this period
    service_s: float = 1.0  # `esp32.service`
    send_timeout_s: float = 1.0  # a `send` waits this long for the `sent` line
    abandoned_keep_s: float = 10.0  # a late `sent` of a timed-out request is recognised (and dropped) for this long
    reopen_min_s: float = 1.0
    reopen_max_s: float = 10.0
    uptime_slack_s: float = 2.0  # an `uptime_ms` this far below what we expect means an unnoticed reset
    dup_id_hold_s: float = 30.0  # `degraded` for this long after the last `dup_id` event
    log_interval_s: float = 30.0  # the same warning at most this often
    uwb_try_s: float = 1.0  # `uwb_config` is answered within 1 s (uwb_ranging.md §6.1); the second try goes out after this
    uwb_tries: int = 2  # one retry, then `degraded` ("uwb_config not answered"); the mesh initialisation is never restarted
    late_info_s: float = 5.0  # a late "uwb" capability is looked for with `info` at most this often
    max_wait_ms: int = 20  # the longest idle wait of the loop when the port is closed


@dataclass
class Pending:
    """A `send` command waiting for its `sent` line."""

    request: bus.Request
    to: str
    deadline: float


class FcFeed:
    """The latest `fc.status`, `fc.lidar_altitude` and `fc.battery` payloads of this drone (a SUB socket, read without blocking)."""

    def __init__(self, subscriber: bus.Subscriber | None) -> None:
        self.subscriber = subscriber
        self.latest: dict[str, Any] = {}

    def poll(self, limit: int = 64) -> None:
        if self.subscriber is None:
            return
        for _ in range(limit):
            try:
                message = self.subscriber.recv(0)
            except (ValueError, UnicodeDecodeError):  # not a bus message: skip it
                continue
            if message is None:
                return
            topic, payload = message
            if topic in state_mod.STALE_AFTER_MS and isinstance(payload, dict):
                self.latest[topic] = payload

    def close(self) -> None:
        if self.subscriber is not None:
            self.subscriber.close()


class CommService:
    """The service logic. `opener` opens the UART (`Uart.open` in production); `publisher` and `server` are the bus objects."""

    def __init__(
        self,
        settings: CommSettings | None,
        fatal: str | None,
        opener: uart_mod.Opener,
        publisher: Any,
        server: Any = None,
        fc: FcFeed | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        timings: Timings | None = None,
    ) -> None:
        self.settings = settings
        self.fatal = fatal  # a setting that cannot be parsed: `error`, no port
        self.opener = opener
        self.publisher = publisher
        self.server = server
        self.fc = fc or FcFeed(None)
        self.clock = clock
        self.t = timings or Timings()
        self.started = clock()
        self.seq = 0  # esp32.service
        # the port and the link
        self.uart: Uart | None = None
        self.port_error: str | None = None
        self.backoff_s = self.t.reopen_min_s
        self.next_open = 0.0
        self.phase = "closed"
        self.ever_up = False
        self.tries = 0
        self.try_deadline = 0.0
        self.last_rx = self.started
        self.probes = 0
        self.next_probe = 0.0
        # what the ESP32 said
        self.info: dict[str, Any] | None = None
        self.mesh = False
        self.effective: dict[str, Any] | None = None
        self.config_problem: str | None = None
        self.dup_id: tuple[str, float] | None = None
        # track E: U5 - UWB (all of it is forgotten with the link, `_link_down`)
        self.uwb_rid: int | None = None  # the `uwb_config` request in flight
        self.uwb_tries = 0
        self.uwb_deadline = 0.0
        self.uwb_effective: dict[str, Any] | None = None
        self.uwb_problem: str | None = None  # `uwb_config` rejected or never answered
        self.uwb_state: str | None = None  # `status.uwb.state`, or "absent" after `no_uwb`
        self.late_rid: int | None = None  # the `info` asked because the UWB module turned up late
        self.last_late_info = -1e9
        self.uptime_base: tuple[float, float] | None = None  # (uptime_s, clock) at the last report
        # requests in flight
        self._rid = 0
        self.info_rid: int | None = None
        self.config_rid: int | None = None
        self.pending: dict[int, Pending] = {}
        self.abandoned: dict[int, float] = {}
        # the peer table
        self.parts = uart_mod.PeerParts()
        self.table: list[dict[str, Any]] | None = None
        self.next_peers = 0.0
        self.last_peers_request = -1e9
        self.next_empty_peers = 0.0
        # timers
        self.next_service = 0.0
        self.next_link = 0.0
        self.next_state = 0.0
        self.last_link_key: tuple | None = None
        self.outbox: list[tuple[str, dict[str, Any]]] = []
        self.log_times: dict[str, float] = {}
        self.dropped = {"early": 0, "malformed": 0, "late_sent": 0, "unknown": 0}
        if fatal:
            log.error("bad settings, the port stays closed (fix the env file and restart swarm-comm): %s", fatal)
        elif settings is not None:
            for problem in settings.problems:
                log.warning("setting problem: %s", problem)

    # ---------------------------------------------------------------------------------------------- helpers

    def _rate_limited(self, key: str, now: float) -> bool:
        """True when `key` may be logged now (and records it)."""
        last = self.log_times.get(key)
        if last is not None and now - last < self.t.log_interval_s:
            return False
        if len(self.log_times) > 256:
            self.log_times.clear()
        self.log_times[key] = now
        return True

    def _new_rid(self) -> int:
        self._rid = self._rid % 0x7FFFFFFF + 1  # 1 .. 2^31-1
        return self._rid

    def _publish(self, topic: str, payload: dict[str, Any]) -> None:
        self.publisher.publish(topic, {"v": bus.CONTRACT_VERSION, "ts_ms": bus.now_ms(), **payload})

    def _reply(self, pending: Pending, result: dict[str, Any]) -> None:
        if self.server is not None:
            self.server.reply(pending.request, result)

    def _reply_error(self, pending: Pending, code: str, msg: str) -> None:
        if self.server is not None:
            self.server.reply_error(pending.request, code, msg)

    @property
    def drone_id(self) -> str | None:
        return self.settings.drone_id if self.settings is not None else None

    @property
    def esp_id(self) -> str:
        return str(self.info.get("id") or "") if self.info else ""

    # ---------------------------------------------------------------------------------------------- the loop

    def step(self) -> None:
        """One pass of the loop; idle time is spent in the port read (or, with no port, in `server.poll`)."""
        now = self.clock()
        self._ensure_port(now)
        if self.uart is not None:
            for event in self._read(now):
                self._safely(self._handle, event, now)
        idle_ms = 0 if self.uart is not None else self._idle_ms(now)
        if self.server is not None:
            self.server.poll(idle_ms)  # also sends the replies queued by the events above, before their `esp32.tx`
        elif idle_ms:
            time.sleep(idle_ms / 1000.0)
        self._flush_outbox()
        self.fc.poll()
        self._safely(self._timers, self.clock())

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.step()

    def _safely(self, fn: Callable[..., None], *args: Any) -> None:
        try:
            fn(*args)
        except PortError as exc:
            self._port_lost(self.clock(), str(exc))
        except Exception:  # noqa: BLE001 - a bug on one line or in one timer must cost that line, never the service
            if self._rate_limited(f"bug:{fn.__name__}", self.clock()):
                log.exception("unexpected error in %s (continuing)", fn.__name__)

    def _idle_ms(self, now: float) -> int:
        due = [self.next_service, self.next_link, self.next_open]
        return max(0, min(self.t.max_wait_ms, int((min(due) - now) * 1000) + 1))

    def _flush_outbox(self) -> None:
        outbox, self.outbox = self.outbox, []
        for topic, payload in outbox:
            self._publish(topic, payload)

    # ---------------------------------------------------------------------------------------------- the port

    def _ensure_port(self, now: float) -> None:
        if self.uart is not None or self.fatal or self.settings is None or now < self.next_open:
            return
        try:
            self.uart = self.opener()
        except PortError as exc:
            first = self.port_error is None
            self.port_error = str(exc)
            if first or self._rate_limited("open", now):
                log.error("%s (retrying, backoff %.0f s)", exc, self.backoff_s)
            self.next_open = now + self.backoff_s
            self.backoff_s = min(self.backoff_s * 2, self.t.reopen_max_s)
            self._set_phase("closed", now)
            return
        if self.port_error is not None:
            log.info("%s is open again", self.settings.port)
        else:
            log.info("opened %s at %d baud", self.settings.port, self.settings.baud)
        self.port_error = None
        self.backoff_s = self.t.reopen_min_s
        self._begin_init(now, "port opened")

    def _read(self, now: float) -> list[dict[str, Any]]:
        try:
            return self.uart.poll()  # type: ignore[union-attr]
        except PortError as exc:
            self._port_lost(now, str(exc))
            return []

    def _port_lost(self, now: float, why: str) -> None:
        if self.uart is None:
            return
        log.error("lost the port %s: %s (reopening)", self.settings.port if self.settings else "?", why)
        try:
            self.uart.close()
        finally:
            self.uart = None
        self.port_error = why
        self.next_open = now + self.backoff_s
        self.backoff_s = min(self.backoff_s * 2, self.t.reopen_max_s)
        self._link_down(now, "the port was lost")
        self._set_phase("closed", now)

    # ---------------------------------------------------------------------------------------------- the link

    def _set_phase(self, phase: str, now: float) -> None:
        if phase != self.phase:
            self.phase = phase
            if phase != "up":
                self._empty_peers(now)

    def _link_down(self, now: float, why: str) -> None:
        """The ESP32's state is gone (reset, silence, port): forget it, fail what was waiting for it."""
        self.info = None
        self.mesh = False
        self.effective = None
        self.config_problem = None
        self.dup_id = None
        self.uptime_base = None
        self.info_rid = self.config_rid = None
        self.uwb_rid = self.late_rid = None
        self.uwb_effective = self.uwb_problem = self.uwb_state = None
        self.parts = uart_mod.PeerParts()
        self.table = None
        for pending in list(self.pending.values()):
            self._reply_error(pending, "device_unavailable", f"the ESP32 link went down ({why})")
        self.pending.clear()
        self.abandoned.clear()
        self._empty_peers(now)
        self._publish_link(now)  # connected: false right away

    def _begin_init(self, now: float, why: str) -> None:
        """Start again at `info` (start-up, an ESP32 reset, a silent link)."""
        self._link_down(now, why)
        self.phase = "info"
        self.tries = 0
        self.probes = 0
        self.last_rx = now
        self._send_info(now)

    def _send_info(self, now: float) -> None:
        self.info_rid = self._new_rid()
        self.tries += 1
        interval = self.t.info_try_s if self.tries <= self.t.info_tries else self.t.down_retry_s
        self.try_deadline = now + interval
        self.uart.send("info", rid=self.info_rid)  # type: ignore[union-attr]

    def _send_mesh_config(self, now: float) -> None:
        self.config_rid = self._new_rid()
        self.tries += 1
        self.try_deadline = now + self.t.config_try_s
        self.uart.send("mesh_config", rid=self.config_rid, **self.settings.mesh.as_fields())  # type: ignore[union-attr, union-attr]

    def _uwb_cap(self) -> bool:
        return self.info is not None and uart_mod.has_uwb(self.info)

    def _send_uwb_config(self, now: float, first: bool) -> None:
        if first:
            self.uwb_tries = 0
        self.uwb_rid = self._new_rid()
        self.uwb_tries += 1
        self.uwb_deadline = now + self.t.uwb_try_s
        self.uart.send("uwb_config", rid=self.uwb_rid, **self.settings.uwb.as_fields())  # type: ignore[union-attr]

    def _start_uwb(self, now: float) -> None:
        """Send `uwb_config` when the firmware has the mesh and the "uwb" capability (old firmware: nothing at all)."""
        if not self.mesh or not self._uwb_cap() or self.uwb_rid is not None or self.uwb_effective is not None:
            return
        if not self.settings.send_uwb_config:  # type: ignore[union-attr]
            if self._rate_limited("uwb_config_not_sent", now):
                log.warning("uwb_config is not sent: %s", "; ".join(self.settings.uwb.problems()))  # type: ignore[union-attr]
            return
        self._send_uwb_config(now, True)

    def _go_up(self, now: float) -> None:
        self._set_phase("up", now)
        self.ever_up = True
        self.next_peers = now
        self.next_state = now
        self.probes = 0
        log.info(
            "link up: fw %s proto %s caps %s id %r mesh %s%s", self.info.get("fw"), self.info.get("proto"), self.info.get("caps"),  # type: ignore[union-attr]
            self.esp_id, "yes" if self.mesh else "NO", f" effective {self.effective}" if self.effective else "",
        )  # fmt: skip
        self._start_uwb(now)

    def _uptime_s(self, now: float) -> float | None:
        if self.uptime_base is None:
            return None
        return self.uptime_base[0] + (now - self.uptime_base[1])

    def _check_uptime(self, reported_ms: Any, now: float) -> bool:
        """Record the uptime the ESP32 reported. True when it went backwards: the ESP32 reset without us seeing its `hello`."""
        if isinstance(reported_ms, bool) or not isinstance(reported_ms, (int, float)):
            return False
        expected = self._uptime_s(now)
        self.uptime_base = (reported_ms / 1000.0, now)
        return expected is not None and reported_ms / 1000.0 < expected - self.t.uptime_slack_s

    # ---------------------------------------------------------------------------------------------- events from the ESP32

    def _handle(self, event: dict[str, Any], now: float) -> None:
        self.last_rx = now
        self.probes = 0
        name = event.get("evt")
        handler = {
            "hello": self._on_hello, "info": self._on_info, "mesh_config": self._on_mesh_config, "sent": self._on_sent,
            "peers": self._on_peers, "status": self._on_status, "rx": self._on_rx, "peer_state": self._on_peer_state,
            "peer": self._on_peer, "error": self._on_error, "uwb_config": self._on_uwb_config, "ranges": self._on_ranges,
        }.get(name)  # type: ignore[arg-type]  # fmt: skip
        if handler is None:
            self.dropped["unknown"] += 1
            if self._rate_limited(f"unknown:{name}", now):
                log.info("ignoring the unexpected line %s", str(event)[:120])
            return
        handler(event, now)

    def _on_hello(self, event: dict[str, Any], now: float) -> None:
        log.warning("the ESP32 reset (reason %s, fw %s): reconfiguring", event.get("reset", "?"), event.get("fw", "?"))
        self._begin_init(now, "the ESP32 restarted")

    def _on_info(self, event: dict[str, Any], now: float) -> None:
        if self.phase == "up":  # a probe reply (or an `info` somebody else asked for)
            if self.late_rid is not None and event.get("rid") == self.late_rid:
                self._on_late_info(event, now)
                return
            if self._check_uptime(event.get("uptime_ms"), now):
                log.warning("the ESP32 uptime went backwards: it reset without a hello (reconfiguring)")
                self._begin_init(now, "the ESP32 restarted")
            return
        if self.phase != "info":
            return
        self.info = event
        self.mesh = uart_mod.has_mesh(event)
        self._check_uptime(event.get("uptime_ms"), now)
        if not self.mesh:
            log.warning("firmware without mesh (proto %s, caps %s): no mesh commands", event.get("proto"), event.get("caps"))
            self._go_up(now)
        elif not self.settings.send_mesh_config:  # type: ignore[union-attr]
            log.warning("mesh_config is not sent: %s", "; ".join(self.settings.mesh.problems()))  # type: ignore[union-attr]
            self._go_up(now)
        else:
            self.phase = "config"
            self.tries = 0
            self._send_mesh_config(now)
        self._publish_link(now, force=True)  # connected from here on (the phase is `config` or `up` now)

    def _on_mesh_config(self, event: dict[str, Any], now: float) -> None:
        if self.phase != "config" or event.get("rid") != self.config_rid:
            return
        self.effective = {name: event[name] for name in self.settings.mesh.as_fields() if isinstance(event.get(name), int)}  # type: ignore[union-attr]
        asked = self.settings.mesh.as_fields()  # type: ignore[union-attr]
        if self.effective.get("tx_power_dbm") != asked["tx_power_dbm"]:
            log.info("TX power: asked %s dBm, the driver applies %s dBm (published as received)", asked["tx_power_dbm"], self.effective.get("tx_power_dbm"))
        self._go_up(now)

    def _on_late_info(self, event: dict[str, Any], now: float) -> None:
        """The `info` asked because `status.uwb` said ready/ranging without the capability: the cap is there now (or still not)."""
        self.late_rid = None
        if self._check_uptime(event.get("uptime_ms"), now):
            log.warning("the ESP32 uptime went backwards: it reset without a hello (reconfiguring)")
            self._begin_init(now, "the ESP32 restarted")
            return
        had = self._uwb_cap()
        self.info = event
        self._publish_link(now, force=True)
        if uart_mod.has_uwb(event) and not had:
            log.info("the UWB capability appeared after the hello (caps %s)", event.get("caps"))
            self._start_uwb(now)

    def _on_uwb_config(self, event: dict[str, Any], now: float) -> None:
        if self.uwb_rid is None or event.get("rid") != self.uwb_rid:
            return
        self.uwb_rid = None
        self.uwb_problem = None
        self.uwb_effective = uart_mod.uwb_effective(event)
        log.info("uwb_config effective: %s", self.uwb_effective)

    def _on_ranges(self, event: dict[str, Any], now: float) -> None:
        if not self._mesh_ready():  # e.g. a line the firmware had started before an OTA paused it, like a stray peer_state
            self.dropped["early"] += 1
            return
        payload, dropped = uart_mod.ranges_payload(event, int((self.uwb_effective or {}).get("report_hz") or self.settings.uwb.report_hz))  # type: ignore[union-attr]
        if payload is None:
            self._malformed(event, now)
            return
        if dropped:
            self.dropped["malformed"] += dropped
            if self._rate_limited("ranges_entry", now):
                log.warning("dropped %d malformed entries of a ranges line: %s", dropped, str(event)[:160])
        self._publish("esp32.ranges", payload)

    def _mesh_ready(self) -> bool:
        """Mesh events are published once `info` showed a mesh firmware (a stray `peer_state` while the link is not known is dropped)."""
        return self.mesh and self.phase in ("config", "up")

    def _on_rx(self, event: dict[str, Any], now: float) -> None:
        if not self._mesh_ready():
            self.dropped["early"] += 1
            return
        payload = uart_mod.rx_payload(event)
        if payload is None:
            self._malformed(event, now)
        else:
            self._publish("esp32.rx", payload)

    def _on_peer_state(self, event: dict[str, Any], now: float) -> None:
        if not self._mesh_ready():  # e.g. the one line a firmware had already started writing around an OTA (Track F note)
            self.dropped["early"] += 1
            return
        payload = uart_mod.peer_state_payload(event)
        if payload is None:
            self._malformed(event, now)
        else:
            self._publish("esp32.peer_state", payload)

    def _on_peer(self, event: dict[str, Any], now: float) -> None:
        if not self._mesh_ready():
            self.dropped["early"] += 1
            return
        log.info("peer %s %s (%s)", event.get("from"), event.get("state"), event.get("mac"))
        self.next_peers = min(self.next_peers, max(now, self.last_peers_request + self.t.peers_min_gap_s))

    def _on_status(self, event: dict[str, Any], now: float) -> None:
        if not self._mesh_ready():
            self.dropped["early"] += 1
            return
        payload = uart_mod.status_payload(event)
        uwb = uart_mod.uwb_status(event)
        if uwb is not None:  # additive: a firmware without UWB publishes exactly what it did before
            payload["uwb"] = uwb
            state = uwb.get("state")
            self.uwb_state = state if isinstance(state, str) else None
        self._publish("esp32.status", payload)
        if self._check_uptime(event.get("uptime_ms"), now) and self.phase == "up":
            log.warning("the ESP32 uptime went backwards: it reset without a hello (reconfiguring)")
            self._begin_init(now, "the ESP32 restarted")
            return
        self._look_for_late_uwb(uwb, now)

    def _look_for_late_uwb(self, uwb: dict[str, Any] | None, now: float) -> None:
        """The module can be read after the `hello` (DEV_ID): `ready`/`ranging` without the cap means `info` has news (rate-limited)."""
        if uwb is None or uwb.get("state") not in ("ready", "ranging") or self.phase != "up" or self._uwb_cap():
            return
        if now - self.last_late_info < self.t.late_info_s:
            return
        self.last_late_info = now
        self.late_rid = self._new_rid()
        self.uart.send("info", rid=self.late_rid)  # type: ignore[union-attr]

    def _on_peers(self, event: dict[str, Any], now: float) -> None:
        entries = self.parts.add(event)
        if entries is None:
            return
        table = uart_mod.peer_table(entries)
        if table is None:
            self._malformed(event, now)
            return
        self.table = table
        self._publish("esp32.peers", {"peers": table})

    def _on_sent(self, event: dict[str, Any], now: float) -> None:
        rid = event.get("rid")
        pending = self.pending.pop(rid, None) if isinstance(rid, int) else None
        if pending is None:
            if isinstance(rid, int):
                self.abandoned.pop(rid, None)
            self.dropped["late_sent"] += 1  # the request timed out (or is not ours): nobody waits for it any more
            return
        payload = uart_mod.tx_payload(event, pending.to)
        if payload is None:
            self._malformed(event, now)
            self._reply_error(pending, "device_unavailable", "the ESP32 sent a malformed `sent` line")
            return
        if payload["reason"] == "too_big":
            self._reply_error(pending, "bad_arg", "the firmware refused `data` as too big (limit 180 bytes of compact JSON)")
        else:
            self._reply(pending, {"seq": payload["seq"]})
        self.outbox.append(("esp32.tx", payload))  # published after the reply went out (contract: the result follows the seq)

    def _on_error(self, event: dict[str, Any], now: float) -> None:
        reason, cmd = event.get("reason"), event.get("cmd")
        if reason == "dup_id":
            first = self.dup_id is None
            self.dup_id = (f"dup_id: {event.get('id')!r} is also announced by {event.get('mac')}", now)
            if first or self._rate_limited("dup_id", now):
                log.warning("%s (its frames are ignored)", self.dup_id[0])
            return
        rid = event.get("rid")
        if isinstance(rid, int) and rid in self.pending:
            pending = self.pending.pop(rid)
            field = event.get("field")
            if reason == "busy":
                self._reply_error(pending, "device_unavailable", "the ESP32 is busy (an OTA is running)")
            elif reason == "bad_arg" and field == "id":
                self._reply_error(pending, "device_unavailable", "the ESP32 has no id: run `esp32ctl set-id`")
            elif reason in ("bad_arg", "too_big"):
                self._reply_error(pending, "bad_arg", f"the firmware refused the message: {reason}{f' (field {field})' if field else ''}")
            else:
                self._reply_error(pending, "rejected", f"the firmware answered {reason}")
            return
        if cmd == "mesh_config" and rid == self.config_rid and self.phase == "config":
            if reason == "busy":
                return  # an OTA: the next try goes out after `config_try_s`
            field = event.get("field")
            self.config_problem = f"mesh_config rejected: {reason}{f' (field {field})' if field else ''}"
            log.error("%s: the mesh runs on the firmware defaults", self.config_problem)
            self._go_up(now)
            return
        if cmd == "uwb_config" and self.uwb_rid is not None and rid == self.uwb_rid:
            self._on_uwb_config_error(event, now)
            return
        if self._rate_limited(f"error:{reason}:{cmd}", now):
            log.warning("the ESP32 reported an error: %s", str(event)[:160])

    def _on_uwb_config_error(self, event: dict[str, Any], now: float) -> None:
        reason, field = event.get("reason"), event.get("field")
        if reason == "busy":
            return  # an OTA: the retry goes out after `uwb_try_s`
        self.uwb_rid = None
        if reason == "no_uwb":
            self.uwb_state = "absent"
            log.warning("uwb_config answered no_uwb: the module is absent (the mesh is not affected)")
        else:
            self.uwb_problem = f"uwb_config rejected{f' (field {field})' if field else f': {reason}'}"
            log.error("%s: UWB runs on the firmware defaults", self.uwb_problem)

    def _malformed(self, event: dict[str, Any], now: float) -> None:
        self.dropped["malformed"] += 1
        if self._rate_limited(f"malformed:{event.get('evt')}", now):
            log.warning("dropped a malformed %s line: %s", event.get("evt"), str(event)[:160])

    # ---------------------------------------------------------------------------------------------- timers

    def _timers(self, now: float) -> None:
        if now >= self.next_service:
            self._publish_service(now)
            self.next_service = now + self.t.service_s
        self._publish_link(now)
        if self.dup_id is not None and now - self.dup_id[1] > self.t.dup_id_hold_s:
            self.dup_id = None
        self._expire_pending(now)
        if self.uart is None:
            return
        if self.phase == "info" and now >= self.try_deadline:
            if self.tries == self.t.info_tries and self._rate_limited("silent", now):
                log.warning("no answer to `info` on %s: is the ESP32 running? (asking every %.0f s)", self.settings.port, self.t.down_retry_s)  # type: ignore[union-attr]
            self._send_info(now)
        elif self.phase == "config" and now >= self.try_deadline:
            if self.tries >= self.t.config_tries:
                log.warning("no answer to `mesh_config`: starting again at `info`")
                self._begin_init(now, "mesh_config was not answered")
            else:
                self._send_mesh_config(now)
        elif self.phase == "up":
            self._up_timers(now)

    def _up_timers(self, now: float) -> None:
        if now - self.last_rx > self.t.silent_s:
            if self.probes >= self.t.probe_tries:
                log.warning("the ESP32 has been silent for %.0f s: starting again at `info`", now - self.last_rx)
                self._begin_init(now, "the ESP32 went silent")
                return
            if now >= self.next_probe:
                self.probes += 1
                self.next_probe = now + self.t.probe_s
                self.uart.send("info", rid=self._new_rid())  # type: ignore[union-attr]
        if not self.mesh:
            return
        self._uwb_timers(now)
        if now >= self.next_peers:
            self._request_peers(now)
        if now >= self.next_state:
            self._send_state(now)

    def _uwb_timers(self, now: float) -> None:
        if self.uwb_rid is None or now < self.uwb_deadline:
            return
        if self.uwb_tries >= self.t.uwb_tries:
            self.uwb_rid = None
            self.uwb_problem = "uwb_config not answered"
            log.warning("no answer to `uwb_config`: UWB stays on the firmware defaults (the mesh is not affected)")
        else:
            self._send_uwb_config(now, False)

    def _request_peers(self, now: float) -> None:
        rid = self._new_rid()
        problem = self.parts.begin(rid)
        if problem and self._rate_limited("peers_incomplete", now):
            log.warning("the previous `peers` reply was unusable (%s): asking again", problem)
        self.last_peers_request = now
        self.next_peers = now + self.t.peers_s
        self.uart.send("peers", rid=rid)  # type: ignore[union-attr]

    def _state_period_s(self) -> float:
        hz = (self.effective or {}).get("state_hz") or self.settings.mesh.state_hz  # type: ignore[union-attr]
        return 1.0 / max(1, int(hz))

    def _send_state(self, now: float) -> None:
        period = self._state_period_s()
        self.next_state = now + period if now - self.next_state > period else self.next_state + period
        esp_id = self.esp_id
        if not esp_id or (self.drone_id and esp_id != self.drone_id):
            return  # no id (the firmware would refuse), or another drone's id: nothing consistent to announce
        state = state_mod.build(esp_id, self.fc.latest, bus.now_ms())
        fitted = state_mod.fit(state)
        if fitted is None:
            if self._rate_limited("state_size", now):
                log.error("the drone state does not fit %d bytes: not sent", state_mod.MAX_STATE_BYTES)
            return
        self.uart.send("set_state", data=fitted)  # type: ignore[union-attr]

    def _expire_pending(self, now: float) -> None:
        for rid, pending in list(self.pending.items()):
            if now >= pending.deadline:
                del self.pending[rid]
                self.abandoned[rid] = now + self.t.abandoned_keep_s
                self._reply_error(pending, "device_unavailable", f"no `sent` from the ESP32 within {self.t.send_timeout_s:g} s")
        for rid, until in list(self.abandoned.items()):
            if now >= until:
                del self.abandoned[rid]

    # ---------------------------------------------------------------------------------------------- publishing

    def _empty_peers(self, now: float) -> None:
        """The table is gone with the link: publish an empty one (once now, then at 1 Hz from `_publish_service`)."""
        self.table = None
        self._publish("esp32.peers", {"peers": []})
        self.next_empty_peers = now + self.t.peers_s

    def _link_payload(self, now: float) -> dict[str, Any]:
        if self.info is None or self.phase not in ("config", "up"):
            return {"connected": False, "proto": None, "fw": None, "id": None, "mac": None, "caps": [], "uptime_s": None}
        fields = uart_mod.link_fields(self.info)
        uptime = self._uptime_s(now)
        fields["uptime_s"] = None if uptime is None else round(uptime, 3)
        return fields

    def _publish_link(self, now: float, force: bool = False) -> None:
        payload = self._link_payload(now)
        key = tuple(str(payload[k]) for k in ("connected", "proto", "fw", "id", "mac", "caps"))
        if force or key != self.last_link_key or now >= self.next_link:
            self.last_link_key = key
            self.next_link = now + self.t.link_s
            self._publish("esp32.link", payload)

    def health(self, now: float) -> tuple[str, str]:
        """(state, detail) of `esp32.service`."""
        if self.fatal:
            return "error", f"bad settings: {self.fatal}"
        if self.uart is None:
            if self.port_error is None:
                return "starting", "opening the port"
            return "error", f"cannot use the port: {self.port_error}"
        if self.phase != "up":
            if not self.ever_up and self.tries <= self.t.info_tries:
                return "starting", "talking to the ESP32"
            return "degraded", f"no answer from the ESP32 on {self.settings.port}" if self.info is None else "configuring the mesh"  # type: ignore[union-attr]
        reasons = []
        if not self.mesh:
            reasons.append(f"firmware without mesh (proto {self.info.get('proto')}, caps {self.info.get('caps')})")  # type: ignore[union-attr]
        if not self.esp_id:
            reasons.append("the ESP32 has no id (run `esp32ctl set-id`)")
        elif self.drone_id and self.esp_id != self.drone_id:
            reasons.append(f"the ESP32 id {self.esp_id!r} is not DRONE_ID {self.drone_id!r} (run `esp32ctl set-id {self.drone_id}`)")
        if self.dup_id is not None:
            reasons.append(self.dup_id[0])
        if self.config_problem:
            reasons.append(self.config_problem)
        reasons.extend(self.settings.problems)  # type: ignore[union-attr]
        reasons.extend(self._uwb_reasons())
        if reasons:
            return "degraded", "; ".join(reasons)
        active = sum(1 for p in (self.table or []) if p["state"] == "active")
        note = f", uwb: {self.uwb_state}" if self.uwb_state else ""
        return "ok", f"fw {self.info.get('fw')}, id {self.esp_id}, {active} active peers{note}"  # type: ignore[union-attr]

    def _uwb_reasons(self) -> list[str]:
        """Why UWB makes the service `degraded` (never `error`): a rejected or unanswered `uwb_config`, or a missing module when required."""
        reasons = []
        if self.uwb_problem:
            reasons.append(self.uwb_problem)
        if self.settings.uwb_require:  # type: ignore[union-attr]
            if not self._uwb_cap():
                reasons.append("UWB is required but the firmware reports no uwb capability")
            elif self.uwb_state in ("absent", "error"):
                reasons.append(f"UWB is required but the module is {self.uwb_state}")
        return reasons

    def _publish_service(self, now: float) -> None:
        state, detail = self.health(now)
        self.seq += 1
        self._publish(f"{NAME}.service", {"state": state, "detail": detail, "uptime_s": round(now - self.started, 1), "seq": self.seq})
        if (self.phase != "up" or not self.mesh) and now >= self.next_empty_peers:
            self._empty_peers(now)

    # ---------------------------------------------------------------------------------------------- commands

    def handlers(self) -> dict[str, Callable[[bus.Request], Any]]:
        return {"send": self._cmd_send, "peers": self._cmd_peers}

    def _require_mesh(self) -> None:
        if self.fatal:
            raise bus.DeviceUnavailable("device_unavailable", f"swarm-comm has bad settings: {self.fatal}")
        if self.phase != "up":
            raise bus.DeviceUnavailable("device_unavailable", "the ESP32 is not connected")
        if not self.mesh:
            raise bus.DeviceUnavailable("device_unavailable", "firmware without mesh")

    def _cmd_send(self, req: bus.Request) -> Any:
        to, data = req.args.get("to"), req.args.get("data")
        why = uart_mod.check_send(to, data)
        if why is not None:
            raise bus.BadArg("bad_arg", why)
        self._require_mesh()
        if not self.esp_id:
            raise bus.DeviceUnavailable("device_unavailable", "the ESP32 has no id: run `esp32ctl set-id`")
        rid = self._new_rid()
        try:
            self.uart.send("send", to=to, data=data, rid=rid)  # type: ignore[union-attr]
        except protocol.ProtocolError as exc:
            raise bus.BadArg("bad_arg", str(exc)) from None
        except PortError as exc:
            self._port_lost(self.clock(), str(exc))
            raise bus.DeviceUnavailable("device_unavailable", "the ESP32 port failed") from None
        self.pending[rid] = Pending(req, to, self.clock() + self.t.send_timeout_s)
        return bus.DEFERRED

    def _cmd_peers(self, _req: bus.Request) -> dict[str, Any]:
        self._require_mesh()
        return {"peers": [dict(p) for p in (self.table or [])]}

    # ---------------------------------------------------------------------------------------------- shutdown

    def shutdown(self) -> None:
        for pending in list(self.pending.values()):
            self._reply_error(pending, "device_unavailable", "swarm-comm is stopping")
        self.pending.clear()
        if self.server is not None:
            self.server.poll(0)  # send those replies
        if self.uart is not None:
            self.uart.close()
            self.uart = None


# ---------------------------------------------------------------------------------------------- entry point


def main(argv: list[str] | None = None) -> int:
    del argv  # no options: everything comes from the env files (see swarm.comm.settings)
    runtime.setup_logging(LOGGER)
    fatal: str | None = None
    settings: CommSettings | None = None
    try:
        settings = settings_mod.load()
    except SettingsError as exc:
        fatal = str(exc)

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    try:
        publisher = bus.Publisher(NAME)
    except Exception as exc:  # no /run/swarm or no permission: nothing useful can run without the bus
        log.error("cannot bind the bus %s: %s", NAME, exc)
        return 1
    fc_feed = FcFeed(None)
    try:
        fc_feed = FcFeed(bus.Subscriber("fc", topics=list(state_mod.TOPICS)))
    except Exception as exc:  # noqa: BLE001 - without the fc topics the state says `fc: false`; the mesh still works
        log.error("cannot subscribe to the fc topics: %s (the state broadcast will say fc=false)", exc)

    port = settings.port if settings is not None else settings_mod.DEFAULT_PORT
    baud = settings.baud if settings is not None else protocol.BAUD_NORMAL
    service = CommService(settings, fatal, lambda: Uart.open(port, baud), publisher, None, fc_feed)
    try:
        service.server = bus.CommandServer(NAME, service.handlers(), service=NAME, version=VERSION, snapshot=publisher.snapshot, log=log)
    except Exception as exc:  # noqa: BLE001
        log.error("command channel %s not available (%s); publishing only", NAME, exc)

    log.info("started drone=%s port=%s baud=%s mesh=%s", env_config.get("DRONE_ID", "unknown"), port, baud, settings.mesh if settings else "?")
    try:
        service.run(stop)
    finally:
        log.info("stopping")
        service.shutdown()
        if service.server is not None:
            service.server.close()
        fc_feed.close()
        publisher.close()
    return 0
