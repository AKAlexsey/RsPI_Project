# Swarm bus: contract v1 (services ↔ programs on one drone)

**Status:** **approved by the user 2026-12-04** (N1). Version 1.
**Changes without a version bump (§9):** 2026-12-04, §5.1 ToF sensor pose and 3D geometry (user decision, for N4);
2026-12-05, `esp32.rx.to` (mirrors the UART v2 amendment `2c422da`, for N7); 2026-12-06, UWB: `esp32.ranges`,
`esp32.status.uwb`, `caps` `"uwb"`, `drone.esp32.ranges` (additive; normative text in [uwb_ranging.md](uwb_ranging.md) §7, user-approved).
**Binding for:**
- Track D (`swarm-fc`, programs);
- Track E (`swarm.bus`, `swarm-tof`, `swarm-comm`, the API `swarm.api`);
- anyone writing a program against `swarm.api`.

**Owner:** architect. Tracks don't edit this file. To change it, post a proposal on the board. The rules for changes
are in §9.
**Source:** [02_Iteration2_plan.md](../Development_tasks/02_Iteration2_plan.md), decisions D1, D2 and D5. The spec rules
§1.3.4 (modules talk only over the bus), §1.3.7 (one owner per device) and §1.3.9 (MAVLink identity).

---

## 1. Model

**The bus is inside one drone; the mesh is between drones.**

```
  drone 1 (one Pi)                                     drone 2 (one Pi)
  ┌──────────────────────────────────────┐             ┌──────────────────────┐
  │ programs ─┐                          │             │                      │
  │           │ bus (this contract):     │             │        same          │
  │           │ topics + commands        │             │                      │
  │  swarm-fc  swarm-tof  swarm-comm ────┼─ESP32 ~~~ ESP-NOW mesh ~~~ ESP32 ───┤
  └──────────────────────────────────────┘             └──────────────────────┘
```

- Commands on the bus (`set_velocity`, `gripper`, …) go from a program **to its own drone's** services. **No drone ever
  commands another drone.**
- Between drones there is only **data exchange** over the mesh (namespace `esp32`, §8). Every drone broadcasts its own
  state, reads the others', and decides for itself.

Inside one drone:

```
programs (velocity_demo, later swarm logic) ── import swarm.api ──┐
                                                                   │ subscribe: telemetry topics
                                                                   │ request/reply: commands
   swarm-fc  (namespace fc)   ── owns the FC link (mavlink-router 14551)
   swarm-tof (namespace tof)  ── owns /dev/i2c-1
   swarm-comm (namespace esp32) ── owns /dev/serial0
```

- **Each service owns one namespace** and binds two sockets in `/run/swarm/`:

  | Socket | Pattern | Use |
  |---|---|---|
  | `ipc:///run/swarm/<ns>.sock` | ZeroMQ **PUB** (service binds) / SUB (clients connect) | Telemetry and events |
  | `ipc:///run/swarm/<ns>.cmd.sock` | ZeroMQ **ROUTER** (service binds) / DEALER (clients connect) | Commands: request → one reply |

- The namespaces are **`fc`, `tof`, `esp32`**. Note that `swarm-comm` publishes as `esp32`, not `comm`. The stub's
  `comm.sock` goes away.
- **Programs never open the hardware.** They use only these sockets, normally through `swarm.api`.
- The bus is **local to one drone.** Data between drones goes over the mesh (namespace `esp32`).
- A **PUB message is dropped when nobody listens.** That's intended. A subscriber that connects late gets current values
  with the `snapshot` command (§4.1).

## 2. Telemetry messages (PUB/SUB)

- Two ZeroMQ frames: the topic (UTF-8, `<ns>.<name>`), then a JSON object (UTF-8, compact). This is unchanged from
  `swarm.bus` today.
- **Every payload has these fields:**

  | Field | Type | Meaning |
  |---|---|---|
  | `v` | int | Contract version, `1` |
  | `ts_ms` | int | When the service produced the message: **milliseconds of the system monotonic clock** (`time.monotonic_ns() // 1_000_000`, `CLOCK_MONOTONIC`) |

- **Why monotonic (user decision 2026-12-04):**
  - All services and programs of one drone run on the same Pi, so they share this clock. No clock synchronisation is needed.
  - The clock never jumps. The Pi has no battery-backed clock, and its wall time jumps when NTP corrects it after boot.
  - `ts_ms` is used only for ordering and staleness, never as a date. journald records the wall time of every log line.
  - Timestamps are **never compared between drones.** The mesh uses relative ages (`age_ms`).
- **Staleness:** a subscriber treats a topic as **stale** when `now_ms - ts_ms > stale_after`. By default `stale_after`
  is 3 × the topic's period, and at least 1 s. The values are in §4, §5 and §8. `swarm.api` exposes `.age_s` and
  `.stale` on every value.
- **Subscribers must ignore unknown fields.** New optional fields don't change `v` (§9).

## 3. Units and frames (all namespaces)

| Quantity | Unit | Notes |
|---|---|---|
| Distance, position, altitude | **m** (float) | Exception: raw ToF frames are in mm (`tof.frame`) |
| Speed | **m/s** | |
| Angles | **degrees** | |
| Angular rates | **deg/s** | |
| Voltage, current | V, A | |
| Time intervals | s (or `_ms` when the field name says so) | |
| Timestamps | `ts_ms`: int, ms, monotonic (§2) | |

**Frames:**

| Frame | Axes | Used for |
|---|---|---|
| **Local NED** | x = north, y = east, z = down, origin = the EKF origin (≈ the takeoff point indoors) | `fc.local_position`. `alt_m` = −z = height above the origin. **Each drone has its own origin, and indoors the position drifts slowly, so positions of two drones can't be compared.** Use it within one drone (velocity and altitude feedback, distance travelled). Relative positions between drones come later (UWB) |
| **Body** | `forward`, `right`, `up`; yaw rate positive = clockwise seen from above | All movement commands (§4.2). Indoors there's no trustworthy north, so commands are body-relative |
| **Sector yaw** | 0° = forward, positive clockwise (right), −180..180 | `tof.obstacles`, sensor mounting |

The names `forward`/`right`/`up` are used on purpose instead of signed NED values, so that nobody gets a sign wrong.

## 4. Namespace `fc` (`swarm-fc`, Track D)

### 4.1 Topics

| Topic | Rate (default) | Payload (besides `v`, `ts_ms`) |
|---|---|---|
| `fc.status` | 2 Hz + on change | `connected` (bool, FC heartbeat within 3 s), `armed` (bool), `mode` (string, ArduCopter mode name e.g. `"GUIDED"`, `"LOITER"`), `guided` (bool), `system_status` (string, e.g. `"STANDBY"`, `"ACTIVE"`), `control_mode` (`"pilot"`\|`"follower"`), `lease` (`{"client": str, "expires_in_s": float}` or `null`), `limits` (`{"max_speed_mps", "max_climb_mps", "max_alt_m", "max_yaw_rate_dps"}`) |
| `fc.attitude` | 10 Hz | `roll`, `pitch`, `yaw` (deg; yaw 0–360 from the FC heading), `roll_rate`, `pitch_rate`, `yaw_rate` (deg/s) |
| `fc.local_position` | 10 Hz | `x`, `y`, `z` (m, NED), `vx`, `vy`, `vz` (m/s, NED), `alt_m` (= −z), `valid` (bool: the EKF has a position) |
| `fc.lidar_altitude` | 10 Hz | `altitude_m`, `min_m`, `max_m`, `valid` (bool: within min..max). The raw downward lidar distance from the Matek 3901-L0X (`DISTANCE_SENSOR`). It equals the height above the floor while the drone is level |
| `fc.flow` | 5 Hz, if the FC sends it | `quality` (0–255), `valid` (bool). The optical-flow quality of the Matek camera: does the floor have enough texture and light for position hold? Low quality = indoor position hold is unreliable, so a program should hold or stop |
| `fc.battery` | 1 Hz | `voltage_v`, `current_a` (or `null`), `remaining_pct` (or `null`). For this drone's programs (don't start, or hold, on a low battery), and `battery_pct` in the drone state broadcast (§8.1) |
| `fc.gps` | 1 Hz, if present | `fix_type` (int, 0–6), `satellites`, `lat`, `lon` (deg), `alt_msl_m`, `hdop` |
| `fc.event` | on event | `severity` (`"emergency"` … `"debug"`), `text` (from `STATUSTEXT`) |
| `fc.service` | 1 Hz | the common service health (§7) |

The rates are configurable through `/etc/swarm/fc.env` (Track D). `swarm-fc` requests the FC streams with
`SET_MESSAGE_INTERVAL` at startup and again after the FC reconnects.

### 4.2 Commands

The common commands (§6) apply too. "Lease" means the request must carry `"lease": "<token>"` from `acquire`.

| `cmd` | `args` | Needs | Result / behaviour |
|---|---|---|---|
| `acquire` | `client` (str, required), `ttl_s` (0.2–2.0, default 1.0) | – | `{"lease": "<token>", "ttl_s": x}`. Error `lease_held` (with `held_by`) if another client holds it. **One controlling client at a time** |
| `renew` | – | lease | `{"expires_in_s": x}`. Every lease command also renews |
| `release` | – | lease | `{}`. The service sends **hold** if the FC is in `GUIDED` |
| `set_velocity` | `forward`, `right`, `up` (m/s), `yaw_rate` (deg/s, default 0) | lease + `GUIDED` + armed | `{"applied": {...}, "clamped": bool}`. **Must be repeated at least every `setpoint_timeout_s`** (default 0.5 s); otherwise the service sends hold. Setting `up` cancels an altitude target |
| `set_altitude` | `alt_m` (m above the EKF origin), `climb_mps` (optional, ≤ the limit) | lease + `GUIDED` + armed | `{"applied": {...}, "clamped": bool}`. The vertical axis follows the target until the next `up` or `hold`. The horizontal axis keeps the last `set_velocity` (still under the setpoint timeout) |
| `hold` | – | lease (accepted in any mode; a no-op outside `GUIDED`) | `{}`. Zero velocity, keep the current altitude |
| `gripper` | `action` (`"open"`\|`"close"`) | lease (any mode; bench tests need the propellers off) | `{"action": ...}` after `COMMAND_ACK` (≤ 2 s). `MAV_CMD_DO_GRIPPER` |

**Safety rules (inside `swarm-fc`; clients can't bypass them):**
1. **No arm or disarm command and no mode command exist** in v1. The pilot arms and switches modes on the transmitter
   (decision D1). `control_mode` (`pilot`/`follower`) is configurable and reported in `fc.status`. A mode command for
   follower drones comes with the later follower logic (a contract change).
2. **Clamps:** the horizontal speed `√(forward²+right²)` ≤ `max_speed_mps` (default 0.5); `|up|` ≤ `max_climb_mps`
   (default 0.3); `|yaw_rate|` ≤ `max_yaw_rate_dps` (default 45); `alt_m` ≤ `max_alt_m` (default 1.5). An `up` that
   would climb above `max_alt_m` is cut to 0. A clamp is **not an error**: the reply says `"clamped": true`.
3. **Leaving `GUIDED`** (the pilot flips the switch): every movement command gets `not_guided`. The lease stays, so the
   program can wait and resume.
4. **Lease expiry or release, or a setpoint timeout:** the service sends hold once (if it is in `GUIDED`), then nothing.
   ArduPilot's own guided timeout is the second line of defence.
5. **FC disconnected:** commands get `fc_unavailable`.

## 5. Namespace `tof` (`swarm-tof`, Track E)

| Topic | Rate (default) | Payload (besides `v`, `ts_ms`) |
|---|---|---|
| `tof.frame` | each sensor at its own rate (target 10–15 Hz) | `sensor` (int, index in the inventory list), `channel` (mux channel), `yaw_deg`, `res` (4 or 8), `distance_mm` (list of res×res ints, row-major as delivered by the sensor), `status` (list of res×res ints, ST status codes) |
| `tof.obstacles` | 10 Hz | `sectors`: list of `{"yaw_deg", "width_deg", "min_m", "valid"}`, one per configured sensor (center yaw, horizontal FOV, nearest valid distance); `min_range_m`, `max_range_m` (sensor limits). `valid=false` = no usable data in that sector |
| `tof.health` | 1 Hz | `sensors`: list of `{"sensor", "channel", "yaw_deg", "state": "ok"\|"missing"\|"error"\|"stale", "rate_hz"}` |
| `tof.service` | 1 Hz | the common service health (§7) |

- **What counts as a valid zone:** ST status 5 is valid; 6 and 9 are valid with lower confidence. Track E documents its
  filter in the service code.
- `stale_after` for `tof.obstacles` is 0.5 s. Track D sends "unknown" to the FC for stale or invalid sectors.

### 5.1 Sensor pose and 3D geometry (additive, 2026-12-04, user decision)
Each sensor has a configurable **pose** relative to one reference point of the drone (the same point for all sensors).
The values are runtime configuration on the Pi, never constants in code. See the N4 plan and `docs/CONFIGURATION.md`.

| Field | Meaning |
|---|---|
| `pos_m` | `[forward, right, up]` (m) of the sensor from the reference point (body frame, §3) |
| `yaw_deg` | Direction of the sensor axis: 0 = forward, positive clockwise (right), −180..180 (sector yaw, §3) |
| `pitch_deg` | Elevation of the sensor axis: positive up; +90 = pointing up, −90 = pointing down |
| `roll_deg` | Rotation of the sensor about its own axis (the orientation of its zone grid) |
| `fov_deg` | `[horizontal, vertical]` field of view of the sensor (deg) |
| `max_range_m` | The sensor's maximum range from its documentation |

**Additional fields, all optional, no version bump:**
- **`tof.frame`:** `pose` (`{"pos_m", "yaw_deg", "pitch_deg", "roll_deg"}`), `fov_deg`, `max_range_m`. The existing
  `yaw_deg` stays, equal to `pose.yaw_deg`. With these, a client turns every valid zone into a 3D point in the body
  frame without any other configuration. `swarm.api` and `swarm-tof` share one geometry module for this.
- **`tof.obstacles`:**
  - only **horizontal sensors** (`|pitch_deg|` ≤ 45) produce `sectors`;
  - `min_m` is the smallest **horizontal** distance (√(forward²+right²) from the reference point) of the sensor's valid
    zone points whose height lies within ±`band_m` of the reference point;
  - new per-sector field `max_m` (that sensor's `max_range_m`);
  - new top-level fields `band_m`, `up_min_m` and `down_min_m`. These are the nearest valid distance above or below
    from sensors with `|pitch_deg|` > 45, or `null` when no such sensor exists or none has valid data.
- **`tof.health`:** each entry also has `res` and `hz` (the configured values). Disabled sensors are not listed.
- **`sensor`** is always the index in the configured list, including disabled entries. Indices don't shift when a
  sensor is enabled.

**Commands:** only the common ones (§6).

## 6. Command channel (all namespaces)

**Transport:** a ROUTER socket on the service, a DEALER socket on the client.
- A request is **one frame**: a JSON object. The reply is **one frame**: a JSON object. ROUTER adds the identity frame;
  that's internal to `swarm.bus`.
- DEALER (rather than REQ) is used because a timed-out request doesn't lock the socket.

**Request:**
```json
{"v": 1, "id": "c7f3-17", "client": "velocity_demo", "cmd": "set_velocity", "args": {"forward": 0.3, "right": 0, "up": 0}, "lease": "4b1e…"}
```
- `id`: a string, unique per client. The reply copies it.
- `client`: a short name for logs and lease ownership.
- `lease`: only where §4.2 says so.

**Reply:**
```json
{"v": 1, "id": "c7f3-17", "ok": true, "result": {"applied": {"forward": 0.3, "right": 0.0, "up": 0.0, "yaw_rate": 0.0}, "clamped": false}}
{"v": 1, "id": "c7f3-17", "ok": false, "error": {"code": "not_guided", "msg": "FC mode is LOITER"}}
```

**Timing:**
- The service replies within **200 ms**. A command that takes longer (`gripper`) replies when it's done, ≤ 2 s.
- The client gives up after a timeout (default 1 s; `gripper` 3 s) and raises an error. A late reply is
  dropped by `id`.

**Error codes:**

| Code | Meaning |
|---|---|
| `bad_request` | Not JSON, or a missing `v`/`id`/`cmd` |
| `unknown_cmd` | No such command in this namespace |
| `bad_arg` | A missing or invalid argument (`msg` names it) |
| `lease_required` | The command needs a lease, and there's none or it expired |
| `lease_held` | Another client holds the lease (`held_by` in `error`) |
| `not_guided` | A movement command while the FC isn't in `GUIDED` |
| `not_armed` | A movement command while disarmed |
| `not_allowed` | Forbidden by policy (reserved; e.g. a future mode command in `pilot` mode) |
| `fc_unavailable` / `device_unavailable` | The device is disconnected |
| `rejected` | The device refused (e.g. a `COMMAND_ACK` failure; `msg` has the reason) |
| `internal` | A bug in the service; it's logged |

**Commands every service answers:**

| `cmd` | Result |
|---|---|
| `ping` | `{"uptime_s": x}` |
| `version` | `{"contract": 1, "service": "<name>", "version": "<app version>"}` |
| `snapshot` | `{"topics": {"<topic>": <latest payload>, ...}}`: the latest payload of every topic of this namespace (no `frame` topics). For late subscribers and the API's start-up |

## 7. Service health (`<ns>.service`, 1 Hz, every service)
`{"v":1, "ts_ms":…, "state": "starting"|"ok"|"degraded"|"error", "detail": str, "uptime_s": float, "seq": int}`.
- `degraded` = running but the device is missing or partly working (e.g. no FC heartbeat, a ToF sensor missing).
- This replaces the iteration 1 stub topic `<name>.heartbeat`.

## 8. Namespace `esp32` (`swarm-comm`, Track E)
Mesh between drones over the ESP32 (UART protocol v2, [esp32_uart_protocol.md](esp32_uart_protocol.md) §8).

| Topic | Rate (default) | Payload (besides `v`, `ts_ms`) |
|---|---|---|
| `esp32.link` | on change + every 5 s | `connected` (bool), `proto` (int), `fw`, `id`, `mac`, `caps` (list), `uptime_s` |
| `esp32.peers` | 1 Hz + on change | `peers`: list of `{"id", "mac", "rssi_dbm", "last_seen_s", "state": "active"\|"lost"}` |
| `esp32.rx` | per message | `from` (peer id), `to` (`"*"` = a broadcast, or this drone's id = sent only to it; UART v2 §8.2), `mac`, `rssi_dbm`, `seq` (int), `data` (object) |
| `esp32.peer_state` | per received state, ≤ the mesh `state_hz` per peer | `from`, `mac`, `rssi_dbm`, `age_ms`, `data` (the peer's **drone state v1**, §8.1) |
| `esp32.tx` | per `send` result | `seq`, `to`, `ok` (bool), `reason` (or `null`) |
| `esp32.status` | every 5 s | the firmware counters: `tx_ok`, `tx_fail`, `rx`, `uart_drops`, `state_stale`, `channel`, `tx_power_dbm`; `uwb` (object, [uwb_ranging.md](uwb_ranging.md) §6.3; `null` with firmware older than v2.1) |
| `esp32.ranges` | per UART `ranges` line (≤ 5 Hz) | `ranges`: list of `{"peer", "distance_m", "quality", "age_ms"}`; `stale_after_ms`. Information only ([uwb_ranging.md](uwb_ranging.md) §7) |
| `esp32.service` | 1 Hz | the common service health (§7) |

**Commands** (plus the common ones):

| `cmd` | `args` | Result |
|---|---|---|
| `send` | `to` (peer id, or `"*"` for all), `data` (object, compact JSON ≤ **180 bytes**) | `{"seq": n}` when queued. The delivery result follows as `esp32.tx`; a unicast is MAC-acknowledged, a broadcast only reports "transmitted" |
| `peers` | – | `{"peers": [...]}` (same shape as the topic) |

No lease: the mesh commands can't move the drone. Messages from other drones (`esp32.rx`) are **information**: a drone
never treats them as commands for its FC.

### 8.1 Drone state broadcast (automatic)
Every drone **announces its own state to all peers**, without any program having to do it:
- `swarm-comm` builds the state from its own drone's `fc.status`, `fc.lidar_altitude` and `fc.battery`, and sends it to
  the ESP32 (UART v2 `set_state`) every 200 ms (`state_hz` 5).
- The firmware broadcasts it. If `swarm-comm` or the Pi stops, the broadcast stops within `state_max_age_ms` (500 ms;
  UART v2 §8.1), so peers never see an old state as current.
- Other drones receive it as `esp32.peer_state`.

**Drone state v1** (compact JSON, about 100 bytes, limit 180):

| Field | Type | From |
|---|---|---|
| `sv` | int | State schema version, `1` |
| `id` | str | `drone_id` |
| `fc` | bool | `fc.status.connected` (and fresh) |
| `armed` | bool or `null` | `fc.status.armed` (`null` if the FC data is stale) |
| `mode` | str or `null` | `fc.status.mode` |
| `guided` | bool or `null` | `fc.status.guided`: "the pilot handed this drone over" |
| `alt_m` | float or `null` | `fc.lidar_altitude.altitude_m` if valid, rounded to 0.01 |
| `bat_pct` | int or `null` | `fc.battery.remaining_pct` |

- New optional fields can be added without bumping `sv`. Removing or renaming one bumps `sv`.
- A program can't change the state in v1. A later stage may add program-defined fields (a contract change).
- **Radio and power cost:** one ESP-NOW frame of about 120 bytes every 200 ms is under 0.1 % airtime. The ESP32 radio
  listens all the time anyway, so the extra energy is negligible next to the motors.

## 9. Versioning and changes
- `v` in every payload and request is the contract version, `1`.
- **No version bump** for: adding an optional field, a topic or a command; or a lower default rate. Clients ignore
  unknown fields and topics.
- **Version bump (`v: 2`)** for: removing or renaming a field, topic or command; changing a unit, frame or meaning.
  During a bump, the service answers both versions until the API is migrated.
- **Process:**
  1. A track posts `Q: bus contract change …` on the board.
  2. The architect updates this file and the registry.
  3. The producing track implements it first, then the consumers.

## 10. Mapping to `swarm.api` (Track E, N8)

| API | Bus |
|---|---|
| `drone.fc.status`, `.attitude`, `.position`, `.lidar_altitude`, `.flow`, `.battery`, `.gps`, `.events` | `fc.*` topics (latest value, `.age_s`, `.stale`) |
| `drone.fc.control()` (a context manager: `acquire` … `release`, auto-renew) | `acquire`/`renew`/`release` |
| `ctl.set_velocity(forward, right, up, yaw_rate)`, `ctl.set_altitude(alt_m)`, `ctl.hold()`, `ctl.gripper("open")` | the `fc` commands |
| `drone.tof.obstacles`, `.health`, `.on_frame(cb)`, `.points` (the latest valid zone points of every sensor in the body frame, §5.1) | `tof.*` |
| `drone.esp32.peers` (with each peer's latest state v1: `guided`, `alt_m`, …), `.link`, `.on_message(cb)`, `.on_peer_state(cb)`, `.send(to, data)`; `.ranges` (peer id → `Range(distance_m, quality, age_ms, stale)`), `.on_range(cb)`, `.uwb` | `esp32.*` |

Errors raise typed exceptions named after the error codes (e.g. `NotGuided`, `LeaseHeld`).
