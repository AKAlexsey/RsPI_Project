# `swarm.api`: programming your drone

How a Python program on the Pi reads its own drone and, later, moves it. The contract behind this page is
[swarm_bus.md](../contracts/swarm_bus.md) §10, with UWB in [uwb_ranging.md](../contracts/uwb_ranging.md) §7.
The code is in `app/swarm/api/`; every module docstring there has the full reference.

**Status (2026-12-09):**
- The reads (`fc`, `tof`, `esp32`, UWB) are verified on drone1.
- The `fc` writes (`control()`) run against the real `swarm-fc` since D4 (2026-12-08). On drone1 only the refusals
  are proven (lease rules, `not_guided`, bad arguments): drone1 has no position estimate yet, so GUIDED can't be used.
  The GUIDED path itself (setpoints reaching the FC, altitude control, gripper) is proven with the fake FC only, until
  N10. **Remove the propellers before any test that can arm.**

## 1. Run a program

```bash
ssh akalexsey@drone1.local
swarm-run api_read.py            # the read example: every value with its age and staleness
swarm-run my_program.py          # swarm-run = the app venv + /opt/swarm/app on PYTHONPATH
```
The services (`swarm-fc`, `swarm-tof`, `swarm-comm`) must be running (`swarm-status`). The API never opens a serial
port, an I2C bus or MAVLink. It only talks to the services over the local bus (`/run/swarm/*.sock`), so any number
of programs can read at the same time.

## 2. The smallest program

```python
from swarm.api import Drone, CommandTimeout

with Drone(client="hello") as drone:                       # one subscriber thread, a snapshot of every topic at start
    try:
        drone.wait_ready(["fc.status", "tof.obstacles"], timeout_s=5)
    except CommandTimeout as e:
        print("not ready:", e)                              # names the topics that are missing or stale
    st = drone.fc.status
    print(st.mode, st.armed, f"{st.age_s:.2f}s old", "STALE" if st.stale else "")
```

**The rules every value follows:**
- A value is `None` until its first message arrives, or while its service is down.
- Every value has `.age_s` (seconds since the service published it) and `.stale`.
  - Stale means older than 3 × its period, and at least 1 s; `tof.obstacles` is stale after 0.5 s.
  - The per-topic table is `swarm.api.types.TYPES`.
- **Check `.stale` before you act on a value.** A dead service leaves its last value behind, marked stale.
- A service's health is `drone.service("fc" | "tof" | "esp32")` → `state` (`ok`/`degraded`/`error`/`starting`) and
  `detail`.

## 3. `drone.fc`: the flight controller

| Read | Type | Notes |
|---|---|---|
| `status` | `FcStatus` | `connected`, `mode`, `armed`, `guided`, `lease`, `control_mode` (`pilot`/`follower`), limits. When `connected` is False, `armed`/`mode` may be `None` |
| `attitude` | `Attitude` | `roll`, `pitch`, `yaw` in degrees |
| `position` | `Position` | Local NED position and velocity, `alt_m`, `valid`. **Not valid indoors without the flow sensor** |
| `lidar_altitude`, `flow` | | `None` until the Matek 3901-L0X is installed |
| `battery` | `Battery` | |
| `gps` | `Gps` | |
| `events` | tuple of `FcEvent` | Up to 50, newest last. The first may have `from_snapshot=True` (seeded at start-up, no callback) |

**Control** is the only way to move the drone. It needs GUIDED, set by the pilot on the transmitter; the API has no
arm, disarm or mode call.
```python
from swarm.api import NotGuided, NotArmed, LeaseHeld

with drone.fc.control(ttl_s=1.0) as ctl:          # takes the lease; a background thread renews it
    while running:
        ctl.set_velocity(forward=0.3, right=0, up=0, yaw_rate=0)   # -> Applied(applied=..., clamped=bool)
        time.sleep(0.1)                           # each setpoint lasts 0.5 s inside swarm-fc: keep sending
# leaving the block (also on an exception or Ctrl-C) releases the lease; swarm-fc then holds
```
The commands inside the block:

| Call | What it does |
|---|---|
| `ctl.set_velocity(forward, right, up, yaw_rate=0)` | Body-frame velocity in m/s (`up` positive = climb) and yaw rate in deg/s (positive = clockwise). Lasts 0.5 s: repeat it |
| `ctl.set_altitude(alt_m, climb_mps=None)` | Climb or descend to `alt_m` above the EKF origin. A controller in `swarm-fc` drives the vertical speed until the next `up` value or `hold`. Lasts 0.5 s like `set_velocity`: repeat it |
| `ctl.hold()` | Zero velocity, keep the altitude. Accepted in any mode (a no-op outside GUIDED) |
| `ctl.gripper("open" \| "close")` | The gripper on the FC. Any mode, waits up to 3 s for the FC's answer. Bench tests need the propellers off |

- **The API never repeats a setpoint.** If your loop stops or crashes, the drone holds after 0.5 s. That is intended.
- `LeaseHeld`: another program has control. `NotGuided` / `NotArmed`: the pilot hasn't handed over.
- A speed above the limits, or an altitude above `max_alt_m`, is clamped (`Applied.clamped`), not refused. The
  limits are in `drone.fc.status` and in the inventory ([CONFIGURATION.md](../CONFIGURATION.md) §6.9).
- Refusals raise typed errors: `BadArg` first, then `LeaseRequired`/`LeaseHeld`, then `FcUnavailable`, then
  `NotGuided`, then `NotArmed`.
- If a renew fails, `ctl.lost` becomes True and every later call raises `LeaseRequired`. Leave the block and enter a
  new one on purpose.

Example: `swarm-run api_fc_check.py` prints mode, armed, guided and yaw with their ages.

## 4. `drone.tof`: obstacles

| Read | Type | Notes |
|---|---|---|
| `obstacles` | `Obstacles` | `sectors`: one `Sector` per **horizontal** sensor (`yaw_deg`, `width_deg`, `min_m`, `valid`). Also `up_min_m`, `down_min_m` and `band_m`. Stale after 0.5 s |
| `health` | `TofHealth` | State and rate of every enabled sensor |
| `frames` | `{index: TofFrame}` | The latest raw zone grid per sensor (check `.stale`) |
| `points` | `{index: [(x, y, z)]}` | Valid zones as body-frame points (forward, right, up; metres). Stale sensors are left out |
| `on_frame(cb)` | | `cb(TofFrame)` for every frame |

```python
obs = drone.tof.obstacles
if obs and not obs.stale:
    front = [s for s in obs.sectors if abs(s.yaw_deg) < 30 and s.valid]
    if front and min(s.min_m for s in front) < 0.8:
        print("obstacle ahead")
```
The sensor poses come from `/etc/swarm/tof.yaml` (see [CONFIGURATION.md](../CONFIGURATION.md) §6.4). Each frame carries its
pose, so the API never reads the file. **Until the sensors are mounted and calibrated, the poses are placeholders.**

Example: `swarm-run tof_watch.py`.

## 5. `drone.esp32`: the mesh to other drones

| Read | Type | Notes |
|---|---|---|
| `link` | `Link` | `connected`, `proto`, `fw`, `id`, `mac`, `caps`. Stale after 15 s |
| `peers` | `list[Peer]` | `id`, `mac`, `rssi_dbm`, `last_seen_s`, `state` (`active`/`lost`), `state_v1` (that drone's latest state). Stale after 3 s |
| `peer("DRONE_2")` | `Peer \| None` | |
| `status` | `Esp32Status` | Firmware counters (`tx_ok`, `tx_fail`, `rx`, `uart_drops`, ...). Stale after 15 s |
| `on_message(cb)` | | `cb(Message)`: `from_id` (`from` on the wire), `mac`, `rssi_dbm`, `seq`, `data`, `to` (`*` for a broadcast) |
| `on_peer_state(cb)` | | `cb(PeerState)`: another drone's state v1, about 5 Hz. Stale after 1 s |

```python
seq = drone.esp32.send("DRONE_2", {"hello": 1})     # "*" or drone.esp32.broadcast({...}) for everybody
res = drone.esp32.wait_tx(seq, timeout_s=1.0)      # TxResult(ok, reason); a unicast ok = MAC-level ACK
```
- `data` must be a JSON object of at most **180 bytes** (compact UTF-8). A bigger one raises `BadArg`, and nothing is
  sent.
- No retries: a failed send (`reason` `queue_full`, ...) is reported, and your program decides.
- **Messages and states from other drones are information only.** Never turn them into flight commands for this
  drone. Movement comes from the pilot and the control lease.

Your own drone's state (armed, mode, altitude, battery) is broadcast by `swarm-comm` at 5 Hz; you don't send it.

## 6. UWB distances (`drone.esp32.ranges`, `drone.esp32.uwb`)

```python
for peer, r in drone.esp32.ranges.items():         # {} without a UWB module
    if not r.stale:
        print(peer, f"{r.distance_m:.2f} m", "q", r.quality, f"{r.age_ms:.0f} ms")
drone.esp32.on_range(lambda r: ...)                # once per entry of every esp32.ranges message
print(drone.esp32.uwb)                             # UwbStatus(state, dev_id, participants, ok, fail, outlier, ...) or None
```
- `ranges` holds only the newest message, so a peer missing from it disappears from the dict.
- `Range.age_ms` = the firmware's age of the measurement + the local age of the message.
- `stale` = that total is over 1000 ms, or the message is older than its `stale_after_ms` (600 ms at 5 Hz).
- `uwb` is `None` on firmware without UWB.
- **Information only:** ranges never move the drone in iteration 2.

Example: `swarm-run uwb_ranges.py` (prints "UWB: not available" without a module).

## 7. Threads, callbacks, errors

- **One subscriber thread per `Drone`.** Callbacks (`on_*`, `drone.on(topic, cb)`) run on it:
  - keep them short;
  - never call `drone.close()` from one;
  - an exception in a callback is logged and contained.
- Reads are thread-safe and never block.
- `drone.command(ns, cmd, args)` sends a raw command (contract §6). The common ones for every service are `ping`,
  `version` and `snapshot`.
- **Errors** are the typed classes exported by `swarm.api`:
  - `BadArg`, `BadRequest`, `UnknownCmd`;
  - `LeaseHeld`, `LeaseRequired`, `NotGuided`, `NotArmed`, `NotAllowed`, `Rejected`;
  - `FcUnavailable`, `DeviceUnavailable`, `Internal`;
  - `CommandTimeout` when a service doesn't answer.

  All of them, `CommandTimeout` included, are subclasses of `CommandError`.
- Always use `with Drone(...)`, or call `drone.close()`. Closing releases any lease.

## 8. Testing a program without a drone

`tests/fake_services.py` runs fake `fc`, `tof` and `esp32` services on temporary sockets on the laptop. The
`tests/test_api_*.py` files show how to use them. `make test` runs them all.
