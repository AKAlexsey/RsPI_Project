# D6: N5 phase 1, collision avoidance data to the FC (`OBSTACLE_DISTANCE`) with fakes (Track D)

Architect task for Track D, 2026-12-09. N3 is complete (D3, D4, D5 merged; `RON_GEHECNC` `74770b4`). N4 (`swarm-tof`,
`tof.obstacles`) is merged. N5 has three phases:
1. **phase 1 (this task, laptop only):** `swarm-fc` turns `tof.obstacles` into `OBSTACLE_DISTANCE`, tested with fakes;
2. phase 2 (later, drone1, FC disarmed, propellers off): FC proximity parameters (user's OK on the values) and read-back;
3. phase 3 (later, user flies): stop before an obstacle in Loiter/GUIDED. Needs the Matek, final power wiring, guards.

Binding:
- [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N5 (acceptance);
- [swarm_bus.md](../../contracts/swarm_bus.md) §3 (sector yaw), §5 and §5.1 (`tof.obstacles`, `stale_after` 0.5 s,
  "Track D sends unknown for stale or invalid sectors"). If anything here disagrees with the contract, the contract wins;
  post a `Q:`;
- spec [01_Ansible_automation.md](../01_Ansible_automation.md) §10 (role contract);
- [Track_D_FC.md](Track_D_FC.md) §5 N5, §6 (safety); [D4_N3_fc_commands.md](D4_N3_fc_commands.md) §8–§10 and
  [D5_N3_control_mode.md](D5_N3_control_mode.md) §8 (what exists).

## 0. What phase 1 is, and what it isn't
- **Is:** the conversion, the 10 Hz sender inside `swarm-fc`, staleness handling, the knobs, the counter, the verify row,
  all proven with fakes on the laptop.
- **Isn't:** any FC parameter (`PRX*`, `AVOID_*`), any drone run, any flight, the ceiling sensor (decision 9), a bus
  command or a contract field. Nothing is deployed to drone1 in this task.

## 1. Setup
1. `cd /home/akalexsey/AI_Projects/swarm-wt-D && git status` (clean), `git rebase RON_GEHECNC`.
2. `make lint && make test`: record the baseline counts **before** editing (about 7 min; don't edit while it runs).
3. Read: `app/swarm/fc/service.py` (loop, `step()`, publish scheduler, counters), `link.py` (`COUNT_KEYS`, send
   methods), `settings.py`, `tests/fake_fc_stream.py` (`SimFC`, `FakeConn`, `Rig`), `tests/test_fc_never_send.py`,
   `app/swarm/bus.py` (`Subscriber`, `poll_subscribers`), `app/swarm/tof/service.py` (how `tof.obstacles` is built:
   `valid` = a valid zone exists, so **an empty sector is `valid=false`**), `roles/fc_control/`.
4. **Read the ArduPilot source at tag `Copter-4.7.3`** (as D4 did for the GUIDED handler): `libraries/AP_Proximity/
   AP_Proximity_MAV.cpp` (`handle_msg` for `OBSTACLE_DISTANCE`) and the boundary/timeout code it uses. Write down, with
   file:line, in the final report: how bin *i*'s angle is computed (`increment`, `increment_f`, `angle_offset`,
   `frame`); what 0, 65535, `> max_distance`, `< min_distance` and `== min_distance` mean; whether one message replaces
   the previous picture or merges; the timeout after which the data counts as stale; any component/sysid filter.
   **If the source contradicts decision 2 or 3, stop and post a `Q:`** instead of guessing.

## 2. Design (architect decisions)
1. **Where:** in `swarm-fc` (the only MAVLink writer to the FC, component 191). New module
   `app/swarm/fc/obstacles.py`: a pure conversion function and a small feed object with an injectable clock. No new
   process.
2. **Message:** `OBSTACLE_DISTANCE` (#330, MAVLink 2), `sensor_type` = `MAV_DISTANCE_SENSOR_LASER` (0),
   `frame` = `MAV_FRAME_BODY_FRD` (12), 72 bins of 5° (`increment` 5 and `increment_f` 5.0), `angle_offset` 0, so bin
   *i* is at *i*·5° clockwise from forward (the contract's sector yaw, wrapped to 0..355). `min_distance` /
   `max_distance` in cm from the payload's top-level `min_range_m` / `max_range_m`. `time_usec` = the payload `ts_ms`
   × 1000. **Call `obstacle_distance_send` with keyword arguments** (the laptop has no pymavlink; keywords can't get the
   order wrong). Check the parameter names against pymavlink's generated `common.py` and cite them in the report.
3. **Conversion** (`distances_cm(payload) -> list[int]` of 72):
   - start with all bins `65535` (unknown);
   - for each sector with `valid=true`: every bin whose angle lies within `yaw_deg ± width_deg/2` (inclusive, with
     wrap-around at ±180) gets `round(min_m × 100)`, clamped to `[min_distance, max_distance]`; where sectors overlap the
     **smaller** distance wins;
   - an obstacle nearer than `min_range_m` is sent as `min_distance` (closest known), never dropped;
   - `valid=false` sectors and bins no sector covers stay `65535`. On drone1 that's the 30° gaps between the 60°
     sensors, and every sector with nothing in range (contract §5: no usable data = unknown, not "clear");
   - a malformed payload (wrong `v`, missing fields, wrong types, `min_range_m >= max_range_m`) → not used, one
     rate-limited WARNING. Never raise inside the loop.
4. **Freshness:** a payload is fresh for `fc_control_obstacle_stale_s` (default **0.5**, the contract's
   `stale_after`) after `swarm-fc` **received** it (its own monotonic clock). **Stale or never received → send
   nothing**, so the FC's proximity driver times out and reports no data. That's the plan's acceptance "no ToF data → the
   FC sees the proximity data as stale". Don't send all-unknown instead: that would look like a healthy sensor seeing
   nothing.
5. **Sending:** its own schedule at `fc_control_obstacle_rate_hz` (default **10**), using the latest fresh payload,
   **only while the FC is connected**. It doesn't depend on armed, mode, lease or `control_mode`. It isn't a movement
   command, and the pilot needs it in every mode. One journal line per transition: `obstacles: sending to the FC` /
   `obstacles: stopped (no fresh tof.obstacles)`. Nothing per message.
6. **Bus input:** `swarm.bus.Subscriber` on `tof.obstacles`, created at start (ZeroMQ connects lazily, so `swarm-tof`
   may start later or restart). Each `step()` drains it **non-blocking**, keeping only the newest. It must not delay the
   MAVLink receive, the setpoint stream or the command server. Closed in `close()`.
7. **Gate:** knob `fc_control_obstacles_enabled` (default **true**). `false` = no subscriber and never a send. The real
   gate on the FC is `PRX1_TYPE` (phase 2): with it at 0, ArduPilot ignores the message.
8. **Observability:** add `OBSTACLE_DISTANCE` to `link.COUNT_KEYS` (so `fc.service.sent` shows it). No new topic or
   `fc.status` field (no contract change beyond one sentence, which the architect adds at merge).
9. **Out of scope:** the upward `top` sensor (`up_min_m`) as a `DISTANCE_SENSOR` with orientation UP; the downward
   lidar is the Matek's on the FC. Record it as a known issue / later option.
10. **Safety allow-list:** `OBSTACLE_DISTANCE` joins the D4 allow-list in `tests/test_fc_never_send.py`. It's allowed
    in any FC state, but only while enabled and with fresh data. Update its docstring and keep every other rule. On a
    disarmed FC it makes nothing act. On an armed FC with avoidance configured it can slow or stop the drone, which is
    its purpose. That only becomes possible after the phase 2 parameters, with the user's OK.

## 3. Files
| File | Change |
|---|---|
| `app/swarm/fc/obstacles.py` (new) | `distances_cm()`, `ObstacleFeed` (latest payload, receipt time, `fresh(now)`, rate schedule `due(now)`) |
| `app/swarm/fc/link.py` | `send_obstacle_distance(distances, min_cm, max_cm, time_usec)` with keyword args; `OBSTACLE_DISTANCE` in `COUNT_KEYS` |
| `app/swarm/fc/settings.py` | `FC_OBSTACLES_ENABLED` (bool), `FC_OBSTACLE_RATE_HZ` (1..20), `FC_OBSTACLE_STALE_S` (0.1..2.0) |
| `app/swarm/fc/service.py` | own the subscriber + feed; drain and send in `step()`; transition log lines; close |
| `roles/fc_control/defaults/main.yml`, `tasks/main.yml` (asserts), `templates/fc.env.j2` | the three knobs `fc_control_obstacles_enabled`, `fc_control_obstacle_rate_hz`, `fc_control_obstacle_stale_s` |
| `roles/fc_control/tasks/verify.yml` | one row (decision 11 below) |
| tests | below |

11. **Verify row** (read-only, from `fc.service.sent` twice about 1 s apart): enabled, FC connected and `swarm-tof`
    active → the `OBSTACLE_DISTANCE` count grows → PASS; it doesn't grow → **WARN** "no obstacle data sent (is
    `tof.obstacles` fresh?)", not FAIL (a missing ToF sensor mustn't fail the FC role); disabled → PASS "disabled".

## 4. Tests (laptop, `make test`)
1. `distances_cm`: drone1's 4 sensors (0/90/180/−90, 60°) → exact bin sets, gaps `65535`; wrap-around at ±180
   (sector at 180 and at −170); overlap → smaller wins; clamp below `min_range_m` and above `max_range_m`; `valid=false`
   → unknown; one sector only; no sectors → all unknown; malformed payloads → rejected.
2. Feed + service (`SimFC`, fake clock, fake subscriber):
   - fresh data at 10 Hz → `OBSTACLE_DISTANCE` sent at 10 Hz (±1 over 3 s) with the expected bins;
   - the last payload ages past 0.5 s → sends stop within one period; new data → they resume; one log line per
     transition;
   - FC not connected → none sent; reconnect → resumes;
   - disabled → no subscriber created, none sent;
   - sent in STABILIZE disarmed **and** in GUIDED armed with a lease held, and the setpoint stream keeps its rate and
     the command latency is unchanged with obstacles flowing;
   - burst of 20 queued payloads → only the newest is used, the loop isn't delayed.
3. `test_fc_never_send.py`: the allow-list includes `OBSTACLE_DISTANCE`; the checker still fails on every forbidden
   item; the new module is in its file set.
4. Settings + role: defaults equality test covers the 3 knobs; out-of-range values fail the assert before any change;
   `fc.env` renders the keys; idempotent second run.

**Laptop acceptance:** `make lint` 0 failures; `make test` green, counts before/after; `obstacles.py` ≥ 90 % covered
(`pytest-cov` in the laptop `.venv` only); the ArduPilot findings of §1.4 in the report. Post
`STATUS: D6 phase 1 done (laptop)` and **stop**.

## 5. Phase 2 preview (not this task; for planning only)
Bench on drone1, FC disarmed, propellers off. Parameters through N2 `fc_params` with the user's OK on every value:
`PRX1_TYPE` = 2 (MAVLink), `AVOID_ENABLE`, `AVOID_MARGIN`, and `AVOID_BACKUP_SPD` = 0 (no back-away motion indoors).
Read-back: the FC's own proximity report (`DISTANCE_SENSOR` per sector from the FC) shows a hand in front of a sensor;
stop `swarm-tof` → the FC reports the proximity data as stale.

## 6. Hard limits
- Laptop only. **No drone contact** (not even read-only ssh is needed), no lock.
- No FC parameter files changed (`inventory/group_vars/drones/fc_params.yml` untouched).
- Don't edit `docs/**`, `README.md`, `CLAUDE.md`, the contracts, or Track E/F/G files (`app/swarm/tof/`,
  `app/swarm/api/`). Shared files take small `# track D: N5` blocks only.
- **Scope discipline (user):** what this file requires, no polishing. Small bugs and ideas go into the final report
  under "Improvements / known issues" (what, impact, where).
- Never push, merge or touch `vault.yml`. Run the full suite once after the last edit; leave no background watchers.

## 7. Finish
- Logical conventional commits, trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`.
- Final report: commits and files; counts before/after; coverage; the ArduPilot findings (file:line); the pymavlink
  parameter names; deviations; "Improvements / known issues".
- The architect reviews against this file. Phase 2 gets its own task.

## 8. Review of phase 1 (2026-12-09): ACCEPTED (laptop), not merged
- `track/D` `4fa3012` (`387e1c0` app + tests, `4fa3012` role + verify row) on `RON_GEHECNC` `de67718`.
- Architect rerun: `make lint` 0 failures (310 files); `make test` 2249 passed / 1 skipped (+104). `obstacles.py` 100 %
  (developer's pytest-cov run).
- ArduPilot Copter-4.7.3 findings (developer, `libraries/AP_Proximity/`): bin *j* at `j·increment + PRX_YAW_CORR +
  angle_offset` (`AP_Proximity_MAV.cpp:146-169`); bins of 0, 65535, `< min`, `> max` skipped, `== min/max` kept
  (:171-172), also `PRXn_MIN/MAX` (`AP_Proximity_Backend.cpp:56-72`); each message replaces the picture
  (`boundary.reset()` :163); NoData after 500 ms without a message (:27, :34-36), but stored faces expire only after
  1 s, checked every 750 ms (`AP_Proximity_Boundary_3D`), so up to about 1.75 s; `frame` is not read; no sysid/compid
  filter (`GCS_Common.cpp:4295-4313`). Decisions 2 and 3 hold.
- Accepted deviations: fixed-grid send schedule; separate "FC not connected" stop reason; 1 cm floor; verify gap 1.5 s.
- **Phase 2 must check:** (a) does avoidance stop within about 0.5 s or about 1.75 s after the data stops (does `AC_Avoid`
  gate on the proximity status?); (b) set `PRX1_MIN`/`PRX1_MAX` deliberately (they drop bins silently);
  (c) `AVOID_BACKUP_SPD` 0.
- **Why not merged yet:** a merge puts the sender on drone1 with the next `make setup`. It's harmless while
  `PRX1_TYPE` = 0, but per the project rule code reaches the main branch after hardware evidence. Phase 2 deploys
  from `track/D` and merges after it.
- Nit (not D6): one `PytestUnhandledThreadExceptionWarning` in Track E's `tests/test_api_esp32.py::
  test_the_size_limit_counts_utf8_bytes_not_characters` (thread exception, test passed). Not seen in earlier runs: a
  likely flaky thread teardown. For Track E.
