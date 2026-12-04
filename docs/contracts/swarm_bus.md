# Swarm bus: contract v1 (services ↔ programs on one drone)

**Status:** draft for the user's approval (N1, 2026-12-04).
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
  | `ts` | float | Unix time in seconds (`time.time()`) when the service produced the message |

- **Staleness:** a subscriber treats a topic as **stale** when `now - ts > stale_after`. By default `stale_after` is 3 ×
  the topic's period, and at least 1 s. The values are in §3–§5. `swarm.api` exposes `.age_s` and `.stale` on every value.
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

**Frames:**

| Frame | Axes | Used for |
|---|---|---|
| **Local NED** | x = north, y = east, z = down, origin = the EKF origin (≈ the takeoff point indoors) | `fc.local_position`. `alt_m` = −z = height above the origin |
| **Body** | `forward`, `right`, `up`; yaw rate positive = clockwise seen from above | All movement commands (§4.2). Indoors there's no trustworthy north, so commands are body-relative |
| **Sector yaw** | 0° = forward, positive clockwise (right), −180..180 | `tof.obstacles`, sensor mounting |

The names `forward`/`right`/`up` are used on purpose instead of signed NED values, so that nobody gets a sign wrong.

## 4. Namespace `fc` (`swarm-fc`, Track D)

### 4.1 Topics

| Topic | Rate (default) | Payload (besides `v`, `ts`) |
|---|---|---|
| `fc.status` | 2 Hz + on change | `connected` (bool, FC heartbeat within 3 s), `armed` (bool), `mode` (string, ArduCopter mode name e.g. `"GUIDED"`, `"LOITER"`), `guided` (bool), `system_status` (string, e.g. `"STANDBY"`, `"ACTIVE"`), `control_mode` (`"pilot"`\|`"follower"`), `lease` (`{"client": str, "expires_in_s": float}` or `null`), `limits` (`{"max_speed_mps", "max_climb_mps", "max_alt_m", "max_yaw_rate_dps"}`) |
| `fc.attitude` | 10 Hz | `roll`, `pitch`, `yaw` (deg; yaw 0–360 from the FC heading), `roll_rate`, `pitch_rate`, `yaw_rate` (deg/s) |
| `fc.local_position` | 10 Hz | `x`, `y`, `z` (m, NED), `vx`, `vy`, `vz` (m/s, NED), `alt_m` (= −z), `valid` (bool: the EKF has a position) |
| `fc.rangefinder` | 10 Hz | `distance_m`, `min_m`, `max_m`, `valid` (bool: within min..max). From the downward `DISTANCE_SENSOR` (Matek 3901-L0X) |
| `fc.flow` | 5 Hz, if the FC sends it | `quality` (0–255), `valid` (bool) |
| `fc.battery` | 1 Hz | `voltage_v`, `current_a` (or `null`), `remaining_pct` (or `null`) |
| `fc.gps` | 1 Hz, if present | `fix_type` (int, 0–6), `satellites`, `lat`, `lon` (deg), `alt_msl_m`, `hdop` |
| `fc.esc` | 2 Hz, if the ESCs report telemetry | `rpm` (list per motor), `temp_c` (list or `null`) |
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
| `set_mode` | `mode` (`"GUIDED"`, `"LOITER"`, `"BRAKE"`, `"LAND"`) | lease + **`control_mode = follower`** | `{"mode": ...}` after the FC confirms (≤ 2 s). Error `not_allowed` in `pilot` mode |
| `gripper` | `action` (`"open"`\|`"close"`) | lease (any mode; bench tests need the propellers off) | `{"action": ...}` after `COMMAND_ACK` (≤ 2 s). `MAV_CMD_DO_GRIPPER` |

**Safety rules (inside `swarm-fc`; clients can't bypass them):**
1. **No arm or disarm command exists** in v1 (decision D1).
2. **Clamps:** the horizontal speed `√(forward²+right²)` ≤ `max_speed_mps` (default 0.5); `|up|` ≤ `max_climb_mps`
   (default 0.3); `|yaw_rate|` ≤ `max_yaw_rate_dps` (default 45); `alt_m` ≤ `max_alt_m` (default 1.5). An `up` that
   would climb above `max_alt_m` is cut to 0. A clamp is **not an error**: the reply says `"clamped": true`.
3. **Leaving `GUIDED`** (the pilot flips the switch): every movement command gets `not_guided`. The lease stays, so the
   program can wait and resume.
4. **Lease expiry or release, or a setpoint timeout:** the service sends hold once (if it is in `GUIDED`), then nothing.
   ArduPilot's own guided timeout is the second line of defence.
5. **FC disconnected:** commands get `fc_unavailable`.

## 5. Namespace `tof` (`swarm-tof`, Track E)

| Topic | Rate (default) | Payload (besides `v`, `ts`) |
|---|---|---|
| `tof.frame` | each sensor at its own rate (target 10–15 Hz) | `sensor` (int, index in the inventory list), `channel` (mux channel), `yaw_deg`, `res` (4 or 8), `distance_mm` (list of res×res ints, row-major as delivered by the sensor), `status` (list of res×res ints, ST status codes) |
| `tof.obstacles` | 10 Hz | `sectors`: list of `{"yaw_deg", "width_deg", "min_m", "valid"}`, one per configured sensor (center yaw, horizontal FOV, nearest valid distance); `min_range_m`, `max_range_m` (sensor limits). `valid=false` = no usable data in that sector |
| `tof.health` | 1 Hz | `sensors`: list of `{"sensor", "channel", "yaw_deg", "state": "ok"\|"missing"\|"error"\|"stale", "rate_hz"}` |
| `tof.service` | 1 Hz | the common service health (§7) |

- **What counts as a valid zone:** ST status 5 is valid; 6 and 9 are valid with lower confidence. Track E documents its
  filter in the service code.
- `stale_after` for `tof.obstacles` is 0.5 s. Track D sends "unknown" to the FC for stale or invalid sectors.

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
- The service replies within **200 ms**. A command that takes longer (`set_mode`, `gripper`) replies when it's done,
  ≤ 2 s.
- The client gives up after a timeout (default 1 s; `set_mode` and `gripper` 3 s) and raises an error. A late reply is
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
| `not_allowed` | Forbidden by policy (e.g. `set_mode` in `pilot` mode) |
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
`{"v":1, "ts":…, "state": "starting"|"ok"|"degraded"|"error", "detail": str, "uptime_s": float, "seq": int}`.
- `degraded` = running but the device is missing or partly working (e.g. no FC heartbeat, a ToF sensor missing).
- This replaces the iteration 1 stub topic `<name>.heartbeat`.

## 8. Namespace `esp32` (`swarm-comm`, Track E)
Mesh between drones over the ESP32 (UART protocol v2, [esp32_uart_protocol.md](esp32_uart_protocol.md) §8).

| Topic | Rate (default) | Payload (besides `v`, `ts`) |
|---|---|---|
| `esp32.link` | on change + every 5 s | `connected` (bool), `proto` (int), `fw`, `id`, `mac`, `caps` (list), `uptime_s` |
| `esp32.peers` | 1 Hz + on change | `peers`: list of `{"id", "mac", "rssi_dbm", "last_seen_s", "state": "active"\|"lost"}` |
| `esp32.rx` | per message | `from` (peer id), `mac`, `rssi_dbm`, `seq` (int), `data` (object) |
| `esp32.peer_state` | per received state, ≤ the mesh `state_hz` per peer | `from`, `mac`, `rssi_dbm`, `age_ms`, `data` (object) |
| `esp32.tx` | per `send` result | `seq`, `to`, `ok` (bool), `reason` (or `null`) |
| `esp32.status` | every 5 s | the firmware counters: `tx_ok`, `tx_fail`, `rx`, `uart_drops`, `state_stale`, `channel`, `tx_power_dbm` |
| `esp32.service` | 1 Hz | the common service health (§7) |

**Commands** (plus the common ones):

| `cmd` | `args` | Result |
|---|---|---|
| `send` | `to` (peer id, or `"*"` for all), `data` (object, compact JSON ≤ **180 bytes**) | `{"seq": n}` when queued. The delivery result follows as `esp32.tx`; a unicast is MAC-acknowledged, a broadcast only reports "transmitted" |
| `set_state` | `data` (object, ≤ 180 bytes) | `{}`. The firmware rebroadcasts the latest state at `state_hz`. **Call it at least every 0.5 s** (`state_max_age_ms`, UART v2 §8.1): a state that isn't refreshed stops being broadcast, so peers never see an old state as current |
| `peers` | – | `{"peers": [...]}` (same shape as the topic) |

No lease: the mesh commands can't move the drone.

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
| `drone.fc.status`, `.attitude`, `.position`, `.rangefinder`, `.battery`, `.gps`, `.esc`, `.events` | `fc.*` topics (latest value, `.age_s`, `.stale`) |
| `drone.fc.control()` (a context manager: `acquire` … `release`, auto-renew) | `acquire`/`renew`/`release` |
| `ctl.set_velocity(forward, right, up, yaw_rate)`, `ctl.set_altitude(alt_m)`, `ctl.hold()`, `ctl.set_mode(m)`, `ctl.gripper("open")` | the `fc` commands |
| `drone.tof.obstacles`, `.health`, `.on_frame(cb)` | `tof.*` |
| `drone.esp32.peers`, `.link`, `.on_message(cb)`, `.on_peer_state(cb)`, `.send(to, data)`, `.set_state(data)` | `esp32.*` |

Errors raise typed exceptions named after the error codes (e.g. `NotGuided`, `LeaseHeld`).
