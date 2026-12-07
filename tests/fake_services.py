"""Fake bus services for the `swarm.api` tests: a Publisher + CommandServer per namespace, in one temp run dir.

`FakeFc` follows the rules of contract docs/contracts/swarm_bus.md §4.2, so Track D can reuse it for its own program
tests: one lease at a time (`acquire` / `renew` / `release`, expiry), `set_velocity` / `set_altitude` need the lease,
GUIDED and armed (`not_guided`, `not_armed`; `fc_unavailable` when the FC is disconnected), the clamps of `limits`
(`clamped`, never an error), `hold` in any mode, `gripper` in any mode with an optional delay. There is no arm or mode
command. `FakeFc.received` records every command (`cmd`, `args`, `lease`, `client`), so a test can prove what was NOT sent.

`FakeTof` publishes `tof.*` payloads built like `swarm.tof.service` builds them (§5, §5.1).

`FakeEsp32` is a `swarm-comm` with the commands of contract §8: `send` (`to` a non-empty string, `data` an object of at most
180 bytes of compact JSON, `device_unavailable` while the ESP32 is "disconnected") answers `{"seq": n}` and then publishes
`esp32.tx` (after `tx_delay_s`, never when it is None; `ok` False with reason `no_peer` for an unknown unicast target), and
`peers` answers the peer table. `FakeEsp32.received` shows what reached the service, so a test can prove that nothing was sent.

The command server is polled by its own thread (the thread that owns the socket); `publish` is meant to be called from the
test's thread (a ZeroMQ PUB socket belongs to one thread at a time).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from swarm import bus

GUIDED = "GUIDED"
DEFAULT_LIMITS = {"max_speed_mps": 0.5, "max_climb_mps": 0.3, "max_alt_m": 1.5, "max_yaw_rate_dps": 45.0}


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    """A private bus run dir: import this fixture into the test module."""
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path))
    return tmp_path


class ClockMs:
    """A manual replacement for `bus.now_ms` (`monkeypatch.setattr(bus, "now_ms", clock)`)."""

    def __init__(self, start: int = 1_000_000) -> None:
        self.now = start

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * 1000)


# ---- payload builders (what the real services publish) -------------------------------------------------------------


def with_header(payload: dict[str, Any]) -> dict[str, Any]:
    return {"v": bus.CONTRACT_VERSION, "ts_ms": bus.now_ms(), **payload}


def service_payload(state: str = "ok", detail: str = "", uptime_s: float = 12.0, seq: int = 1) -> dict[str, Any]:
    return with_header({"state": state, "detail": detail, "uptime_s": uptime_s, "seq": seq})


def status_payload(mode: str = GUIDED, armed: bool = True, connected: bool = True, lease: dict | None = None, **over: Any) -> dict[str, Any]:
    return with_header(
        {
            "connected": connected, "armed": armed, "mode": mode, "guided": connected and mode == GUIDED, "system_status": "ACTIVE",
            "control_mode": "pilot", "lease": lease, "limits": dict(DEFAULT_LIMITS), **over,
        }
    )  # fmt: skip


def fc_payloads() -> dict[str, dict[str, Any]]:
    """One valid payload for every `fc` topic (the `fc.event` one has a severity and a text)."""
    return {
        "fc.status": status_payload(),
        "fc.attitude": with_header({"roll": 1.5, "pitch": -2.0, "yaw": 90.0, "roll_rate": 0.1, "pitch_rate": 0.2, "yaw_rate": 0.3}),
        "fc.local_position": with_header({"x": 1.0, "y": 2.0, "z": -0.5, "vx": 0.1, "vy": 0.0, "vz": 0.0, "alt_m": 0.5, "valid": True}),
        "fc.lidar_altitude": with_header({"altitude_m": 0.52, "min_m": 0.05, "max_m": 8.0, "valid": True}),
        "fc.flow": with_header({"quality": 180, "valid": True}),
        "fc.battery": with_header({"voltage_v": 15.8, "current_a": None, "remaining_pct": 77}),
        "fc.gps": with_header({"fix_type": 0, "satellites": 0, "lat": 0.0, "lon": 0.0, "alt_msl_m": 0.0, "hdop": 99.0}),
        "fc.event": with_header({"severity": "info", "text": "EKF3 IMU0 is using GPS"}),
        "fc.service": service_payload(),
    }


def tof_frame_payload(
    sensor: int = 0, yaw_deg: float = 0.0, pitch_deg: float = 0.0, distance_mm: int = 1000, status: int = 5, res: int = 4,
    pos_m: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> dict[str, Any]:  # fmt: skip
    n = res * res
    return with_header(
        {
            "sensor": sensor, "channel": sensor, "yaw_deg": yaw_deg, "res": res, "distance_mm": [distance_mm] * n, "status": [status] * n,
            "pose": {"pos_m": list(pos_m), "yaw_deg": yaw_deg, "pitch_deg": pitch_deg, "roll_deg": 0.0},
            "fov_deg": [60.0, 60.0], "max_range_m": 4.0, "min_range_m": 0.02, "name": f"s{sensor}",
        }
    )  # fmt: skip


def obstacles_payload(min_m: float | None = 1.0, up_min_m: float | None = 2.0) -> dict[str, Any]:
    sectors = [
        {"sensor": i, "yaw_deg": yaw, "width_deg": 60.0, "min_m": min_m, "valid": min_m is not None, "max_m": 4.0}
        for i, yaw in enumerate((0.0, 90.0, 180.0, -90.0))
    ]
    return with_header(
        {"sectors": sectors, "min_range_m": 0.02, "max_range_m": 4.0, "band_m": 0.5, "up_min_m": up_min_m, "down_min_m": None, "extra_future_field": 1}
    )


def health_payload(states: tuple[str, ...] = ("ok",) * 5) -> dict[str, Any]:
    sensors = [
        {"sensor": i, "channel": i, "yaw_deg": 0.0, "state": state, "rate_hz": 9.6, "res": 4, "hz": 15, "name": f"s{i}"}
        for i, state in enumerate(states)
    ]
    return with_header({"sensors": sensors})


def tof_payloads() -> dict[str, dict[str, Any]]:
    return {"tof.obstacles": obstacles_payload(), "tof.health": health_payload(), "tof.service": service_payload(), "tof.frame": tof_frame_payload()}


def esp32_link_payload(connected: bool = True, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"connected": connected, "proto": 2, "fw": "0.2.0", "id": "DRONE_1", "mac": "8C:94:DF:8F:36:08", "caps": ["mesh", "ota"], "uptime_s": 42.0}
    if not connected:
        body = {"connected": False, "proto": None, "fw": None, "id": None, "mac": None, "caps": [], "uptime_s": None}
    return with_header({**body, **over})


def esp32_peer(peer_id: str = "DRONE_2", state: str = "active", rssi_dbm: int | None = -52, last_seen_s: float = 0.2) -> dict[str, Any]:
    n = peer_id.rsplit("_", 1)[-1]
    return {"id": peer_id, "mac": f"8C:94:DF:8F:48:{int(n):02X}" if n.isdigit() else "8C:94:DF:8F:48:00", "rssi_dbm": rssi_dbm, "last_seen_s": last_seen_s, "state": state}


def esp32_peers_payload(*peers: dict[str, Any]) -> dict[str, Any]:
    return with_header({"peers": list(peers) if peers else [esp32_peer("DRONE_2"), esp32_peer("DRONE_3", "lost", -80, 12.0)]})


def drone_state_v1(drone_id: str = "DRONE_2", **over: Any) -> dict[str, Any]:
    """The `data` of an `esp32.peer_state` (contract §8.1, state v1)."""
    return {"sv": 1, "id": drone_id, "fc": True, "armed": False, "mode": "STABILIZE", "guided": False, "alt_m": 0.52, "bat_pct": 77, **over}


def esp32_peer_state_payload(from_id: str = "DRONE_2", age_ms: int = 100, data: dict[str, Any] | None = None, **over: Any) -> dict[str, Any]:
    mac = esp32_peer(from_id)["mac"]
    return with_header({"from": from_id, "mac": mac, "rssi_dbm": -52, "age_ms": age_ms, "data": drone_state_v1(from_id) if data is None else data, **over})


def esp32_rx_payload(from_id: str = "DRONE_2", seq: int = 1, data: dict[str, Any] | None = None, **over: Any) -> dict[str, Any]:
    return with_header({"from": from_id, "mac": esp32_peer(from_id)["mac"], "rssi_dbm": -52, "seq": seq, "data": {"hello": 1} if data is None else data, **over})


def esp32_tx_payload(seq: int = 1, to: str = "DRONE_2", ok: bool = True, reason: str | None = None) -> dict[str, Any]:
    return with_header({"seq": seq, "to": to, "ok": ok, "reason": reason})


def esp32_status_payload(**over: Any) -> dict[str, Any]:
    return with_header({"tx_ok": 10, "tx_fail": 1, "rx": 25, "uart_drops": 0, "state_stale": 0, "channel": 1, "tx_power_dbm": 19.5, **over})


def uwb_status_object(state: str = "ranging", **over: Any) -> dict[str, Any]:
    """The `uwb` object of `esp32.status` (uwb_ranging.md §6.3)."""
    return {"state": state, "dev_id": "0xDECA0302", "participants": 3, "ok": 120, "fail": 2, "outlier": 1, "sched_age_ms": 300, **over}


def uwb_entry(peer: str = "DRONE_2", distance_m: float = 2.5, quality: int = 90, age_ms: int = 40) -> dict[str, Any]:
    return {"peer": peer, "distance_m": distance_m, "quality": quality, "age_ms": age_ms}


def esp32_ranges_payload(*entries: dict[str, Any], stale_after_ms: int = 3000) -> dict[str, Any]:
    """`esp32.ranges` (uwb_ranging.md §7). The default `stale_after_ms` is the one of report_hz 1; 5 Hz gives 600."""
    return with_header({"ranges": list(entries) if entries else [uwb_entry("DRONE_2", 2.5), uwb_entry("DRONE_3", 4.0, 70)], "stale_after_ms": stale_after_ms})


def esp32_payloads() -> dict[str, dict[str, Any]]:
    """One valid payload for every `esp32` topic."""
    return {
        "esp32.link": esp32_link_payload(), "esp32.peers": esp32_peers_payload(), "esp32.rx": esp32_rx_payload(),
        "esp32.peer_state": esp32_peer_state_payload(age_ms=0), "esp32.tx": esp32_tx_payload(), "esp32.status": esp32_status_payload(),
        "esp32.service": service_payload(), "esp32.ranges": esp32_ranges_payload(),
    }  # fmt: skip


# ---- the services --------------------------------------------------------------------------------------------------


class FakeService:
    """A namespace's PUB socket and command server. `stop()` / `start()` simulate a service restart."""

    def __init__(self, namespace: str, handlers: dict[str, Callable[[bus.Request], Any]] | None = None) -> None:
        self.namespace = namespace
        self.handlers = dict(handlers or {})
        self.received: list[dict[str, Any]] = []
        self.publisher: bus.Publisher | None = None
        self.server: bus.CommandServer | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._publish_lock = threading.Lock()

    def start(self) -> FakeService:
        self.publisher = bus.Publisher(self.namespace)
        wrapped = {cmd: self._recording(cmd, fn) for cmd, fn in self.handlers.items()}
        self.server = bus.CommandServer(
            self.namespace, wrapped, service=self.namespace, version="fake", snapshot=self.publisher.snapshot, log=_quiet_log()
        )
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, name=f"fake-{self.namespace}", daemon=True)
        self._thread.start()
        return self

    def _serve(self) -> None:
        assert self.server is not None
        while not self._stop.is_set():
            self.server.poll(10)
            self.tick()

    def tick(self) -> None:
        """Called by the server thread after every poll (the fakes use it for time-based rules)."""

    def _recording(self, cmd: str, fn: Callable[[bus.Request], Any]) -> Callable[[bus.Request], Any]:
        def run(req: bus.Request) -> Any:
            self.received.append({"cmd": cmd, "args": dict(req.args), "lease": req.lease, "client": req.client})
            return fn(req)

        return run

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None
        if self.server is not None:
            self.server.close()
            self.server = None
        if self.publisher is not None:
            self.publisher.close()
            self.publisher = None

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        assert self.publisher is not None
        with self._publish_lock:  # a fake may publish from a timer thread too (FakeEsp32's `esp32.tx`)
            self.publisher.publish(topic, payload)

    def commands(self, cmd: str) -> list[dict[str, Any]]:
        return [r for r in list(self.received) if r["cmd"] == cmd]

    def __enter__(self) -> FakeService:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def _quiet_log() -> logging.Logger:
    """The command server logs every error reply as a warning; the tests provoke them on purpose."""
    log = logging.getLogger("swarm.bus.fake")
    log.setLevel(logging.CRITICAL)
    return log


class FakeTof(FakeService):
    def __init__(self) -> None:
        super().__init__("tof")

    def publish_all(self) -> None:
        for topic, payload in tof_payloads().items():
            self.publish(topic, payload)


class FakeFc(FakeService):
    """A fake `swarm-fc` with the rules of contract §4.2 (see the module docstring)."""

    def __init__(
        self, mode: str = GUIDED, armed: bool = True, connected: bool = True, alt_m: float = 0.5, limits: dict[str, float] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:  # fmt: skip
        super().__init__("fc")
        self.mode, self.armed, self.connected, self.alt_m = mode, armed, connected, alt_m
        self.limits = dict(limits or DEFAULT_LIMITS)
        self.clock = clock
        self.lease_token: str | None = None
        self.lease_client: str | None = None
        self.lease_expiry = 0.0
        self.lease_ttl = 1.0
        self.renew_blocked = False  # renews (and implicit renews) are ignored: the lease runs out
        self.gripper_delay_s = 0.0
        self.holds = 0  # how many times the service would have sent "hold" to the FC
        self._tokens = 0
        self._timers: list[threading.Timer] = []
        self.handlers = {
            "acquire": self._acquire, "renew": self._renew, "release": self._release, "set_velocity": self._set_velocity,
            "set_altitude": self._set_altitude, "hold": self._hold, "gripper": self._gripper,
        }  # fmt: skip

    # -- time-based rule: a lease that ran out sends hold once (rule 4) --
    def tick(self) -> None:
        if self.lease_token is not None and self.clock() >= self.lease_expiry:
            self._drop_lease()

    def expire_lease(self) -> None:
        """Make the lease run out now (as if the program had stopped renewing)."""
        self.lease_expiry = self.clock() - 1.0

    def _drop_lease(self) -> None:
        if self.mode == GUIDED:
            self.holds += 1
        self.lease_token = self.lease_client = None

    def stop(self) -> None:
        super().stop()
        for timer in self._timers:
            timer.cancel()
            timer.join(2)

    # -- the lease --
    def _need_lease(self, req: bus.Request) -> None:
        self.tick()
        if self.lease_token is None:
            raise bus.LeaseRequired("lease_required", "no lease or it expired")
        if req.lease != self.lease_token:
            raise bus.LeaseRequired("lease_required", "wrong lease token")
        if not self.renew_blocked:
            self.lease_expiry = self.clock() + self.lease_ttl  # every lease command renews

    def _acquire(self, req: bus.Request) -> dict[str, Any]:
        client = req.args.get("client")
        if not isinstance(client, str) or not client:
            raise bus.BadArg("bad_arg", "client is required")
        ttl = req.args.get("ttl_s", 1.0)
        if isinstance(ttl, bool) or not isinstance(ttl, int | float) or not 0.2 <= ttl <= 2.0:
            raise bus.BadArg("bad_arg", "ttl_s must be 0.2-2.0")
        self.tick()
        if self.lease_token is not None and self.lease_client != client:
            raise bus.LeaseHeld("lease_held", f"held by {self.lease_client}", {"held_by": self.lease_client})
        self._tokens += 1
        self.lease_token, self.lease_client, self.lease_ttl = f"lease-{self._tokens}", client, float(ttl)
        self.lease_expiry = self.clock() + self.lease_ttl
        return {"lease": self.lease_token, "ttl_s": self.lease_ttl}

    def _renew(self, req: bus.Request) -> dict[str, Any]:
        self._need_lease(req)
        return {"expires_in_s": round(self.lease_expiry - self.clock(), 3)}

    def _release(self, req: bus.Request) -> dict[str, Any]:
        self._need_lease(req)
        self._drop_lease()
        return {}

    # -- movement --
    def _movement_gates(self, req: bus.Request) -> None:
        self._need_lease(req)
        if not self.connected:
            raise bus.FcUnavailable("fc_unavailable", "no FC heartbeat")
        if self.mode != GUIDED:
            raise bus.NotGuided("not_guided", f"FC mode is {self.mode}")
        if not self.armed:
            raise bus.NotArmed("not_armed", "the FC is disarmed")

    @staticmethod
    def _number(req: bus.Request, key: str, default: float | None = None) -> float:
        value = req.args.get(key, default)
        if value is None:
            raise bus.BadArg("bad_arg", f"{key} is required")
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise bus.BadArg("bad_arg", f"{key} must be a number")
        return float(value)

    def _set_velocity(self, req: bus.Request) -> dict[str, Any]:
        self._movement_gates(req)
        forward, right, up = (self._number(req, k) for k in ("forward", "right", "up"))
        yaw_rate = self._number(req, "yaw_rate", 0.0)
        clamped = False
        speed = (forward**2 + right**2) ** 0.5
        if speed > self.limits["max_speed_mps"]:
            scale = self.limits["max_speed_mps"] / speed
            forward, right, clamped = forward * scale, right * scale, True
        if abs(up) > self.limits["max_climb_mps"]:
            up, clamped = max(-self.limits["max_climb_mps"], min(self.limits["max_climb_mps"], up)), True
        if up > 0 and self.alt_m >= self.limits["max_alt_m"]:
            up, clamped = 0.0, True  # an up that would climb above max_alt_m is cut to 0
        if abs(yaw_rate) > self.limits["max_yaw_rate_dps"]:
            yaw_rate, clamped = max(-self.limits["max_yaw_rate_dps"], min(self.limits["max_yaw_rate_dps"], yaw_rate)), True
        return {"applied": {"forward": round(forward, 4), "right": round(right, 4), "up": up, "yaw_rate": yaw_rate}, "clamped": clamped}

    def _set_altitude(self, req: bus.Request) -> dict[str, Any]:
        self._movement_gates(req)
        alt = self._number(req, "alt_m")
        applied: dict[str, float] = {}
        clamped = False
        if alt > self.limits["max_alt_m"]:
            alt, clamped = self.limits["max_alt_m"], True
        applied["alt_m"] = alt
        if "climb_mps" in req.args:
            climb = self._number(req, "climb_mps")
            if climb > self.limits["max_climb_mps"]:
                climb, clamped = self.limits["max_climb_mps"], True
            applied["climb_mps"] = climb
        return {"applied": applied, "clamped": clamped}

    def _hold(self, req: bus.Request) -> dict[str, Any]:
        self._need_lease(req)  # accepted in any mode; a no-op outside GUIDED
        if self.mode == GUIDED:
            self.holds += 1
        return {}

    def _gripper(self, req: bus.Request) -> Any:
        self._need_lease(req)
        action = req.args.get("action")
        if action not in ("open", "close"):
            raise bus.BadArg("bad_arg", "action must be 'open' or 'close'")
        if self.gripper_delay_s <= 0:
            return {"action": action}
        assert self.server is not None
        server = self.server
        timer = threading.Timer(self.gripper_delay_s, lambda: server.reply(req, {"action": action}))
        timer.daemon = True
        self._timers.append(timer)
        timer.start()
        return bus.DEFERRED

    # -- telemetry helpers --
    def publish_status(self, **over: Any) -> None:
        lease = None if self.lease_token is None else {"client": self.lease_client, "expires_in_s": 1.0}
        self.publish("fc.status", status_payload(self.mode, self.armed, self.connected, lease, **over))

    def publish_all(self) -> None:
        for topic, payload in fc_payloads().items():
            self.publish(topic, payload)
        self.publish_status()


class FakeEsp32(FakeService):
    """A fake `swarm-comm` with the commands of contract §8 (see the module docstring)."""

    MAX_DATA_BYTES = 180

    def __init__(self, connected: bool = True, peers: tuple[str, ...] = ("DRONE_2", "DRONE_3"), tx_delay_s: float | None = 0.01,
                 uwb: bool = False) -> None:
        super().__init__("esp32")
        self.uwb = uwb  # track E: U5 - `publish_all` adds the UWB caps/status.uwb (and keeps publishing `esp32.ranges` either way)
        self.connected = connected
        self.peer_ids = list(peers)
        self.tx_delay_s = tx_delay_s  # None: no `esp32.tx` follows a send (a wait_tx timeout)
        self.tx_extra: dict[str, Any] = {}  # e.g. {"ok": False, "reason": "queue_full"} forces a failed delivery
        self.seq = 0
        self.sent: list[dict[str, Any]] = []  # the sends that were queued: seq, to, data
        self.handlers = {"send": self._send, "peers": self._peers}
        self._timers: list[threading.Timer] = []

    def stop(self) -> None:
        super().stop()
        for timer in self._timers:
            timer.cancel()
            timer.join(2)

    def _peers(self, req: bus.Request) -> dict[str, Any]:
        return {"peers": esp32_peers_payload(*(esp32_peer(p) for p in self.peer_ids))["peers"]}

    def _send(self, req: bus.Request) -> dict[str, Any]:
        to, data = req.args.get("to"), req.args.get("data")
        if not isinstance(to, str) or not to:
            raise bus.BadArg("bad_arg", "to must be a non-empty string")
        if not isinstance(data, dict):
            raise bus.BadArg("bad_arg", "data must be an object")
        if len(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > self.MAX_DATA_BYTES:
            raise bus.BadArg("bad_arg", f"data is over {self.MAX_DATA_BYTES} bytes")
        if not self.connected:
            raise bus.DeviceUnavailable("device_unavailable", "the ESP32 is not connected")
        self.seq += 1
        seq = self.seq
        self.sent.append({"seq": seq, "to": to, "data": data})
        known = to == "*" or to in self.peer_ids
        result = {"seq": seq, "to": to, "ok": known, "reason": None if known else "no_peer", **self.tx_extra}
        if self.tx_delay_s is not None:  # published after the reply, like the real service
            timer = threading.Timer(self.tx_delay_s, lambda: self.publish("esp32.tx", with_header(result)))
            timer.daemon = True
            self._timers.append(timer)
            timer.start()
        return {"seq": seq}

    def publish_all(self) -> None:
        for topic, payload in esp32_payloads().items():
            if self.uwb and topic == "esp32.link":
                payload = {**payload, "caps": [*payload["caps"], "uwb"]}
            elif self.uwb and topic == "esp32.status":
                payload = {**payload, "uwb": uwb_status_object()}
            self.publish(topic, payload)
