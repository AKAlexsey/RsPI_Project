"""The `swarm-fc` main loop (D3): MAVLink in, `fc.*` topics and the built-in bus commands out.

One process, one thread: a MAVLink receive with a short timeout, a publish scheduler, `CommandServer.poll()`. Nothing is logged per
message (journald volume matters on the Zero 2W): one line per state change (FC connected/lost, mode, armed), one per distinct
COMMAND_ACK result, and the rate-limited errors.

What goes to the FC is the onboard-computer heartbeat (1 Hz), SET_MESSAGE_INTERVAL / REQUEST_MESSAGE, and (D4) the setpoint stream of
`swarm.fc.setpoint`, only while the FC is GUIDED and armed (see `swarm.fc.link`), and (D6, N5) OBSTACLE_DISTANCE built from
`tof.obstacles` at 10 Hz while the FC is connected and the newest payload is fresh (`swarm.fc.obstacles`; it needs no arm, mode or
lease). All sends are counted in `self.sent`.

**Publishing rule:** a topic is published at most at its rate and only when a new message arrived since the last publication,
so a silent FC makes its topics go quiet (a subscriber sees them stale) instead of repeating old values with a fresh `ts_ms`.
`fc.status` and `fc.service` are periodic state reports and are published even without new data.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from swarm import __version__, bus, mavlink_link
from swarm.bus import FcUnavailable
from swarm.fc import telemetry
from swarm.fc.control_mode import ModeWatcher
from swarm.fc.commands import Commands
from swarm.fc.gripper import MAV_RESULT, Gripper
from swarm.fc.lease import EXPIRED, Lease
from swarm.fc.obstacles import ObstacleError, ObstacleFeed
from swarm.fc.link import AUTOPILOT_COMPONENT, COUNT_KEYS, Link, open_link
from swarm.fc.settings import Settings, SettingsError, resolve
from swarm.fc.setpoint import FcState, Stream

NAME = "fc"
SERVICE_NAME = "swarm-fc"
SERVICE_PERIOD_S = 1.0           # `fc.service` (contract §7)
HEARTBEAT_PERIOD_S = 1.0         # our onboard-computer heartbeat
MAX_WAIT_S = 0.05                # the longest blocking receive: also the latency of a bus command and of SIGTERM
MAX_BATCH = 200                  # messages handled per step, so a flood cannot starve the scheduler
RATE_TOLERANCE = 0.9             # a topic is published when 90 % of its period has passed (jitter must not cost a message)
POSITION_MAX_AGE_S = 1.0         # LOCAL_POSITION_NED older than this does not count as a position
EKF_MAX_AGE_MIN_S = 1.0          # EKF_STATUS_REPORT: stale after 3 periods, at least this long
EVENT_REPEAT_S = 5.0             # the same STATUSTEXT at most once per this long
EVENT_TABLE_MAX = 64
RECONNECT_S = 2.0                # a broken link is reopened after this long
ERROR_LOG_INTERVAL_S = 30.0      # the same link/handler error is logged at most once per this long

TOPIC_OF = {                      # the MAVLink message type behind each rate-limited topic
    "ATTITUDE": "attitude", "LOCAL_POSITION_NED": "local_position", "SYS_STATUS": "battery", "DISTANCE_SENSOR": "lidar_altitude",
    "OPTICAL_FLOW": "flow", "GPS_RAW_INT": "gps",
}
GRIPPER_COMMAND = 211
CLAMP_LOG_INTERVAL_S = 5.0       # clamp journal lines: at most one per this long, with a count
OUR_COMMANDS = {511: "SET_MESSAGE_INTERVAL", 512: "REQUEST_MESSAGE"}
TOF_BUS = "tof"                  # track D: N5
OBSTACLES_TOPIC = "tof.obstacles"
OBSTACLE_DRAIN_MAX = 200         # queued tof.obstacles payloads read per step (only the newest is kept)


class FcService:
    def __init__(
        self,
        st: Settings,
        publish: Callable[[str, dict[str, Any]], None],
        *,
        open_link_fn: Callable[[Settings], Link] = open_link,
        clock: Callable[[], float] = time.monotonic,
        now_ms: Callable[[], int] = bus.now_ms,
        log: logging.Logger | None = None,
        subscriber_fn: Callable[[], Any] | None = None,
    ) -> None:
        self.st = st
        self._publish = publish
        self._open_link = open_link_fn
        self.clock = clock
        self.now_ms = now_ms
        self.log = log or logging.getLogger("swarm.fc")

        self.link: Link | None = None
        self.sent: Counter[str] = Counter()          # outgoing messages per type; it outlives every Link (a new Link shares it)
        self.lease = Lease(st.lease_ttl_default_s, clock)
        self.stream = Stream(self._send_setpoint, timeout_s=st.setpoint_timeout_s, rate_hz=st.setpoint_rate_hz, kp=st.alt_kp,
                             max_alt_m=st.max_alt_m)
        self.gripper = Gripper(st.gripper_ack_timeout_s, clock, self.log)
        self.modes = ModeWatcher(st.control_mode_file, clock)      # D5: the control mode, re-read while running (no restart)
        self._clamps = 0
        self._clamp_logged = -1e9
        self._link_retry_at = 0.0
        self._link_error = ""
        self._error_logged: dict[str, float] = {}

        # N5: tof.obstacles in, OBSTACLE_DISTANCE out. ZeroMQ connects lazily, so swarm-tof may start later or restart.
        self.obstacles = ObstacleFeed(st.obstacle_stale_s, st.obstacle_rate_hz, clock)
        self._obstacle_sub = (subscriber_fn or (lambda: bus.Subscriber(TOF_BUS, [OBSTACLES_TOPIC])))() if st.obstacles_enabled else None
        self._obstacles_sending = False

        t0 = clock()
        self.started = t0
        self._next_beat = t0
        self._next_service = t0
        self._next_status = t0
        self._status_dirty = True
        self._seq = 0

        # the FC
        self.connected = False
        self._ever_connected = False
        self._last_hb = 0.0
        self.armed = False
        self.mode = "UNKNOWN"
        self.system_status = "UNKNOWN"
        self.firmware = ""
        self._other_sysids: set[int] = set()

        # telemetry state
        self._latest: dict[str, Any] = {}            # topic -> the newest unpublished message
        self._last_pub: dict[str, float] = {}
        self._pos_time = -1e9
        self._alt_m = 0.0                            # -z of the newest LOCAL_POSITION_NED
        self._ekf_flags = 0
        self._ekf_time = -1e9
        self._event_times: dict[str, float] = {}
        self._acks_logged: set[tuple[int, int]] = set()

    # ---- public ----------------------------------------------------------------------------------------------------

    def wait_s(self) -> float:
        """How long the next receive may block: until the next thing is due, at most MAX_WAIT_S."""
        now = self.clock()
        due = [self._next_beat, self._next_service, self._next_status]
        for topic in self._latest:
            due.append(self._last_pub.get(topic, -1e9) + self._period(topic) * RATE_TOLERANCE)
        if self.connected:
            due.append(self._last_hb + self.st.heartbeat_timeout_s)
        stream_due = self.stream.next_due(now)
        if stream_due is not None:
            due.append(stream_due)
        if self._obstacles_sending:
            due.append(self.obstacles.next_due())
        return max(0.0, min(MAX_WAIT_S, min(due) - now))

    def step(self, wait_s: float = 0.0) -> None:
        """One loop iteration: open the link if needed, send our heartbeat, read messages, publish what is due."""
        now = self.clock()
        self._ensure_link(now)
        if self.link is not None:
            self._send_heartbeat(now)
        message = self._recv(wait_s)
        handled = 0
        while message is not None and handled < MAX_BATCH:
            handled += 1
            self._handle(message)
            if handled < MAX_BATCH:
                message = self._recv(0.0)
        now = self.clock()
        self._check_connection(now)
        self._check_control_mode(now)
        self._drive_stream(now)
        self._drive_obstacles(now)
        self._publish_due(now)

    def run(self, stop: threading.Event, poll: Callable[[int], object] | None = None) -> None:
        """Loop until `stop` is set. `poll(0)` (the command server) runs after every step."""
        while not stop.is_set():
            wait = self.wait_s() if self.link is not None else 0.0
            self.step(wait)
            if poll is not None:
                poll(0)
            if self.link is None:
                stop.wait(0.2)

    def close(self) -> None:
        self._close_link()
        sub, self._obstacle_sub = self._obstacle_sub, None
        if sub is not None:
            try:
                sub.close()
            except Exception:  # noqa: BLE001 - closing must not raise
                pass

    # ---- link ------------------------------------------------------------------------------------------------------

    def _ensure_link(self, now: float) -> None:
        if self.link is not None or now < self._link_retry_at:
            return
        try:
            self.link = self._open_link(self.st)
        except Exception as exc:
            self._link_failed(now, f"cannot open the MAVLink link: {exc}")
            return
        self._link_error = ""
        self.link.counters = self.sent
        self._next_beat = now
        self.log.info("MAVLink link open (udp %s:%d, sysid %d, component %d)", self.st.host, self.st.port, self.st.sysid,
                      mavlink_link.COMPONENT_SWARM_FC)

    def _close_link(self) -> None:
        link, self.link = self.link, None
        if link is not None:
            try:
                link.close()
            except Exception:  # noqa: BLE001 - closing a broken link must not raise
                pass

    def _link_failed(self, now: float, text: str) -> None:
        self._log_limited(now, "link", logging.WARNING, text)
        self._link_error = text
        self._close_link()
        self._link_retry_at = now + RECONNECT_S
        if self.connected:
            self._set_disconnected(now, "MAVLink link lost")
        self._status_dirty = True

    def _recv(self, wait_s: float) -> Any | None:
        if self.link is None:
            return None
        try:
            return self.link.recv(wait_s)
        except Exception as exc:  # noqa: BLE001 - e.g. ECONNREFUSED when mavlink-router restarts
            self._link_failed(self.clock(), f"MAVLink receive failed: {exc}")
            return None

    def _send_setpoint(self, forward: float, right: float, up: float, yaw_rate_dps: float) -> None:
        if self.link is None:
            return
        try:
            self.link.send_setpoint(forward, right, up, yaw_rate_dps)
        except Exception as exc:  # noqa: BLE001
            self._link_failed(self.clock(), f"MAVLink send failed: {exc}")

    def _send_heartbeat(self, now: float) -> None:
        if now < self._next_beat or self.link is None:
            return
        self._next_beat = now + HEARTBEAT_PERIOD_S
        try:
            self.link.send_heartbeat()
        except Exception as exc:  # noqa: BLE001
            self._link_failed(now, f"MAVLink send failed: {exc}")

    def _log_limited(self, now: float, key: str, level: int, text: str) -> None:
        last = self._error_logged.get(key)
        if last is None or now - last >= ERROR_LOG_INTERVAL_S:
            self._error_logged[key] = now
            self.log.log(level, "%s", text)

    # ---- messages in -----------------------------------------------------------------------------------------------

    def _handle(self, msg: Any) -> None:
        try:
            self._dispatch(msg)
        except Exception as exc:  # noqa: BLE001 - one odd message must not stop the service
            self._log_limited(self.clock(), "handler", logging.WARNING, f"cannot handle a {_type(msg)} message: {exc!r}")

    def _dispatch(self, msg: Any) -> None:
        kind = msg.get_type()
        now = self.clock()
        sysid, compid = msg.get_srcSystem(), msg.get_srcComponent()
        if kind == "HEARTBEAT":
            if self.link is not None and self.link.is_autopilot_heartbeat(msg):
                if sysid == self.st.sysid and compid == AUTOPILOT_COMPONENT:
                    self._on_heartbeat(msg, now)
                elif len(self._other_sysids) < 8:
                    self._other_sysids.add(sysid)
            return
        if sysid != self.st.sysid or compid != AUTOPILOT_COMPONENT or not self.connected:
            return
        if kind in TOPIC_OF:
            if kind == "DISTANCE_SENSOR" and not telemetry.is_down_sensor(msg):
                return
            if kind == "LOCAL_POSITION_NED":
                self._pos_time = now
                self._alt_m = -float(msg.z)
            if self.st.rates_hz[TOPIC_OF[kind]] > 0:
                self._latest[TOPIC_OF[kind]] = msg
        elif kind == "EKF_STATUS_REPORT":
            self._ekf_flags, self._ekf_time = int(msg.flags), now
        elif kind == "STATUSTEXT":
            self._on_statustext(msg, now)
        elif kind == "COMMAND_ACK":
            self._on_ack(msg)
        elif kind == "AUTOPILOT_VERSION":
            version = telemetry.firmware_version(msg)
            if version != self.firmware:
                self.firmware = version
                self.log.info("FC firmware ArduPilot %s", version)

    def _on_heartbeat(self, msg: Any, now: float) -> None:
        self._last_hb = now
        armed, mode, state = telemetry.heartbeat_armed(msg), telemetry.mode_name(msg), telemetry.system_status_name(msg)
        if not self.connected:
            self.connected = True
            self._ever_connected = True
            self.armed, self.mode, self.system_status = armed, mode, state
            self.log.info("FC connected: sysid=%d mode=%s armed=%s state=%s", self.st.sysid, mode, armed, state)
            self._status_dirty = True
            self._request_streams()
            return
        if mode != self.mode:
            self.log.info("FC mode %s -> %s", self.mode, mode)
            self._status_dirty = True
        if armed != self.armed:
            self.log.info("FC %s", "ARMED" if armed else "disarmed")
            self._status_dirty = True
        if state != self.system_status:
            self._status_dirty = True
        self.armed, self.mode, self.system_status = armed, mode, state

    def _on_statustext(self, msg: Any, now: float) -> None:
        body = telemetry.event_payload(msg)
        text = body["text"]
        if not text:
            return
        last = self._event_times.get(text)
        if last is not None and now - last < EVENT_REPEAT_S:
            return
        if len(self._event_times) >= EVENT_TABLE_MAX:
            self._event_times = {t: s for t, s in self._event_times.items() if now - s < EVENT_REPEAT_S}
            while len(self._event_times) >= EVENT_TABLE_MAX:        # a burst of distinct texts: drop the oldest entries
                del self._event_times[next(iter(self._event_times))]
        self._event_times[text] = now
        self._emit("fc.event", body)

    def _on_ack(self, msg: Any) -> None:
        command, result = int(msg.command), int(msg.result)
        if command == GRIPPER_COMMAND:
            self.gripper.on_ack(result)
            return
        if command not in OUR_COMMANDS or (command, result) in self._acks_logged:
            return
        self._acks_logged.add((command, result))
        name = MAV_RESULT.get(result, f"RESULT_{result}")
        if result == 0:
            self.log.info("COMMAND_ACK %s: %s", OUR_COMMANDS[command], name)
        else:
            self.log.warning("COMMAND_ACK %s: %s (at least one request was not honoured; the topic may be slower or missing)",
                             OUR_COMMANDS[command], name)

    # ---- connection ------------------------------------------------------------------------------------------------

    def _check_connection(self, now: float) -> None:
        if self.connected and now - self._last_hb >= self.st.heartbeat_timeout_s:
            self._set_disconnected(now, f"FC heartbeat lost (none for {self.st.heartbeat_timeout_s:g} s, last mode {self.mode})")

    # ---- control mode ----------------------------------------------------------------------------------------------

    @property
    def control_mode(self) -> str:
        return self.modes.mode

    def _check_control_mode(self, now: float) -> None:
        """At most one stat per second. A change is one journal line and an immediate `fc.status`; lease and stream are not touched."""
        previous = self.modes.mode
        if self.modes.poll(now) is not None:
            self.log.info("control mode %s -> %s", previous, self.modes.mode)
            self._status_dirty = True
        if self.modes.problem:
            self._log_limited(now, "control_mode", logging.WARNING, f"control mode file: {self.modes.problem}; using {self.modes.mode}")

    def _set_disconnected(self, now: float, why: str) -> None:
        self.connected = False
        self._latest.clear()                 # no old sample is published after the link came back
        self._pos_time = self._ekf_time = -1e9
        self._ekf_flags = 0
        self.firmware = ""
        self._status_dirty = True
        self.log.warning("%s", why)

    def altitude_m(self, now: float | None = None) -> float | None:
        """The altitude above the EKF origin from a valid position (D3's `_position_valid`), else None."""
        now = self.clock() if now is None else now
        return self._alt_m if self._position_valid(now) else None

    def fc_state(self, now: float | None = None) -> FcState:
        return FcState(self.connected, self.mode, self.armed, self.altitude_m(now))

    def _drive_stream(self, now: float) -> None:
        """The lease events first (rule 4), then the stream's own tick, on the state of the last heartbeat."""
        state = self.fc_state(now)
        self.stream.observe(state)
        for event in self.lease.poll():                  # expired or released: hold once, clear the targets
            self.stream.lease_ended(now)
            self._status_dirty = True
            self._log_lease(event)
        self.stream.tick(now, state)
        self.gripper.poll(state.connected)

    def _drive_obstacles(self, now: float) -> None:
        """N5: keep the newest tof.obstacles (non-blocking), send OBSTACLE_DISTANCE on its own schedule while connected and fresh.

        Not tied to armed, mode, lease or control_mode: it is sensor data for the FC's proximity driver, not a movement command.
        Stale or never received sends nothing, so the FC's driver times out and reports no data. One journal line per transition."""
        if self._obstacle_sub is None:
            return
        self._drain_obstacles(now)
        fresh = self.obstacles.fresh(now)
        sending = self.connected and self.link is not None and fresh
        if sending != self._obstacles_sending:
            self._obstacles_sending = sending
            if sending:
                self.log.info("obstacles: sending to the FC")
            else:
                self.log.info("obstacles: stopped (%s)", "no fresh tof.obstacles" if not fresh else "FC not connected")
        if sending and self.obstacles.due(now):
            self._send_obstacles(self.obstacles.frame)

    def _drain_obstacles(self, now: float) -> None:
        for _ in range(OBSTACLE_DRAIN_MAX):
            try:
                item = self._obstacle_sub.recv(0) if self._obstacle_sub is not None else None
            except Exception as exc:  # noqa: BLE001 - an undecodable message must not stop the loop
                self._log_limited(now, "obstacles", logging.WARNING, f"cannot read tof.obstacles: {exc!r}")
                return
            if item is None:
                return
            topic, payload = item
            if topic != OBSTACLES_TOPIC:
                continue
            try:
                self.obstacles.offer(payload, now)
            except ObstacleError as exc:
                self._log_limited(now, "obstacles", logging.WARNING, f"tof.obstacles not used: {exc}")

    def _send_obstacles(self, frame: Any) -> None:
        if self.link is None or frame is None:
            return
        try:
            self.link.send_obstacle_distance(frame.distances, frame.min_cm, frame.max_cm, frame.time_usec)
        except Exception as exc:  # noqa: BLE001
            self._link_failed(self.clock(), f"MAVLink send failed: {exc}")

    def _log_lease(self, event: Any) -> None:
        if event.kind == EXPIRED:
            self.log.warning("lease expired (%s)", event.client)
        else:
            self.log.info("lease released (%s)", event.client)

    def acquire_lease(self, client: Any, ttl_s: Any = None) -> dict[str, Any]:
        """`Lease.acquire` plus its journal line and an immediate `fc.status`."""
        result = self.lease.acquire(client, ttl_s)
        self._status_dirty = True
        self.log.info("lease acquired by %s (ttl %g s)", client, result["ttl_s"])
        return result

    def note_clamp(self, cmd: str, clamped: bool) -> None:
        """Count a clamped movement command; one journal line per CLAMP_LOG_INTERVAL_S, with the count since the last line."""
        if not clamped:
            return
        self._clamps += 1
        now = self.clock()
        if now - self._clamp_logged >= CLAMP_LOG_INTERVAL_S:
            self._clamp_logged = now
            self.log.info("%s was clamped to the limits (%d clamped since the last line)", cmd, self._clamps)
            self._clamps = 0

    def link_send_gripper(self, action: str) -> None:
        if self.link is None:
            raise FcUnavailable(msg="no MAVLink link")
        try:
            self.link.send_gripper(action)
        except Exception as exc:  # noqa: BLE001
            self._link_failed(self.clock(), f"MAVLink send failed: {exc}")
            raise FcUnavailable(msg="MAVLink send failed") from exc

    def _request_streams(self) -> None:
        """SET_MESSAGE_INTERVAL for every stream whose rate is on, plus one REQUEST_MESSAGE for the firmware version."""
        link = self.link
        if link is None:
            return
        asked = []
        try:
            for message_id, name, topic in telemetry.STREAMS:
                hz = self.st.ekf_rate_hz if topic == "ekf" else self.st.rates_hz[topic]
                if hz > 0:
                    link.set_message_interval(message_id, round(1_000_000 / hz))
                    asked.append(f"{name}@{hz:g}Hz")
            link.request_message(telemetry.MSG_AUTOPILOT_VERSION)
        except Exception as exc:  # noqa: BLE001
            self._link_failed(self.clock(), f"MAVLink send failed: {exc}")
            return
        self.log.info("requested %d message intervals: %s", len(asked), " ".join(asked))

    # ---- publishing ------------------------------------------------------------------------------------------------

    def _period(self, topic: str) -> float:
        return 1.0 / self.st.rates_hz[topic]

    def _emit(self, topic: str, body: dict[str, Any]) -> None:
        self._publish(topic, {"v": bus.CONTRACT_VERSION, "ts_ms": self.now_ms(), **body})

    def _publish_due(self, now: float) -> None:
        for topic in list(self._latest):
            if now >= self._last_pub.get(topic, -1e9) + self._period(topic) * RATE_TOLERANCE:
                msg = self._latest.pop(topic)
                self._last_pub[topic] = now
                self._emit(f"fc.{topic}", self._body(topic, msg, now))
        if self._status_dirty or now >= self._next_status:
            self._status_dirty = False
            self._next_status = now + self._period("status")
            self._emit("fc.status", self.status_body())
        if now >= self._next_service:
            self._next_service = now + SERVICE_PERIOD_S
            self._seq += 1
            state, detail = self.health()
            self._emit("fc.service", {"state": state, "detail": detail, "uptime_s": round(now - self.started, 1), "seq": self._seq,
                                       "sent": {key: self.sent[key] for key in COUNT_KEYS}})

    def _body(self, topic: str, msg: Any, now: float) -> dict[str, Any]:
        if topic == "attitude":
            return telemetry.attitude_payload(msg)
        if topic == "local_position":
            return telemetry.local_position_payload(msg, self._position_valid(now))
        if topic == "lidar_altitude":
            return telemetry.lidar_payload(msg)
        if topic == "flow":
            return telemetry.flow_payload(msg, self.st.flow_min_quality)
        if topic == "battery":
            return telemetry.battery_payload(msg)
        return telemetry.gps_payload(msg)

    def _position_valid(self, now: float) -> bool:
        """A fresh LOCAL_POSITION_NED and fresh EKF flags that say there is a horizontal and a vertical position estimate."""
        ekf_max_age = max(EKF_MAX_AGE_MIN_S, 3.0 / self.st.ekf_rate_hz)
        return (now - self._pos_time <= POSITION_MAX_AGE_S and now - self._ekf_time <= ekf_max_age
                and telemetry.ekf_position_ok(self._ekf_flags))

    def _lease_status(self) -> dict[str, Any] | None:
        status = self.lease.status()
        return None if status is None else {"client": status["client"], "expires_in_s": round(status["expires_in_s"], 3)}

    def status_body(self) -> dict[str, Any]:
        return telemetry.status_payload(
            connected=self.connected, armed=self.armed, mode=self.mode, system_status=self.system_status,
            control_mode=self.control_mode, limits=self.st.limits(), lease=self._lease_status(),
        )

    def health(self) -> tuple[str, str]:
        """The `fc.service` state and detail: `degraded` while the FC is not connected, with the reason.

        An unusable control mode file does not change the state; it adds a note to the detail while it lasts."""
        state, detail = self._fc_health()
        if self.modes.problem:
            detail += f"; control mode file: {self.modes.problem}, using {self.modes.mode}"
        return state, detail

    def _fc_health(self) -> tuple[str, str]:
        if self._link_error:
            return "degraded", self._link_error
        if self.connected:
            return "ok", f"FC connected (ArduPilot {self.firmware})" if self.firmware else "FC connected"
        heard = f"; heard other sysid {','.join(map(str, sorted(self._other_sysids)))}" if self._other_sysids else ""
        if self._ever_connected:
            return "degraded", f"FC heartbeat lost (last mode {self.mode}){heard}"
        return "degraded", f"waiting for the FC heartbeat (sysid {self.st.sysid}){heard}"


def _type(msg: Any) -> str:
    try:
        return str(msg.get_type())
    except Exception:  # noqa: BLE001
        return "?"


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")  # journald adds the timestamp
    log = logging.getLogger("swarm.fc")
    try:
        st = resolve()
    except SettingsError as exc:
        log.error("invalid settings: %s", exc)
        return 2

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    try:
        publisher = bus.Publisher(NAME)
    except Exception as exc:  # noqa: BLE001 - no /run/swarm or no permission
        log.error("bus %s not available: %s", NAME, exc)
        return 1
    server = None
    service = None
    try:
        service = FcService(st, publisher.publish, log=log)
        commands = Commands(service)
        server = bus.CommandServer(NAME, commands.handlers(), service=SERVICE_NAME, version=__version__, snapshot=publisher.snapshot, log=log)
        commands.attach(server)
        log.info("started: drone sysid=%d control_mode=%s rates=%s", st.sysid, service.control_mode,
                 " ".join(f"{k}={v:g}" for k, v in st.rates_hz.items()))
        service.run(stop, server.poll)
    finally:
        log.info("stopping")
        if service is not None:
            service.close()
        if server is not None:
            server.close()
        publisher.close()
    return 0
