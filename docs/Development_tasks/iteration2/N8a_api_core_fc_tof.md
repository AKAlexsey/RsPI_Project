# N8a: API library `swarm.api`, core + `fc` + `tof` (Track E)

Architect task plan, 2026-12-05 (user go-ahead). Binding: [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N8,
[swarm_bus.md](../../contracts/swarm_bus.md) §2, §3, §4, §5, §5.1, §6, §7, **§10**. Track context:
[Track_E_ToF_Comm_API.md](Track_E_ToF_Comm_API.md), [HANDOVER_Track_E.md](HANDOVER_Track_E.md).

## 0. Split of N8
- **N8a (this task):** the core, `drone.fc` (reads and the control lease) and `drone.tof`. Track D's N9/N10 need these.
- **N8b (later, with N7):** `drone.esp32`.
- **The `fc` write acceptance on drone1** (FC disarmed, refused outside `GUIDED`) runs when Track D's D4 (commands
  and the safety layer) is on drone1. Until then the writes are proven against a fake `fc` service that implements
  the contract rules.

**Laptop first. drone1 is needed only for §5.2, about 15 minutes, under the lock.**

## 1. Scope and ownership

| File | Content |
|---|---|
| `app/swarm/api/__init__.py` | `Drone`, the exceptions (re-exported from `swarm.bus`), `Value` |
| `app/swarm/api/core.py` | The subscriber thread, latest-value cache, staleness, snapshot at start, callbacks |
| `app/swarm/api/types.py` | Typed values per topic (frozen dataclasses), parsing that ignores unknown fields |
| `app/swarm/api/fc.py` | `FcNamespace`, `Control` (lease context manager) |
| `app/swarm/api/tof.py` | `TofNamespace` (`obstacles`, `health`, `on_frame`, `points`, built on `swarm.tof.geometry`) |
| `app/scripts/api_read.py` (new; **`app/scripts/api_*.py` granted to Track E**) | The read example: prints every value of `fc` and `tof` with `age_s`/`stale`, once or `--watch` |
| `tests/fake_services.py` | Fake services: a `Publisher` + `CommandServer` per namespace; a fake `fc` with the contract §4.2 rules (lease, `GUIDED`/armed gates, clamps, `not_guided`) |
| `tests/test_api_*.py` | Unit tests |

Don't touch `app/swarm/fc*` or `app/programs/` (Track D).

## 2. Interface (contract §10)

```python
from swarm.api import Drone, NotGuided, LeaseHeld, CommandTimeout

with Drone(client="velocity_demo") as drone:         # connects, snapshot per namespace, starts the subscriber thread
    drone.wait_ready(["fc.status", "tof.obstacles"], timeout_s=5)   # optional; raises CommandTimeout if a topic never arrives
    st = drone.fc.status                              # FcStatus | None (None = never received)
    st.mode, st.armed, st.guided, st.age_s, st.stale
    drone.fc.attitude, .position, .lidar_altitude, .flow, .battery, .gps   # typed, or None
    drone.fc.events                                    # the recent fc.event messages (bounded deque, newest last)
    drone.tof.obstacles.sectors[0].min_m, drone.tof.obstacles.up_min_m
    drone.tof.health.sensors
    drone.tof.on_frame(cb)                             # cb(TofFrame), called on the subscriber thread
    drone.tof.points                                   # {sensor_index: [(x, y, z), ...]} from the latest frames (body frame)
    drone.service("tof")                               # the <ns>.service health
    with drone.fc.control(ttl_s=1.0) as ctl:          # acquire; renew in the background; release on exit, always
        ctl.set_velocity(forward=0.3, right=0, up=0, yaw_rate=0)   # -> Applied(applied=..., clamped=bool)
        ctl.set_altitude(1.0); ctl.hold(); ctl.gripper("open")
```

**Rules:**
1. **No hardware access.** `swarm.api` uses only `swarm.bus` and `swarm.tof.geometry`. A test proves that importing
   `swarm.api` loads none of `serial`, `smbus2`, `pymavlink`, `vl53l5cx_ctypes` or `gpiod`.
2. **Typed values:**
   - every value has `ts_ms`, `age_s` and `stale` (properties against `bus.now_ms()`) and `raw` (the payload dict);
   - `stale_after` follows contract §2/§5: 3 × the topic period, at least 1 s; `tof.obstacles` is 0.5 s. One table in
     `types.py`;
   - unknown fields are ignored; a missing required field means the message is dropped and the drop is logged once
     per topic.
3. **One subscriber thread per `Drone`.** It polls the SUB sockets of `fc` and `tof` together.
   - At start, call `snapshot` per namespace with a short timeout. A namespace whose service isn't running gives
     `None` values and a single log line, not an error.
   - Callback exceptions are logged once per callback with a rate limit, and never stop the thread.
   - `close()` stops the thread and closes every socket. `Drone` is a context manager.
4. **Commands:** one `CommandClient` per namespace, with the contract timeouts (1 s; `gripper` 3 s). Error replies
   raise the typed `swarm.bus` exceptions, re-exported by name.
5. **`control()`, the safety rules:**
   - `acquire` on enter; `LeaseHeld` propagates;
   - a background thread `renew`s every `ttl_s/3`;
   - **setpoints are never repeated by the API.** If the program stops sending, `swarm-fc`'s setpoint timeout makes
     the drone hold. That's intended, so document it;
   - when a renew fails (`lease_required`, a timeout), the `Control` is marked lost. Every later call raises
     `LeaseRequired` without sending, and `ctl.lost` is `True`;
   - `release` on exit, including on an exception or Ctrl-C, best effort with a short timeout;
   - there is no arm, disarm or mode call (contract §4.2 rule 1).
6. `drone.tof.points` uses `swarm.tof.geometry` with the pose in each frame (contract §5.1). It must not read
   `tof.yaml`.

## 3. Unit tests (laptop, against `tests/fake_services.py`)
1. **Reads:**
   - every `fc` and `tof` topic parses into its type;
   - unknown fields are ignored;
   - a bad payload is dropped;
   - `age_s` and `stale` change over time (use a fake clock or a short `stale_after`).
2. **Start-up:**
   - the snapshot fills values before the first PUB;
   - a namespace whose service is down gives `None`, no exception, and `wait_ready` times out with `CommandTimeout`;
   - a service started later is picked up.
3. **Restart:** the fake `tof` service stops and starts again; values go stale and then recover; the subscriber
   thread lives on.
4. **`control()` against the fake `fc`:**
   - `acquire`, `renew` and `release` happen on a normal exit and on an exception;
   - `LeaseHeld` when another client holds the lease;
   - `set_velocity` outside `GUIDED` → `NotGuided`; disarmed → `NotArmed`;
   - in `GUIDED`, armed, a speed above the limit gives `clamped=True`;
   - the lease expires on the fake (renew blocked) → `ctl.lost` and `LeaseRequired` without sending;
   - the gripper uses its 3 s timeout.
5. **`tof.points`:** a front sensor at 1 m gives points with x ≈ 1, using the same geometry as the service; a top
   sensor gives z > 0.
6. **Callbacks:** `on_frame` is called; a raising callback is logged and the others keep running.
7. The no-hardware import test, and `close()` leaves no threads behind.
8. `api_read.py`: the output with the fakes, and the exit code when no service is running.

## 4. Docs
In the module docstrings: the thread model, the setpoint rule and the staleness table. Put doc suggestions for
`docs/` in the report; the architect edits the docs.

## 5. Acceptance
1. `make lint` 0 findings and `make test` green, with the new test count.
2. **drone1, one lock call, about 15 minutes, after the laptop part:**
   - `make deploy` twice, with `changed=0` on the second run;
   - `swarm-run api_read.py`: `tof` values live (obstacles and health, 5 sensors `ok`, `age_s` < 0.5); `fc` shows
     what the deployed `swarm-fc` publishes (the stub's `fc.service`; `None` for telemetry until Track D's D3 is
     merged);
   - `systemctl kill -s KILL swarm-tof` (Ansible ad hoc `-b`) while `api_read.py --watch` runs: `tof` values go
     `stale` and then recover, and the API process doesn't crash.
3. Commit (conventional commits, the Sonnet trailer), rebase, then lint and test again, then `READY: track/E <sha>
   (N8a)` on the board.
4. **Later, not in this task:**
   - the `fc` read example against the real D3 `swarm-fc`, after D3 merges;
   - the `fc` writes on drone1 (disarmed, `not_guided`) after D4;
   - `drone.esp32` in N8b, with N7.

## 6. Review checklist (architect)
- No hardware imports. Only `swarm.bus` and `swarm.tof.geometry`.
- The setpoints are never repeated by the API. The lease is always released. A lost lease is never silently renewed.
- The staleness values match the contract. Unknown fields are ignored.
- One thread per `Drone`. Callback failures are contained. `close()` is clean.
- The fake `fc` follows contract §4.2, so Track D can reuse it.
