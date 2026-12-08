#!/usr/bin/env python3
"""D4 drone acceptance of the swarm-fc command channel, in ONE process (the lease lives at most 2 s, Python starts in ~1 s).

    swarm-run fc_cmd_check.py [--json]
    swarm-run fc_cmd_check.py --restart-check [--json]     # then kill swarm-fc from a second shell when asked

Uses only the bus: `snapshot`, the lease and movement commands of the `fc` namespace, and `swarm.api` for one step.
It never opens MAVLink and has no mode, arm or tool command at all.

HARD GUARD (exit 3, nothing but `snapshot` was sent): `fc.status` must exist, `connected` true, `guided` false,
`mode != "GUIDED"` and `armed` false. The guard is re-read (a fresh snapshot) right before every movement or `hold`
command; if it fails mid-run the script stops at once, releases the lease it holds and exits 3.

Default run (steps 1-11): lease acquire/held/renew/release/expiry, `not_guided` for set_velocity and set_altitude,
`hold`, bad arguments, `drone.fc.control()` -> NotGuided, and the proof that the outgoing counters
(`fc.service.sent`) show 0 SET_POSITION_TARGET_LOCAL_NED and 0 COMMAND_LONG/211.
Exit codes: 0 all PASS, 1 a step failed, 2 no answer from swarm-fc, 3 the guard failed.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from swarm import bus  # noqa: E402

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_NO_SERVICE = 2
EXIT_GUARD = 3

NS = "fc"
CLIENT = "d4check"
SETPOINT_KEY = "SET_POSITION_TARGET_LOCAL_NED"
GRAB_KEY = "COMMAND_LONG/211"
RECONNECT_KEYS = ("COMMAND_LONG/511", "COMMAND_LONG/512")
STATUS_STALE_S = 5.0          # fc.status older than this is not trusted by the guard
POLL_S = 0.05


class GuardAbort(Exception):
    """The guard failed: the run stops, the lease is released, exit 3."""


class NoService(Exception):
    """swarm-fc did not answer a snapshot."""


class Run:
    def __init__(self, as_json: bool, command_timeout_s: float = 1.0) -> None:
        self.as_json = as_json
        self.client = bus.CommandClient(NS, CLIENT, timeout_s=command_timeout_s)
        self.token: str | None = None        # the lease this process holds (released on any abort)
        self.passed = 0
        self.failed = 0
        self.n = 0

    # ---- output ---------------------------------------------------------------------------------------------------

    def step(self, name: str, expected: str, got: str, ok: bool) -> bool:
        self.n += 1
        self.passed += ok
        self.failed += not ok
        result = "PASS" if ok else "FAIL"
        if self.as_json:
            print(json.dumps({"step": self.n, "name": name, "expected": expected, "got": got, "result": result}), flush=True)
        else:
            print(f"[{self.n:2d}] {name} | expected: {expected} | got: {got} | {result}", flush=True)
        return ok

    def say(self, text: str, **fields: Any) -> None:
        print(json.dumps({"info": text, **fields}) if self.as_json else text, flush=True)

    def summary(self) -> int:
        if self.as_json:
            print(json.dumps({"summary": {"pass": self.passed, "fail": self.failed}}), flush=True)
        else:
            print(f"{self.passed} PASS / {self.failed} FAIL", flush=True)
        return EXIT_OK if self.failed == 0 else EXIT_FAIL

    # ---- the bus --------------------------------------------------------------------------------------------------

    def topics(self) -> dict[str, Any]:
        try:
            return snapshot_topics(self.client)
        except bus.CommandTimeout as exc:
            raise NoService(f"no answer from swarm-fc ({exc.msg}); is it running? (systemctl status swarm-fc)") from None

    def guard(self, label: str = "start") -> dict[str, Any]:
        """A fresh snapshot; raises GuardAbort unless the FC is connected, not GUIDED and disarmed."""
        topics = self.topics()
        problem = guard_problem(topics.get("fc.status"))
        if problem:
            raise GuardAbort(f"GUARD FAILED ({label}): {problem}")
        return topics

    def call(self, cmd: str, args: dict[str, Any] | None = None, lease: str | None = None) -> tuple[dict[str, Any] | None, str | None, str]:
        """(result, error code, text) of one command; a missing reply is code `timeout`."""
        try:
            return self.client.call(cmd, args or {}, lease=lease), None, ""
        except bus.CommandTimeout as exc:
            return None, "timeout", exc.msg
        except bus.CommandError as exc:
            return None, exc.code, f"{exc.code}: {exc.msg}" + (f" {json.dumps(exc.details, sort_keys=True)}" if exc.details else "")

    def release(self) -> None:
        """Best effort: give the lease back if this process still holds one."""
        token, self.token = self.token, None
        if token is None:
            return
        try:
            self.client.call("release", {}, lease=token, timeout_s=0.5)
        except bus.CommandError:
            pass                                    # expired or the service is gone: the lease ends by itself

    def wait_status(self, predicate: Any, timeout_s: float = 1.0) -> dict[str, Any] | None:
        """Poll the snapshot until `predicate(fc.status)` holds; returns that fc.status (None on timeout)."""
        deadline = time.monotonic() + timeout_s
        while True:
            status = self.topics().get("fc.status")
            if isinstance(status, dict) and predicate(status):
                return status
            if time.monotonic() >= deadline:
                return None
            time.sleep(POLL_S)

    def close(self) -> None:
        self.release()
        self.client.close()


def snapshot_topics(client: bus.CommandClient) -> dict[str, Any]:
    return client.call("snapshot").get("topics", {})


def guard_problem(status: Any, now_ms: int | None = None) -> str | None:
    """Why the guard fails for this `fc.status` payload (None = the FC is connected, not GUIDED and disarmed)."""
    if not isinstance(status, dict):
        return "fc.status does not exist (swarm-fc just started, or it is not publishing)"
    now = bus.now_ms() if now_ms is None else now_ms
    ts = status.get("ts_ms")
    if isinstance(ts, int) and now - ts > STATUS_STALE_S * 1000:
        return f"fc.status is {(now - ts) / 1000:.1f} s old (stale)"
    if status.get("connected") is not True:
        return "the FC is not connected"
    if status.get("guided") is not False or status.get("mode") == "GUIDED":
        return f"the FC is GUIDED (mode {status.get('mode')})"
    if status.get("armed") is not False:
        return "the FC is armed"
    return None


def sent_of(topics: dict[str, Any]) -> dict[str, int] | None:
    sent = (topics.get("fc.service") or {}).get("sent")
    return {str(k): int(v) for k, v in sent.items()} if isinstance(sent, dict) else None


def state_of(status: dict[str, Any]) -> str:
    return f"mode={status.get('mode')} armed={status.get('armed')} connected={status.get('connected')} lease={status.get('lease')}"


def lease_client(status: dict[str, Any] | None) -> str | None:
    lease = (status or {}).get("lease")
    return lease.get("client") if isinstance(lease, dict) else None


def expect_error(run: Run, name: str, code: str, cmd: str, args: dict[str, Any], lease: str | None, contains: str = "") -> bool:
    _, got_code, text = run.call(cmd, args, lease=lease)
    ok = got_code == code and contains in text
    return run.step(name, code + (f" (msg has {contains!r})" if contains else ""), text or "ok", ok)


def before_snapshot(run: Run) -> tuple[dict[str, Any], dict[str, int] | None]:
    topics = run.guard("before any command")
    deadline = time.monotonic() + 2.5               # fc.service is published once a second
    while sent_of(topics) is None and time.monotonic() < deadline:
        time.sleep(0.2)
        topics = run.topics()
    return topics, sent_of(topics)


# ------------------------------------------------------------------------------------------------ default run

def default_run(run: Run) -> int:
    topics, sent0 = before_snapshot(run)
    status0 = topics["fc.status"]
    run.step("before: fc.status + fc.service.sent", "snapshot has both", f"{state_of(status0)} sent={sent0}", sent0 is not None)

    # 2-3 acquire, a second client
    result, code, text = run.call("acquire", {"client": "d4check-a", "ttl_s": 2.0})
    token = result.get("lease") if result else None
    run.token = token
    seen = run.wait_status(lambda s: lease_client(s) == "d4check-a", 1.0)
    run.step("acquire d4check-a ttl 2.0", "a token and fc.status.lease.client == d4check-a",
             f"token={'yes' if token else 'no'} lease={None if seen is None else seen.get('lease')} {text}".strip(),
             bool(token) and seen is not None)
    expect_error(run, "acquire d4check-b", "lease_held", "acquire", {"client": "d4check-b", "ttl_s": 2.0}, None, "d4check-a")
    # held_by is checked on the detail too
    _, _, held_text = run.call("acquire", {"client": "d4check-b", "ttl_s": 2.0})
    run.step("acquire d4check-b: held_by", "held_by == d4check-a", held_text, '"held_by": "d4check-a"' in held_text)

    # 4-6 movement refused, hold accepted (guard re-read before each)
    run.guard("before set_velocity")
    expect_error(run, "set_velocity forward 0.1", "not_guided", "set_velocity", {"forward": 0.1, "right": 0.0, "up": 0.0}, token,
                 str(status0.get("mode")))
    run.guard("before set_altitude")
    expect_error(run, "set_altitude 1.0", "not_guided", "set_altitude", {"alt_m": 1.0}, token)
    run.guard("before hold")
    result, code, text = run.call("hold", {}, lease=token)
    run.step("hold", "{}", text or json.dumps(result), result == {})

    # 7 renew, release
    result, code, text = run.call("renew", {}, lease=token)
    run.step("renew", "expires_in_s > 0", text or json.dumps(result),
             bool(result) and isinstance(result.get("expires_in_s"), int | float) and result["expires_in_s"] > 0)
    result, code, text = run.call("release", {}, lease=token)
    run.token = None
    gone = run.wait_status(lambda s: s.get("lease") is None, 1.0)
    run.step("release", "{} and fc.status.lease null", f"{text or json.dumps(result)} lease_null={gone is not None}",
             result == {} and gone is not None)

    # 8 expiry
    result, code, text = run.call("acquire", {"client": "d4check-a", "ttl_s": 0.2})
    short = result.get("lease") if result else None
    time.sleep(0.6)
    run.guard("before set_velocity on an expired lease")
    expect_error(run, "expired lease: set_velocity", "lease_required", "set_velocity", {"forward": 0.1, "right": 0.0, "up": 0.0}, short)
    run.wait_status(lambda s: s.get("lease") is None, 1.0)

    # 9 bad arguments (with a live lease, so the argument check is what answers)
    result, code, text = run.call("acquire", {"client": "d4check-a", "ttl_s": 2.0})
    token = result.get("lease") if result else None
    run.token = token
    run.guard("before bad set_velocity")
    expect_error(run, "set_velocity forward 'x'", "bad_arg", "set_velocity", {"forward": "x", "right": 0.0, "up": 0.0}, token)
    run.guard("before bad set_altitude")
    expect_error(run, "set_altitude -1", "bad_arg", "set_altitude", {"alt_m": -1}, token)
    run.call("release", {}, lease=token)
    run.token = None
    expect_error(run, "acquire ttl 5", "bad_arg", "acquire", {"client": "d4check-a", "ttl_s": 5}, None)

    # 10 swarm.api
    api_step(run)

    # 11 after
    after_steps(run, status0, sent0)
    return run.summary()


def api_step(run: Run) -> None:
    from swarm.api import Drone, NotGuided

    run.guard("before the swarm.api step")
    got, ok = "no exception", False
    try:
        with Drone(client="d4check-api", snapshot_timeout_s=0.5) as drone:
            with drone.fc.control(ttl_s=2.0) as ctl:
                try:
                    ctl.set_velocity(0.1, 0.0, 0.0)
                except NotGuided as exc:
                    got, ok = f"NotGuided: {exc}", True
                except Exception as exc:  # noqa: BLE001 - report whatever came out
                    got = f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # noqa: BLE001
        got = f"{type(exc).__name__}: {exc} (Drone/control failed)"
    released = run.wait_status(lambda s: s.get("lease") is None, 1.0) is not None
    run.step("swarm.api control().set_velocity", "NotGuided, lease released on leaving the block",
             f"{got}; lease_null={released}", ok and released)


def after_steps(run: Run, status0: dict[str, Any], sent0: dict[str, int] | None) -> None:
    topics = run.topics()
    seq0 = (topics.get("fc.service") or {}).get("seq")
    deadline = time.monotonic() + 2.5               # a fc.service newer than the last command covers every send
    while time.monotonic() < deadline:
        service = topics.get("fc.service") or {}
        if service.get("seq") is not None and service.get("seq") != seq0:
            break
        time.sleep(0.1)
        topics = run.topics()
    sent1 = sent_of(topics)
    if sent0 is None or sent1 is None:
        run.step("after: sent deltas", f"{SETPOINT_KEY} +0 and {GRAB_KEY} +0", f"no fc.service.sent (before={sent0} after={sent1})", False)
    else:
        deltas = {key: sent1.get(key, 0) - sent0.get(key, 0) for key in sorted(set(sent0) | set(sent1))}
        note = "".join(f" ({key} grew: an FC reconnect, reported only)" for key in RECONNECT_KEYS if deltas.get(key))
        ok = deltas.get(SETPOINT_KEY, 0) == 0 and deltas.get(GRAB_KEY, 0) == 0
        run.step("after: sent deltas", f"{SETPOINT_KEY} +0, {GRAB_KEY} +0 (HEARTBEAT may grow)",
                 " ".join(f"{k}:+{v}" for k, v in deltas.items()) + note, ok)
    status1 = topics.get("fc.status") or {}
    same = status1.get("mode") == status0.get("mode") and status1.get("armed") == status0.get("armed")
    run.step("after: mode and armed unchanged", f"mode={status0.get('mode')} armed={status0.get('armed')}",
             f"mode={status1.get('mode')} armed={status1.get('armed')}", same)


# ------------------------------------------------------------------------------------------------ restart check

def restart_check(run: Run, wait_s: float) -> int:
    topics, _ = before_snapshot(run)
    result, _, text = run.call("acquire", {"client": "d4check-restart", "ttl_s": 2.0})
    token = result.get("lease") if result else None
    run.token = token
    run.step("acquire d4check-restart ttl 2.0", "a token", text or "token", bool(token))
    if not token:
        return run.summary()
    ping, _, _ = run.call("ping")
    uptime0 = ping.get("uptime_s") if ping else None
    run.say('READY: kill swarm-fc now (e.g. pkill -9 -f "swarm.fc")', uptime_s=uptime0)

    failed_at = answered_at = None
    last_uptime = uptime0
    deadline = time.monotonic() + wait_s
    next_renew = next_guard = 0.0
    while time.monotonic() < deadline and answered_at is None:
        now = time.monotonic()
        if now >= next_renew:                       # keep the lease alive: only a restart may end it
            run.call("renew", {}, lease=token)
            next_renew = now + 0.5
        if now >= next_guard and failed_at is None:
            run.guard("while waiting for the kill")
            next_guard = now + 2.0
        ping, code, _ = run.call("ping")
        if ping is None:
            failed_at = failed_at or time.monotonic()
        else:
            up = ping.get("uptime_s")
            restarted = failed_at is not None or (isinstance(up, int | float) and isinstance(last_uptime, int | float) and up < last_uptime - 0.5)
            if restarted:
                answered_at = time.monotonic()
            last_uptime = up
        time.sleep(0.1)
    if answered_at is None:
        run.release()
        run.step("restart detected", f"swarm-fc restarted within {wait_s:g} s", "no restart seen (no ping failure, uptime never dropped)", False)
        return run.summary()
    gap = f"{answered_at - failed_at:.2f} s from the first failed ping to the first answer" if failed_at else "no failed ping seen (restart faster than the poll)"
    run.step("restart detected", "uptime drops or ping fails then answers", f"{gap}; uptime_s {uptime0} -> {last_uptime}", True)

    run.token = None                                 # the old lease cannot survive a restart: nothing to release
    expect_error(run, "renew with the old token", "lease_required", "renew", {}, token)
    status = run.wait_status(lambda s: s.get("connected") is True, 10.0)
    run.step("fc.status.connected after the restart", "true within 10 s", f"{None if status is None else state_of(status)}", status is not None)
    deadline = time.monotonic() + 3.0
    sent = sent_of(run.topics())
    while sent is None and time.monotonic() < deadline:     # fc.service is published once a second
        time.sleep(0.2)
        sent = sent_of(run.topics())
    if sent is None:
        run.step("sent after the restart", f"{SETPOINT_KEY} 0, {GRAB_KEY} 0", "no fc.service.sent", False)
    else:
        ok = sent.get(SETPOINT_KEY, 1) == 0 and sent.get(GRAB_KEY, 1) == 0
        run.step("sent after the restart", f"{SETPOINT_KEY} 0, {GRAB_KEY} 0 (counters restart at 0)",
                 " ".join(f"{k}:{v}" for k, v in sent.items()), ok)
    return run.summary()


# ------------------------------------------------------------------------------------------------ main

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--json", action="store_true", help="one JSON object per line instead of text")
    p.add_argument("--restart-check", action="store_true", help="task 5.6: hold a lease and wait for you to kill swarm-fc")
    p.add_argument("--wait-s", type=float, default=60.0, help="--restart-check: how long to wait for the restart (default 60)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    try:
        run = Run(ns.json)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_NO_SERVICE
    try:
        return restart_check(run, ns.wait_s) if ns.restart_check else default_run(run)
    except GuardAbort as exc:
        run.release()
        print(f"{exc}\nABORTED (exit 3): the lease, if held, was released", file=sys.stderr)
        return EXIT_GUARD
    except NoService as exc:
        run.release()
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_NO_SERVICE
    except KeyboardInterrupt:
        run.release()
        print("interrupted, lease released", file=sys.stderr)
        return EXIT_FAIL
    finally:
        run.close()


if __name__ == "__main__":
    raise SystemExit(main())
