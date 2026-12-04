# E0: bus command channel (Track E, first task)

Architect task plan, 2026-12-04. Binding: [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 (E0),
[swarm_bus.md](../../contracts/swarm_bus.md) §1, §2, §6, §7. Track context: [Track_E_ToF_Comm_API.md](Track_E_ToF_Comm_API.md).
**Track D's N3 waits for this.** Post `READY` as soon as acceptance is met.

Worktree `swarm-wt-E`, branch `track/E` (create it, see the track file §1). Most of the work is laptop-only. drone1 is
used only for the acceptance in §5, under the lock.

## 1. Scope

| File | Change |
|---|---|
| `app/swarm/bus.py` | Command channel (server + client), typed errors, `now_ms()`, `cmd_endpoint()`, `Publisher.snapshot()` |
| `app/swarm/runtime.py` | The stubs serve the common commands and publish `<ns>.service` (contract §7) instead of `<ns>.heartbeat` |
| `app/scripts/bus_cmd.py` (new) | A debug CLI: `swarm-run bus_cmd.py <ns> <cmd> ['<json args>']`. **`app/scripts/bus_*.py` is granted to Track E** |
| `tests/test_bus.py`, `tests/test_bus_cmd.py` | Unit tests (§4) |

Out of scope: the `comm`→`esp32` rename (N7), `tof` real service (N4), the API (N8), any role or `verify` change, and
`fc.py` (Track D). Don't touch `mavlink_link.py`.

## 2. Interface (in `swarm.bus`)

Keep the existing `Publisher`/`Subscriber`/`encode`/`decode`/`endpoint` behaviour unchanged.

```python
CONTRACT_VERSION = 1
def now_ms() -> int                         # time.monotonic_ns() // 1_000_000 (contract §2)
def cmd_endpoint(name: str) -> str          # ipc://<run_dir>/<name>.cmd.sock, same name validation as endpoint()

class Publisher:                            # existing, plus:
    def snapshot(self) -> dict[str, Any]    # latest payload per topic; topics ending in ".frame" are NOT kept

class CommandError(Exception):              # .code, .msg, .details (extra error fields, e.g. {"held_by": ...})
# one subclass per contract §6 code: BadRequest, UnknownCmd, BadArg, LeaseRequired, LeaseHeld, NotGuided, NotArmed,
# NotAllowed, FcUnavailable, DeviceUnavailable, Rejected, Internal.  ERRORS: dict[str, type[CommandError]].
# An unknown wire code raises the base CommandError with that code.
class CommandTimeout(CommandError):         # client side only, code "timeout"; never sent on the wire

@dataclass
class Request:                              # id, client, cmd, args (dict, default {}), lease (str | None)

DEFERRED: object                            # sentinel a handler returns to reply later

class CommandServer:
    def __init__(self, name, handlers: dict[str, Callable[[Request], dict | object]], *, service: str,
                 version: str, snapshot: Callable[[], dict] | None = None, context=None, log=None)
    def poll(self, timeout_ms: int = 0) -> int          # handle all pending requests + flush deferred replies
    def serve_forever(self, stop: threading.Event, poll_ms: int = 50) -> None
    def reply(self, req: Request, result: dict) -> None              # deferred ok reply; thread-safe
    def reply_error(self, req: Request, code: str, msg: str, **details) -> None   # deferred error; thread-safe
    def close(self); __enter__/__exit__

class CommandClient:
    def __init__(self, name, client: str, *, timeout_s: float = 1.0, context=None)
    def call(self, cmd: str, args: dict | None = None, *, lease: str | None = None,
             timeout_s: float | None = None) -> dict             # returns `result`; raises CommandError subclasses
    def close(self); __enter__/__exit__
```

## 3. Required behaviour

**Server**
1. A ROUTER socket binds `cmd_endpoint(name)` with `LINGER 0`. A failed bind closes the socket and raises, the same as
   `Publisher`.
2. Built-in commands: `ping` → `{"uptime_s"}`, `version` → `{"contract": 1, "service", "version"}`, `snapshot` →
   `{"topics": snapshot()}` (`{}` when no callable is given). Handlers can't override them.
3. Validation, in this order:
   - not JSON or not an object, a missing or non-string `id` or `cmd`, or `v != 1` → `bad_request` (echo the `id` if
     it is readable, else `null`);
   - `args` present and not an object → `bad_request`;
   - no such command → `unknown_cmd`.
   A multipart message that isn't `[identity, payload]` is dropped and logged.
4. Handler result:
   - a dict → `ok: true`;
   - `DEFERRED` → nothing now. The service calls `reply`/`reply_error` later, from any thread. Those are queued and
     sent by the thread that owns the socket at its next `poll` (≤ `poll_ms` latency);
   - raises `CommandError` → its code, msg and details;
   - raises anything else → `internal`, logged with the traceback, and the server keeps running.
5. A synchronous handler that takes over 200 ms logs one WARNING (contract §6 timing). Successful commands are **not**
   logged (`set_velocity` runs at 10 Hz; journald volume matters on the Zero 2W). Errors log one line.
6. The ZeroMQ socket is used only by the thread that called `poll`/`serve_forever`. Document this.

**Client**
1. DEALER with `LINGER 0` and **`IMMEDIATE 1`**: a request is never queued for a server that isn't connected.
2. The send waits for a connection and the reply wait shares the same deadline, so the total is ≤ `timeout_s`. On
   expiry, raise `CommandTimeout`, then **close and recreate the socket**. A timed-out request must never reach a server
   that starts later (safety: an old `set_velocity` must not run after a restart).
3. Ids are unique per client and across restarts of the client process, e.g. `<client>-<4 random hex>-<counter>`. A
   reply whose `id` doesn't match is dropped (a late reply), and the wait goes on.
4. `call` is thread-safe: one internal lock. N8 renews the lease from a background thread while the program sends
   setpoints.
5. `ok: false` → raise `ERRORS[code](code, msg, details)`. A malformed reply is dropped and the wait goes on.

**Stubs (`runtime.run_stub`)**
- Publish `<ns>.service` at 1 Hz, per contract §7: `{"v":1, "ts_ms", "state": "ok", "detail": "stub", "uptime_s",
  "seq"}`. Keep the log heartbeat every 10 s.
- Serve the common commands on `<ns>.cmd.sock`, in the same loop with no extra thread. If `/run/swarm` isn't writable,
  log once and continue without the bus, as today.
- This applies to every stub (`fc`, `tof`, `comm`, `logic`). `fc.py` itself isn't edited.

**`bus_cmd.py`**
- Print the reply JSON.
- Exit 0 on `ok`, 1 on an error reply (print `code: msg`), 2 on timeout. Support `--timeout`.

## 4. Unit tests (laptop, `make test`)
At least these cases. Use `SWARM_RUN_DIR=tmp_path`, as `test_bus.py` does.
1. A round trip with a handler, plus `ping`, `version` and `snapshot` (including `Publisher.snapshot()` skipping
   `*.frame`).
2. `bad_request`: not JSON, a JSON array, a missing `id`, a missing `cmd`, and `v: 2`. Also `unknown_cmd`, and a
   `CommandError` with details (`LeaseHeld`, `held_by`) mapped to the typed exception. An unknown wire code gives the
   base `CommandError`.
3. A handler raising `ValueError` → `Internal`, and the next call still succeeds.
4. **Timeout:** the handler sleeps longer than the client timeout → `CommandTimeout` within timeout + 0.2 s. The next
   call gets its own reply, not the late one.
5. **Server restart (in-process):** call OK → close the server → call → `CommandTimeout` → bind a new server on the same
   endpoint → call OK. **Assert the new server never received the timed-out request.**
6. **Server restart (subprocess):** a server in a child process, `kill -9`, start it again, and the client recovers
   without being recreated.
7. A deferred reply from a worker thread arrives (`reply` and `reply_error`).
8. Concurrency: 2 threads × 50 calls on one client, plus a second client. Every reply matches its request.
9. `run_stub`: publishes `<ns>.service` and answers `ping` (run it in a thread with a short interval and stop it).
10. `bus_cmd.py`: exit codes 0, 1 and 2.

Keep the suite fast (the whole new set under ~10 s). No real sleeps longer than needed.

## 5. Acceptance
1. Laptop: `make lint` 0 findings; `make test` all pass (report the count; it was 547 passed / 1 skipped on track/B).
2. drone1, all in **one** lock call (`flock -w 3600 …/drone1.lock`, own `ANSIBLE_SSH_CONTROL_PATH_DIR=~/.ansible/cp-E`):
   - `make deploy HOST=drone1` twice. The second run shows `changed=0`;
   - `ssh drone1.local 'swarm-run bus_cmd.py tof ping; swarm-run bus_cmd.py tof version; swarm-run bus_cmd.py fc ping; swarm-run bus_cmd.py comm snapshot'`.
     All exit 0. Note that the stub namespace is still `comm` until N7;
   - `swarm-run bus_cmd.py tof nope` → exit 1, `unknown_cmd`;
   - `swarm-run bus_cmd.py nosuch ping --timeout 0.5` → exit 2;
   - a subscriber sees `tof.service` at about 1 Hz (a one-liner or `bus_cmd.py`; 5 messages are enough);
   - real restart: sudo on drone1 needs the vault password, so kill it through Ansible ad hoc. Use `-b` and the vault
     password file from the Makefile, e.g. `ansible drone1 -b --vault-password-file ~/.config/swarm-pi/vault-pass -m
     ansible.builtin.command -a "systemctl kill -s KILL swarm-tof"`. Wait for the restart, then run
     `bus_cmd.py tof ping`: exit 0, with a small `uptime_s`;
   - `make verify HOST=drone1` → 0 FAIL.
3. Commit (conventional, the trailer from the track file), rebase onto `automate-setup`, run lint and test again, post
   `READY: track/E <sha> (E0)` on the board, and report as the track file §7 asks.

**Lock note (2026-12-04 20:45):** Track D is running D2 on drone1 under the lock. Wait in `flock -w 3600`. Don't
break the lock, and don't touch `swarm-fc` beyond the deploy (`make deploy` restarts the swarm target, and that's
expected).

## 6. Review checklist (architect)
- The contract §6 framing and error codes match exactly. No new wire codes.
- `IMMEDIATE` and the socket reset on timeout are present, and the restart tests prove no stale delivery.
- The socket is used only from its owning thread; `reply` from another thread is queued.
- No per-command logging on success.
- The stubs publish §7 health; the `heartbeat` topic is gone; no consumer breaks.
- Deploy pair `changed=0`; verify 0 FAIL; evidence attached.
