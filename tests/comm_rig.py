"""swarm-comm (swarm.comm.service) against the UART simulator `FakeEsp32` (a pty), without ZeroMQ.

`Rig` drives `CommService.step()` in the test's own thread, in real time, with short timings. The bus side is recorded:
`RecordingPublisher` keeps every topic payload, `RecordingServer` keeps the replies of deferred commands (`reply` /
`reply_error`). `rig.command("send", {...})` calls the handler like the command server would and, for a DEFERRED answer, steps
the service until the reply arrives. Real-socket tests (the DEFERRED reply over ZeroMQ, `swarm.api`) build their own service.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from fake_esp32 import FakeEsp32, Mode

from swarm import bus
from swarm.comm.service import CommService, FcFeed, Timings
from swarm.comm.settings import CommSettings, MeshConfig, UwbConfig
from swarm.comm.uart import PortError, Uart

FAST = Timings(
    info_try_s=0.15, info_tries=3, down_retry_s=0.2, config_try_s=0.15, config_tries=3, silent_s=0.7, probe_s=0.15, probe_tries=2,
    peers_s=0.1, peers_min_gap_s=0.03, link_s=0.3, service_s=0.1, send_timeout_s=0.4, abandoned_keep_s=1.0, reopen_min_s=0.05,
    reopen_max_s=0.2, uptime_slack_s=0.4, dup_id_hold_s=0.6, log_interval_s=0.01, max_wait_ms=5,
)  # fmt: skip

FAST_MESH = MeshConfig(channel=1, tx_power_dbm=8, state_hz=10, state_max_age_ms=500, peer_timeout_ms=3000, announce_ms=1000)


class RecordingPublisher:
    def __init__(self, order: list[str] | None = None) -> None:
        self.messages: list[tuple[str, dict[str, Any]]] = []
        self.order = order if order is not None else []  # shared with the server: "reply:<id>" and "publish:<topic>" in the order they happened

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        self.messages.append((topic, payload))
        self.order.append(f"publish:{topic}")

    def topic(self, name: str) -> list[dict[str, Any]]:
        return [p for t, p in self.messages if t == name]

    def last(self, name: str) -> dict[str, Any] | None:
        found = self.topic(name)
        return found[-1] if found else None

    def clear(self, name: str | None = None) -> None:
        self.messages = [] if name is None else [(t, p) for t, p in self.messages if t != name]


class RecordingServer:
    def __init__(self, order: list[str] | None = None) -> None:
        self.replies: dict[str, dict[str, Any]] = {}  # request id -> {"ok": True, "result": ...} | {"ok": False, "code", "msg"}
        self.order = order if order is not None else []

    def poll(self, timeout_ms: int = 0) -> int:
        return 0

    def reply(self, req: bus.Request, result: dict[str, Any]) -> None:
        self.replies[req.id] = {"ok": True, "result": result}
        self.order.append(f"reply:{req.id}")

    def reply_error(self, req: bus.Request, code: str, msg: str, **details: Any) -> None:
        self.replies[req.id] = {"ok": False, "code": code, "msg": msg, **details}
        self.order.append(f"reply:{req.id}")

    def close(self) -> None:
        pass


class FlakyUart(Uart):
    """A `Uart` whose reads and writes can be made to fail like an unplugged port."""

    broken = False

    def poll(self) -> list[dict[str, Any]]:
        if self.broken:
            raise PortError("read failed: device disconnected")
        return super().poll()

    def send(self, cmd: str, **fields: Any) -> None:
        if self.broken:
            raise PortError("write failed: device disconnected")
        super().send(cmd, **fields)


class Rig:
    def __init__(
        self,
        fake: FakeEsp32,
        *,
        drone_id: str | None = "DRONE_1",
        mesh: MeshConfig = FAST_MESH,
        problems: tuple[str, ...] = (),
        timings: Timings = FAST,
        settings: CommSettings | None = None,
        fatal: str | None = None,
        opener: Callable[[], Uart] | None = None,
        fc_latest: dict[str, Any] | None = None,
        uwb: UwbConfig | None = None,  # track E: U5
        uwb_require: bool = False,  # track E: U5
    ) -> None:
        self.fake = fake
        self.settings = settings or CommSettings(
            port=fake.port, drone_id=drone_id, mesh=mesh, uwb=uwb or UwbConfig(), uwb_require=uwb_require, problems=problems
        )
        self.order: list[str] = []
        self.pub = RecordingPublisher(self.order)
        self.server = RecordingServer(self.order)
        self.fc = FcFeed(None)
        self.fc.latest = fc_latest if fc_latest is not None else {}
        self.uarts: list[FlakyUart] = []
        self.open_allowed = True
        self._opener = opener
        self.service = CommService(self.settings, fatal, self._open, self.pub, self.server, self.fc, timings=timings)
        self._request = 0

    def _open(self) -> Uart:
        if not self.open_allowed:
            raise PortError(f"cannot open {self.fake.port}: no such device")
        if self._opener is not None:
            return self._opener()
        link = Uart.open(self.fake.port, self.settings.baud).link
        uart = FlakyUart(link)
        self.uarts.append(uart)
        return uart

    # ---- driving ------------------------------------------------------------------------------------------------------

    def until(self, condition: Callable[[], Any], timeout_s: float = 5.0, what: str = "the condition") -> Any:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            self.service.step()
            value = condition()
            if value:
                return value
        raise AssertionError(f"timed out after {timeout_s} s waiting for {what}\nservice: {self.service.health(time.monotonic())}, phase {self.service.phase}")

    def run(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.service.step()

    def up(self, timeout_s: float = 5.0) -> None:
        self.until(lambda: self.service.phase == "up", timeout_s, "the link to come up")

    def state(self) -> tuple[str, str]:
        return self.service.health(time.monotonic())

    def service_state(self) -> str:
        return self.state()[0]

    # ---- commands -----------------------------------------------------------------------------------------------------

    def call(self, cmd: str, args: dict[str, Any] | None = None) -> Any:
        """The handler's direct answer: a dict, `bus.DEFERRED`, or the raised CommandError. The request id is `rig.last_id`."""
        self._request += 1
        self.last_id = f"r{self._request}"
        req = bus.Request(self.last_id, "pytest", cmd, args or {})
        try:
            return self.service.handlers()[cmd](req)
        except bus.CommandError as exc:
            return exc

    def command(self, cmd: str, args: dict[str, Any] | None = None, timeout_s: float = 3.0) -> dict[str, Any]:
        """Like a client: returns {"ok": True, "result"} or {"ok": False, "code", "msg"}; a DEFERRED reply is waited for."""
        result = self.call(cmd, args)
        if isinstance(result, bus.CommandError):
            return {"ok": False, "code": result.code, "msg": result.msg}
        if result is bus.DEFERRED:
            request_id = self.last_id
            self.until(lambda: request_id in self.server.replies, timeout_s, f"the reply to {cmd}")
            self.service._flush_outbox()
            return self.server.replies[request_id]
        return {"ok": True, "result": result}


def make_rig(fake_device, mode: Mode | None = None, *, drone_id_on_board: str = "DRONE_1", peers: tuple[str, ...] = (), fw_mesh: bool = True, **rig_kwargs: Any) -> Rig:
    """`fw_mesh`: the simulated firmware speaks v2 (proto 2, caps mesh). `mesh=` (a MeshConfig) goes to the Rig."""
    fake = fake_device(mode or Mode(), mesh=fw_mesh, drone_id=drone_id_on_board, peers=peers)
    return Rig(fake, **rig_kwargs)
