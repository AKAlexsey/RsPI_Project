"""swarm.bus command channel (contract §6) and the stub runtime: ROUTER/DEALER over ipc:// in a temp run dir."""

import json
import logging
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import zmq

from swarm import bus, runtime

APP = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture(autouse=True)
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path))
    return tmp_path


@contextmanager
def serving(name="svc", handlers=None, **kwargs):
    """A CommandServer polled by its own thread (the thread that owns the socket)."""
    kwargs.setdefault("service", name)
    kwargs.setdefault("version", "1.2.3")
    server = bus.CommandServer(name, handlers or {}, **kwargs)
    stop = threading.Event()
    thread = threading.Thread(target=server.serve_forever, args=(stop, 10), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        stop.set()
        thread.join(5)
        server.close()


def raw_exchange(name, payload, timeout_ms=2000):
    """Send raw bytes as a DEALER and return the one reply frame (None on timeout)."""
    ctx = zmq.Context()
    sock = ctx.socket(zmq.DEALER)
    sock.setsockopt(zmq.LINGER, 0)
    sock.connect(bus.cmd_endpoint(name))
    try:
        sock.send(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
        if not sock.poll(timeout_ms):
            return None
        return json.loads(sock.recv())
    finally:
        sock.close()
        ctx.term()


def request(**fields):
    base = {"v": 1, "id": "t-1", "client": "pytest", "cmd": "ping", "args": {}}
    base.update(fields)
    return {k: v for k, v in base.items() if v is not ...}


# 1. round trip and the built-ins -------------------------------------------------------------------------------------


def test_round_trip_with_handler_and_builtins():
    seen = []

    def echo(req):
        seen.append(req)
        return {"echo": req.args, "client": req.client, "lease": req.lease}

    with bus.Publisher("svc") as pub, serving(handlers={"echo": echo}, snapshot=pub.snapshot):
        pub.publish("svc.health", {"v": 1, "x": 1})
        pub.publish("svc.frame", {"big": [0] * 100})
        with bus.CommandClient("svc", "pytest") as client:
            assert client.call("echo", {"a": 1}, lease="tok") == {"echo": {"a": 1}, "client": "pytest", "lease": "tok"}
            assert 0 <= client.call("ping")["uptime_s"] < 5
            assert client.call("version") == {"contract": 1, "service": "svc", "version": "1.2.3"}
            assert client.call("snapshot") == {"topics": {"svc.health": {"v": 1, "x": 1}}}  # no *.frame
    assert seen[0].cmd == "echo" and seen[0].id.startswith("pytest-")


def test_snapshot_is_empty_without_a_callable_and_handlers_cannot_override_builtins(caplog):
    with caplog.at_level(logging.WARNING), serving(handlers={"ping": lambda req: {"fake": True}}):
        with bus.CommandClient("svc", "pytest") as client:
            assert client.call("snapshot") == {"topics": {}}
            assert "uptime_s" in client.call("ping")
    assert "can't be overridden" in caplog.text


def test_bind_failure_closes_the_socket_and_raises(tmp_path, monkeypatch):
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path / "missing"))
    with pytest.raises(zmq.ZMQError):
        bus.CommandServer("x", {}, service="x", version="1")


# 2. validation and error mapping ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "echoed_id"),
    [
        (b"this is not json", None),
        (b"\xff\xfe", None),
        (b'["not", "an", "object"]', None),
        (request(id=...), None),
        (request(id=5), None),
        (request(cmd=...), "t-1"),
        (request(cmd=7), "t-1"),
        (request(v=2), "t-1"),
        (request(v=...), "t-1"),
        (request(v=True), "t-1"),
        (request(args=[1, 2]), "t-1"),
        (request(args=None), "t-1"),
        (request(lease=5), "t-1"),
    ],
)
def test_bad_request(payload, echoed_id):
    with serving():
        reply = raw_exchange("svc", payload)
    assert reply["ok"] is False and reply["v"] == 1
    assert reply["error"]["code"] == "bad_request" and reply["error"]["msg"]
    assert reply["id"] == echoed_id


def test_unknown_cmd_and_missing_client_is_tolerated():
    with serving(handlers={"x": lambda req: {"client": req.client}}):
        reply = raw_exchange("svc", request(cmd="nope"))
        assert reply["error"]["code"] == "unknown_cmd" and reply["id"] == "t-1"
        assert raw_exchange("svc", request(cmd="x", client=...))["result"] == {"client": "?"}
        with bus.CommandClient("svc", "pytest") as client, pytest.raises(bus.UnknownCmd) as exc:
            client.call("nope")
        assert exc.value.code == "unknown_cmd"


def test_multipart_that_is_not_identity_plus_payload_is_dropped_and_logged(caplog):
    ctx = zmq.Context()
    sock = ctx.socket(zmq.DEALER)
    sock.setsockopt(zmq.LINGER, 0)
    sock.connect(bus.cmd_endpoint("svc"))
    try:
        with caplog.at_level(logging.WARNING), serving():
            sock.send_multipart([b"one", b"two"])  # the ROUTER sees [identity, one, two]
            assert not sock.poll(300)  # no reply
            with bus.CommandClient("svc", "pytest") as client:
                assert "uptime_s" in client.call("ping")  # still serving
    finally:
        sock.close()
        ctx.term()
    assert "dropped a message with 3 frames" in caplog.text


def test_command_error_with_details_maps_to_the_typed_exception():
    def lease(req):
        raise bus.LeaseHeld(msg="held by other", details={"held_by": "other"})

    with serving(handlers={"lease": lease}), bus.CommandClient("svc", "pytest") as client:
        with pytest.raises(bus.LeaseHeld) as exc:
            client.call("lease")
    assert exc.value.code == "lease_held" and exc.value.msg == "held by other"
    assert exc.value.details == {"held_by": "other"}
    assert isinstance(exc.value, bus.CommandError)


@pytest.mark.parametrize("code", sorted(bus.ERRORS))
def test_every_contract_code_has_its_exception_class(code):
    def fail(req):
        raise bus.ERRORS[code](msg="why")

    with serving(handlers={"fail": fail}), bus.CommandClient("svc", "pytest") as client:
        with pytest.raises(bus.ERRORS[code]) as exc:
            client.call("fail")
    assert type(exc.value) is bus.ERRORS[code] and exc.value.code == code


def test_contract_codes_are_exactly_the_documented_set():
    assert set(bus.ERRORS) == {
        "bad_request", "unknown_cmd", "bad_arg", "lease_required", "lease_held", "not_guided", "not_armed",
        "not_allowed", "fc_unavailable", "device_unavailable", "rejected", "internal",
    }  # fmt: skip


def test_unknown_code_from_a_handler_is_sent_as_internal_and_logged(caplog):
    def odd(req):
        raise bus.CommandError("brand_new_code", "secret text", {"extra": 1})

    with caplog.at_level(logging.WARNING), serving(handlers={"odd": odd}):
        reply = raw_exchange("svc", request(cmd="odd"))
        assert reply["ok"] is False and reply["error"] == {"code": "internal", "msg": "internal error"}  # no details, no handler text
        with bus.CommandClient("svc", "pytest") as client:
            with pytest.raises(bus.Internal):
                client.call("odd")
            assert "uptime_s" in client.call("ping")  # still serving
    assert "non-contract code 'brand_new_code'" in caplog.text


def test_client_maps_an_unknown_wire_code_to_the_base_exception():
    """A newer service may send a code this client does not know: a raw ROUTER plays that service."""
    ctx = zmq.Context()
    router = ctx.socket(zmq.ROUTER)
    router.setsockopt(zmq.LINGER, 0)
    router.bind(bus.cmd_endpoint("svc"))

    def answer():
        if router.poll(3000):
            identity, raw = router.recv_multipart()
            req = json.loads(raw)
            error = {"code": "brand_new_code", "msg": "from a newer service", "extra": 1}
            router.send_multipart([identity, json.dumps({"v": 1, "id": req["id"], "ok": False, "error": error}).encode()])

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        with bus.CommandClient("svc", "pytest") as client:
            with pytest.raises(bus.CommandError) as exc:
                client.call("anything")
    finally:
        thread.join(5)
        router.close()
        ctx.term()
    assert type(exc.value) is bus.CommandError
    assert (exc.value.code, exc.value.msg, exc.value.details) == ("brand_new_code", "from a newer service", {"extra": 1})


# 3. handler failures -------------------------------------------------------------------------------------------------


def test_handler_exception_gives_internal_and_the_server_keeps_running(caplog):
    def boom(req):
        raise ValueError("secret detail")

    with caplog.at_level(logging.WARNING), serving(handlers={"boom": boom, "bad": lambda req: ["not", "a", "dict"]}):
        with bus.CommandClient("svc", "pytest") as client:
            with pytest.raises(bus.Internal) as exc:
                client.call("boom")
            assert "secret detail" not in exc.value.msg  # the traceback is logged, not sent
            with pytest.raises(bus.Internal):
                client.call("bad")
            assert "uptime_s" in client.call("ping")
    assert "Traceback" in caplog.text and "ValueError: secret detail" in caplog.text


def test_successful_commands_are_not_logged_and_errors_log_one_line(caplog):
    def fail(req):
        raise bus.NotGuided(msg="FC mode is LOITER")

    with caplog.at_level(logging.DEBUG), serving(handlers={"fail": fail}), bus.CommandClient("svc", "pytest") as client:
        for _ in range(20):
            client.call("ping")
        assert caplog.records == []
        for _ in range(5):  # a client looping on an error must not flood the journal
            with pytest.raises(bus.NotGuided):
                client.call("fail")
    assert len(caplog.records) == 1 and "not_guided" in caplog.text


def test_slow_synchronous_handler_logs_one_warning(caplog, monkeypatch):
    monkeypatch.setattr(bus, "SLOW_HANDLER_S", 0.05)

    def slow(req):
        time.sleep(0.1)
        return {}

    with caplog.at_level(logging.WARNING), serving(handlers={"slow": slow}), bus.CommandClient("svc", "pytest") as client:
        client.call("slow")
        client.call("slow")
    warnings = [r for r in caplog.records if "took" in r.getMessage()]
    assert len(warnings) == 1 and "slow" in warnings[0].getMessage()


# 4. timeout ----------------------------------------------------------------------------------------------------------


def test_timeout_then_the_next_call_gets_its_own_reply():
    calls = []

    def sleepy(req):
        calls.append(req.args["n"])
        if req.args["n"] == 1:
            time.sleep(0.6)
        return {"n": req.args["n"]}

    with serving(handlers={"sleepy": sleepy}), bus.CommandClient("svc", "pytest", timeout_s=0.2) as client:
        start = time.monotonic()
        with pytest.raises(bus.CommandTimeout) as exc:
            client.call("sleepy", {"n": 1})
        assert time.monotonic() - start < 0.2 + 0.2
        assert exc.value.code == "timeout"
        # the server is still sleeping in call 1; the late reply for it must never be mistaken for call 2's
        assert client.call("sleepy", {"n": 2}, timeout_s=2.0) == {"n": 2}
        assert client.call("sleepy", {"n": 3}) == {"n": 3}
    assert calls == [1, 2, 3]


def test_timeout_is_one_deadline_for_connect_and_reply():
    with bus.CommandClient("nobody", "pytest", timeout_s=0.3) as client:
        start = time.monotonic()
        with pytest.raises(bus.CommandTimeout):
            client.call("ping")
        assert 0.25 < time.monotonic() - start < 0.5
        with pytest.raises(bus.CommandTimeout):
            client.call("ping", timeout_s=0.05)  # per-call override


def test_late_and_malformed_replies_are_dropped_and_the_wait_goes_on():
    ctx = zmq.Context()
    router = ctx.socket(zmq.ROUTER)
    router.setsockopt(zmq.LINGER, 0)
    router.bind(bus.cmd_endpoint("fake"))

    def fake_server():
        identity, raw = router.recv_multipart()
        req = json.loads(raw)
        for junk in (
            b"not json",
            b'["array"]',
            json.dumps({"v": 1, "id": "somebody-else", "ok": True, "result": {"late": True}}).encode(),
            json.dumps({"v": 1, "id": req["id"], "ok": "maybe"}).encode(),  # right id, malformed
        ):
            router.send_multipart([identity, junk])
        router.send_multipart([identity, json.dumps({"v": 1, "id": req["id"], "ok": True, "result": {"real": True}}).encode()])

    thread = threading.Thread(target=fake_server, daemon=True)
    thread.start()
    try:
        with bus.CommandClient("fake", "pytest") as client:
            assert client.call("anything") == {"real": True}
    finally:
        thread.join(2)
        router.close()
        ctx.term()


def test_ids_are_unique_across_client_instances_with_the_same_name():
    ids = []
    with serving(handlers={"id": lambda req: ids.append(req.id) or {}}):
        for _ in range(2):  # a restarted program reuses the client name and its counter starts again at 1
            with bus.CommandClient("svc", "prog") as client:
                client.call("id")
                client.call("id")
    assert len(set(ids)) == 4 and all(i.startswith("prog-") for i in ids)


# 5. server restart, in-process ----------------------------------------------------------------------------------------


def test_server_restart_in_process_never_delivers_the_timed_out_request():
    received = []

    def handler(req):
        received.append(req.args["n"])
        return {"n": req.args["n"]}

    with bus.CommandClient("svc", "pytest", timeout_s=0.3) as client:
        with serving(handlers={"work": handler}):
            assert client.call("work", {"n": 1}) == {"n": 1}
        # the server is gone: the request must wait for a connection, time out, and not stay queued
        with pytest.raises(bus.CommandTimeout):
            client.call("work", {"n": 2})
        with serving(handlers={"work": handler}):
            time.sleep(0.3)  # long enough for a queued request (if there were one) to be delivered
            assert received == [1]
            assert client.call("work", {"n": 3}, timeout_s=2.0) == {"n": 3}
    assert received == [1, 3]  # n=2 never arrived


# 6. server restart, real process --------------------------------------------------------------------------------------

CHILD_SERVER = textwrap.dedent(
    """
    import sys, threading
    sys.path.insert(0, {app!r})
    from swarm import bus
    server = bus.CommandServer("child", {{"echo": lambda req: dict(req.args)}}, service="child", version="1")
    print("ready", flush=True)
    server.serve_forever(threading.Event(), 20)
    """
).format(app=str(APP))


def start_child(run_dir):
    proc = subprocess.Popen(
        [sys.executable, "-c", CHILD_SERVER], stdout=subprocess.PIPE, text=True, env={"SWARM_RUN_DIR": str(run_dir), "PATH": "/usr/bin:/bin"}
    )
    assert proc.stdout.readline().strip() == "ready"
    return proc


def test_server_killed_and_restarted_as_a_process_the_client_recovers(run_dir):
    with bus.CommandClient("child", "pytest", timeout_s=0.5) as client:
        proc = start_child(run_dir)
        try:
            assert client.call("echo", {"a": 1}) == {"a": 1}
            proc.kill()  # kill -9: no clean shutdown, the socket file stays behind
            proc.wait(5)
            with pytest.raises(bus.CommandTimeout):
                client.call("echo", {"a": 2})
            proc = start_child(run_dir)
            deadline = time.monotonic() + 5
            while True:  # the same client object; it reconnects by itself
                try:
                    assert client.call("echo", {"a": 3}) == {"a": 3}
                    break
                except bus.CommandTimeout:
                    assert time.monotonic() < deadline, "client never recovered"
        finally:
            proc.kill()
            proc.wait(5)


# 7. deferred replies -------------------------------------------------------------------------------------------------


def test_deferred_replies_from_a_worker_thread():
    def later(req):
        def work():
            time.sleep(0.05)
            if req.args.get("fail"):
                server.reply_error(req, "rejected", "device said no", reason="NACK")
            else:
                server.reply(req, {"done": True})

        threading.Thread(target=work, daemon=True).start()
        return bus.DEFERRED

    with serving(handlers={"later": later}) as server, bus.CommandClient("svc", "pytest") as client:
        assert client.call("later") == {"done": True}
        with pytest.raises(bus.Rejected) as exc:
            client.call("later", {"fail": True})
        assert exc.value.msg == "device said no" and exc.value.details == {"reason": "NACK"}
        assert "uptime_s" in client.call("ping")  # the loop was never blocked


def test_poll_sends_deferred_replies_and_returns_the_request_count():
    captured = []
    handlers = {"later": lambda req: captured.append(req) or bus.DEFERRED}
    with bus.CommandServer("svc", handlers, service="svc", version="1") as server, bus.CommandClient("svc", "pytest", timeout_s=3.0) as client:
        result = {}
        caller = threading.Thread(target=lambda: result.update(client.call("later")), daemon=True)
        caller.start()
        deadline = time.monotonic() + 3
        handled = 0
        while not handled and time.monotonic() < deadline:
            handled = server.poll(50)
        assert handled == 1 and len(captured) == 1
        threading.Thread(target=server.reply, args=(captured[0], {"ok": 1}), daemon=True).start()
        while caller.is_alive() and time.monotonic() < deadline:
            assert server.poll(20) == 0  # no new request: only the queued reply is flushed
        caller.join(1)
        assert result == {"ok": 1}


# 8. concurrency ------------------------------------------------------------------------------------------------------


def test_concurrent_callers_get_their_own_replies():
    errors = []

    def hammer(client, tag):
        try:
            for i in range(50):
                assert client.call("echo", {"tag": tag, "i": i}) == {"tag": tag, "i": i}
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with serving(handlers={"echo": lambda req: dict(req.args)}):
        with bus.CommandClient("svc", "one", timeout_s=3.0) as one, bus.CommandClient("svc", "two", timeout_s=3.0) as two:
            threads = [
                threading.Thread(target=hammer, args=(one, "a")),
                threading.Thread(target=hammer, args=(one, "b")),
                threading.Thread(target=hammer, args=(two, "c")),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
    assert errors == []
    assert not any(t.is_alive() for t in threads)


def test_closed_client_refuses_calls():
    client = bus.CommandClient("svc", "pytest")
    client.close()
    client.close()  # idempotent
    with pytest.raises(RuntimeError):
        client.call("ping")


# 9. the stub runtime -------------------------------------------------------------------------------------------------


def test_run_stub_publishes_service_health_and_answers_the_common_commands():
    stop = threading.Event()
    result = []
    thread = threading.Thread(
        target=lambda: result.append(runtime.run_stub("tof", 0.2, stop=stop, service_interval_s=0.05, poll_ms=10)), daemon=True
    )
    with bus.Subscriber("tof", topics=["tof."]) as sub:
        thread.start()
        try:
            msgs = []
            deadline = time.monotonic() + 5
            while len(msgs) < 3 and time.monotonic() < deadline:
                msg = sub.recv(timeout_ms=200)
                if msg:
                    msgs.append(msg)
            assert len(msgs) >= 3, "tof.service never arrived"
            topics = {topic for topic, _ in msgs}
            assert topics == {"tof.service"}  # the iteration 1 `tof.heartbeat` is gone
            payload = msgs[-1][1]
            assert payload["v"] == 1 and payload["state"] == "ok" and payload["detail"] == "stub"
            assert isinstance(payload["ts_ms"], int) and abs(payload["ts_ms"] - bus.now_ms()) < 5000
            assert payload["seq"] > msgs[0][1]["seq"] and payload["uptime_s"] >= 0

            with bus.CommandClient("tof", "pytest", timeout_s=2.0) as client:
                assert client.call("ping")["uptime_s"] >= 0
                assert client.call("version") == {"contract": 1, "service": "tof", "version": "stub"}
                assert "tof.service" in client.call("snapshot")["topics"]
                with pytest.raises(bus.UnknownCmd):
                    client.call("nope")
        finally:
            stop.set()
            thread.join(5)
    assert not thread.is_alive() and result == [0]


def test_run_stub_without_a_run_dir_logs_and_keeps_running(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path / "missing"))
    stop = threading.Event()
    thread = threading.Thread(target=runtime.run_stub, args=("fc", 0.05), kwargs={"stop": stop, "poll_ms": 10}, daemon=True)
    with caplog.at_level(logging.INFO):
        thread.start()
        time.sleep(0.25)
        assert thread.is_alive()
        stop.set()
        thread.join(5)
    assert not thread.is_alive()
    text = caplog.text
    assert text.count("not available") == 1 and "heartbeat #2" in text


def test_every_stub_module_uses_the_runtime():
    import importlib

    for name in ("fc", "tof", "comm", "logic"):
        # swarm.tof (N4) and swarm.comm (N7) are packages: their `__init__` imports nothing, the entry point is `<package>.service`.
        # swarm-comm publishes as the bus namespace `esp32` (contract §1), not `comm`.
        module = importlib.import_module(f"swarm.{name}.service" if name in ("tof", "comm") else f"swarm.{name}")
        assert module.NAME == {"comm": "esp32"}.get(name, name) and callable(module.main)


# 10. the bus_cmd.py debug CLI ----------------------------------------------------------------------------------------


def load_bus_cmd():
    import importlib.util

    path = APP / "scripts" / "bus_cmd.py"
    spec = importlib.util.spec_from_file_location("bus_cmd", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bus_cmd_exit_codes_and_output(capsys):
    cli = load_bus_cmd()

    def bad(req):
        raise bus.LeaseHeld(msg="held by other", details={"held_by": "other"})

    with serving("tof", handlers={"echo": lambda req: dict(req.args), "bad": bad}):
        assert cli.main(["tof", "ping"]) == 0
        assert "uptime_s" in json.loads(capsys.readouterr().out)

        assert cli.main(["tof", "version"]) == 0
        assert json.loads(capsys.readouterr().out) == {"contract": 1, "service": "tof", "version": "1.2.3"}

        assert cli.main(["tof", "echo", '{"a": [1, 2]}']) == 0
        assert json.loads(capsys.readouterr().out) == {"a": [1, 2]}

        assert cli.main(["tof", "nope"]) == 1  # an error reply
        out = capsys.readouterr()
        assert out.out == "" and out.err.startswith("unknown_cmd:")

        assert cli.main(["tof", "bad"]) == 1
        err = capsys.readouterr().err
        assert err.startswith("lease_held: held by other") and "held_by" in err

    assert cli.main(["nosuch", "ping", "--timeout", "0.3"]) == 2  # nobody listens: timeout
    assert capsys.readouterr().err.startswith("timeout:")


def test_bus_cmd_rejects_bad_arguments(capsys):
    cli = load_bus_cmd()
    for argv in (["tof", "ping", "{not json"], ["tof", "ping", "[1]"], ["tof"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == 2
    assert cli.main(["a/b", "ping"]) == 2  # invalid bus name
    capsys.readouterr()


def test_bus_cmd_passes_client_and_lease():
    cli = load_bus_cmd()
    seen = []
    with serving("fc", handlers={"who": lambda req: seen.append((req.client, req.lease)) or {}}):
        assert cli.main(["fc", "who", "--client", "me", "--lease", "tok"]) == 0
    assert seen == [("me", "tok")]
