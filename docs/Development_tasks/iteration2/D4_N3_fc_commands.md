# D4: N3 part 2, `swarm-fc` commands and safety layer (Track D)

Architect task for Track D, 2026-12-08. N3 is split into three tasks: D3 telemetry (**done**, merged `e561edb`), **D4**
(this one), and D5 (the `swarm-control` CLI and `make services CONTROL=`).

Binding:
- [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N3, decisions D1 and D5;
- **[swarm_bus.md](../../contracts/swarm_bus.md) §4.2 (commands and safety rules 1–5) and §6 (command channel,
  timing, error codes)**. If anything here disagrees with them, the contract wins; post a `Q:`;
- [Track_D_FC.md](Track_D_FC.md) §6 (safety); [HANDOVER_Track_D.md](HANDOVER_Track_D.md) §4.3 (FC facts), §6 (rules);
- D3's source notes, `swarm-coord/handover/D3_after_N4_20261205/D4_source_notes.txt` and `position_source_note.txt`.

## 0. Scope and the two-phase plan

**Phase 1, laptop only (most of the work; no drone, no FC).** Everything is built and proven against the fake FC.
**Phase 2, drone1 (about 1 hour, with the user):** the FC is connected and **disarmed**, the propellers are off, and
the FC stays in its current mode (STABILIZE). Only the refusal paths and the lease are tested on hardware.

**Why the positive path isn't tested on drone1:** ArduCopter only enters GUIDED with a position estimate. drone1 has
no GPS and no Matek 3901-L0X yet (D3 measured no `LOCAL_POSITION_NED`). So in D4, the "GUIDED + armed" path is proven
**only with the fake FC**. The first real GUIDED test belongs to N10's bench test (Matek installed, user present,
propellers off). **Never switch modes or arm to get around this.**

**In:**
- the lease: `acquire`, `renew`, `release`;
- `set_velocity`, `set_altitude`, `hold`, `gripper`;
- safety rules 1–5 of contract §4.2;
- the setpoint stream and timeout;
- `fc.status` `lease` and `limits` fields filled from the real state;
- new `fc.env` knobs in the `fc_control` role;
- tests, including an updated never-send test.

**Out:**
- `swarm-control` and `make services CONTROL=` (D5);
- `OBSTACLE_DISTANCE` (N5);
- FC parameters (N2b);
- the gripper on real hardware (N9);
- any mode or arm command (contract rule 1: they don't exist in v1).

**Gripper:** implement it per the contract (`MAV_CMD_DO_GRIPPER`), isolated in its own module. The user is
reconsidering whether the servo hangs on the FC or the Pi. Only that module would change, not the bus command.

## 1. Setup
1. `cd /home/akalexsey/AI_Projects/swarm-wt-D && git fetch . RON_GEHECNC:RON_GEHECNC 2>/dev/null; git rebase RON_GEHECNC`.
   **The working branch is `RON_GEHECNC`** (user, 2026-12-08), not `automate-setup`. `track/D` was 52 commits behind
   it on 2026-12-08 (D3 merge, N4, N7, N8, U5, N11): the rebase is a fast-forward. Check that `git log -1` shows the
   `RON_GEHECNC` head, then `make deps` if `app/requirements.txt` changed.
2. `make lint && make test`: record the baseline counts.
3. Read `app/swarm/fc/` (D3), `app/swarm/mavlink_link.py`, `swarm.bus` (`CommandServer`; Track E's, read-only for
   you), `tests/fake_fc_stream.py` (D3's fake FC: `SimFC`, `FakeConn`, `Rig`; `tests/fake_fc.py` is the `fc_params` fake), `tests/fake_services.py` (`FakeFc`, contract §4.2, Track E's), and
   `tests/test_fc_never_send.py`.

## 2. Code (package `app/swarm/fc/`)

| Module | Content |
|---|---|
| `lease.py` | One lease. `acquire(client, ttl_s)`: `ttl_s` 0.2–2.0, default from `fc.env`, out of range → `bad_arg`. The token comes from `secrets.token_hex(8)`. Every lease command renews it. `lease_held` carries `held_by`. Expiry and release are events the service acts on (rule 4). Use a monotonic clock, injectable for tests |
| `safety.py` | **Pure functions**, no I/O. Argument validation (finite numbers only: NaN/inf → `bad_arg`). Clamps per rule 2: the horizontal vector is **scaled** so its direction is kept; `up`, `yaw_rate`, `alt_m` are cut. An `up > 0` at or above `max_alt_m` → 0. **With no valid altitude, `up > 0` → 0** (conservative). Returns `(applied, clamped)` |
| `setpoint.py` | The stream to the FC. While a valid setpoint exists and the FC is **GUIDED and armed**, send `SET_POSITION_TARGET_LOCAL_NED` at `FC_SETPOINT_RATE_HZ` (default 10). Frame `MAV_FRAME_BODY_OFFSET_NED` (9); type mask velocity + yaw rate `0x05C7` (velocity only `0x0DC7`); `vx = forward`, `vy = right`, `vz = −up`, yaw rate in rad/s. **Re-check the mask against the ArduCopter 4.7.3 handler** (D3 notes) and cite the line in a comment. When the client hasn't refreshed it for `setpoint_timeout_s`: send **hold once** (zero velocity), then nothing. On leaving GUIDED, disarm or FC loss: stop sending at once, with no hold (the FC isn't in GUIDED anyway) |
| `altitude.py` | `set_altitude` is a **Pi-side vertical controller** in this task: `up = clamp(kp · (alt_target − alt_m), ±climb)`, with `alt_m` from `LOCAL_POSITION_NED` (valid only). If the 4.7.3 handler accepts a z-position target together with xy velocity in one message, report it in your final report (a later simplification) but keep the Pi controller now. No valid altitude → `rejected`, `msg` "no altitude estimate" |
| `gripper.py` | `COMMAND_LONG` `MAV_CMD_DO_GRIPPER` (211): param1 gripper 1, param2 0 = release (`open`) / 1 = grab (`close`). Wait ≤ 2 s for the `COMMAND_ACK`; not accepted → `rejected` (`msg` = the result name); no ACK → `rejected` "no ack". Any mode; lease required |
| `commands.py` | The handlers on D3's existing `CommandServer`. **Check order for movement commands:** `bad_arg` → `lease_required`/`lease_held` → `fc_unavailable` → `not_guided` → `not_armed`. `hold`: lease, any mode, a no-op outside GUIDED. Reply within 200 ms (contract §6); the gripper replies within 2 s **without blocking other commands** |
| `service.py` | Wire it in. `fc.status` publishes `lease` (`{"client", "expires_in_s"}` or `null`) and `limits` from the real values. One journal line per lease change, clamp (rate-limited) and refusal class. **Outgoing-message counters per MAVLink type** in `snapshot` (or a `sent` field in `fc.service.detail`): the drone acceptance uses them as evidence |

**Never sent** (extend `test_fc_never_send.py`; the test must fail if any of these appears):
- arm/disarm (`MAV_CMD_COMPONENT_ARM_DISARM` 400);
- any mode change (`SET_MODE`, `MAV_CMD_DO_SET_MODE` 176);
- `RC_CHANNELS_OVERRIDE`, `MANUAL_CONTROL`;
- `PARAM_SET`;
- the motor test (209);
- a reboot (246);
- `SET_POSITION_TARGET_GLOBAL_INT`, `SET_ATTITUDE_TARGET`.

**Allowed in D4:**
- `HEARTBEAT`;
- `COMMAND_LONG` 511, 512 and 211;
- `SET_POSITION_TARGET_LOCAL_NED`, **only while the last FC HEARTBEAT said GUIDED and armed**. A test asserts this
  condition for every setpoint sent.

## 3. Ansible (role `fc_control`, yours)
New knobs in `roles/fc_control/defaults/main.yml`, rendered into `fc.env.j2`:
- `fc_control_setpoint_timeout_s: 0.5`
- `fc_control_setpoint_rate_hz: 10`
- `fc_control_lease_ttl_default_s: 1.0`
- `fc_control_alt_kp: 0.8`
- `fc_control_gripper_ack_timeout_s: 2.0`

Validate them in `settings.py` (finite, in range; a bad value fails the service start with a clear message, as D3
does). Extend `verify.yml` only if a new check is cheap and read-only. The `fc_max_*` limits already exist; don't
rename them.

## 4. Tests (laptop, `make test`)
Extend the fake FC so a **test** can put it in GUIDED/armed and change mode or arm state mid-stream. That's fake
state only.
1. **Safety:** every clamp; vector scaling keeps the direction; boundaries; NaN/inf; `up` at max altitude; `up` with
   no valid altitude.
2. **Lease:** acquire, renew, release; a second client gets `lease_held` + `held_by`; expiry; TTL bounds; the token
   is required on every movement command.
3. **Stream:**
   - 10 Hz while refreshed;
   - after `setpoint_timeout_s` without a refresh, **exactly one** hold, then silence;
   - lease expiry → one hold;
   - release in GUIDED → one hold.
4. **Mode and arm changes mid-stream:** leaving GUIDED → sending stops within one period and the next command gets
   `not_guided`, while the lease survives (rule 3); disarm → `not_armed`; FC heartbeat loss → `fc_unavailable` and no
   sending.
5. **Altitude:**
   - the fake FC integrates `up` and the target is reached without overshoot above `max_alt_m`;
   - no estimate → `rejected`;
   - `set_velocity` with `up` cancels the altitude target.
6. **Gripper:** ACK accepted, denied, missing; another command answered while the gripper waits.
7. **Timing:** every reply under 200 ms with the stream running (median and maximum printed).
8. **Error-code order** (§2 table), one test per step.
9. **API compatibility:** run `swarm.api` `Drone().fc.control()` (Track E's code, unmodified) against the **real**
   `FcService` over the fake MAVLink FC: acquire, `set_velocity`, `NotGuided`, `LeaseHeld`, release. Found an API bug?
   Post a `Q:` on the board; don't edit Track E files.
10. **Never-send** (§2).

**Laptop acceptance:** `make lint` 0 failures, `make test` green with the counts before and after, coverage of the new
modules ≥ 90 %. Post `STATUS: D4 phase 1 done (laptop)` on the board, then **stop and wait** for the architect to
schedule phase 2 with the user.

## 5. Drone acceptance (phase 2: drone1, FC on USB and **disarmed**, propellers off, user confirmed; ONE `flock`, own `ANSIBLE_SSH_CONTROL_PATH_DIR`)
The user runs anything that needs `sudo` (`make setup`/`verify`; the vault route is denied to agents). Before starting,
check the board tail and post `DRONE1 RESERVED`.
1. **State before:** `fc.status` (mode STABILIZE, `armed` false, `connected` true), `make verify` summary.
2. **Install:** the user runs `make setup HOST=drone1` twice; the second run must report `changed=0`. (The Makefile
   has no tag option. Don't add one in D4.) Check that `fc.env` has the new keys.
3. **Commands** with `app/scripts/bus_cmd.py`:
   - `acquire` → lease;
   - a second client → `lease_held` (with `held_by`);
   - `set_velocity`/`set_altitude` → `not_guided`;
   - `hold` → `{}`;
   - `renew`; `release`;
   - acquire again and let it expire → `lease_required` on the next command;
   - bad arguments → `bad_arg`.
4. **The API:** `drone.fc.control()` acquire, `set_velocity` → `NotGuided`, release.
5. **Nothing sent:** the outgoing counters before and after steps 3–4 show **0** `SET_POSITION_TARGET_LOCAL_NED`,
   **0** `COMMAND_LONG` 211, and no new message types except `HEARTBEAT` and the D3 interval requests.
6. **Restart:** `kill -9` of `swarm-fc` while a lease is held → restarted within about 2 s, the old token gets
   `lease_required`, telemetry resumes, and nothing is sent.
7. **After:** `make verify HOST=drone1` (the user runs it) → 0 FAIL; `fc.status` unchanged (STABILIZE, disarmed).
8. **Not done in D4:** the gripper on hardware (N9), any GUIDED test (N10), any mode or arm action.

Evidence goes to `swarm-coord/handover/D4_<date>/` with `INDEX.txt`.

## 6. Hard limits
- No arming, no mode change, no RC, no parameter write, no motor test, no reboot.
- No gripper command to the real FC in D4.
- The ESC and motors are connected: treat every command as live.
- Re-read the board tail before phase 2. A `STOP` for Track D means stop at once.
- drone1 unreachable:
  1. `getent hosts drone1.local; ping -c3 drone1.local`;
  2. retry once;
  3. otherwise release the lock, post `OUTAGE` and report.

  No power-cycles.
- Don't edit `docs/**`, `README.md`, `CLAUDE.md`, the contracts, or Track E/F/G files. Shared files take small
  `# track D: N3` blocks only.
- Never push, merge or touch `vault.yml`. When D4 is done, don't start D5.

## 7. Finish
- Logical commits (conventional, trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`).
- Post `READY: track/D <sha> (D4 N3 commands)` + 3 evidence lines.
- **Final report:**
  - commits and files;
  - test counts before and after;
  - the §5 evidence, verbatim;
  - the never-send list as tested;
  - the type mask with its 4.7.3 source line;
  - the answer on a z-position + xy-velocity combination;
  - deviations;
  - questions for D5 and N10.

## 8. Architect decisions and corrections (2026-12-08, user-approved)
Corrections:
- D3's fake FC is `tests/fake_fc_stream.py` (§1.3 fixed). Extend it for §4 (GUIDED/armed, mode/arm change, `up` integration).
- Coverage: `pytest-cov` is installed in the laptop `.venv` only for the measurement (`.venv/bin/pip install pytest-cov`).
  It is **not** a project dependency; don't add it to `app/requirements.txt` or the Makefile.

Decisions (they fill gaps of §2; contract §4.2 still wins):
1. **`set_altitude` is subject to the setpoint timeout too.** Without a `set_velocity`/`set_altitude` refresh for
   `setpoint_timeout_s`: hold once, then silence (rule 4; matches the `swarm.api` docstring). A hung program always stops.
2. **`hold`** = one zero-velocity setpoint (only if GUIDED and armed), then silence; it clears the velocity and the altitude
   target. Outside GUIDED, or disarmed: nothing is sent, reply `{}`.
3. **Lease errors:** no lease held → `lease_required`; a lease held and the token missing or wrong → `lease_held` with
   `held_by`. `acquire` while a lease is held → `lease_held`, also for the same client name (the token is the identity).
   `renew`/`release` with no lease held → `lease_required`.
4. **FC disconnected:** `acquire`/`renew`/`release` still work (a short FC dropout doesn't cost the lease). Movement
   commands, `hold` and `gripper` → `fc_unavailable` (rule 5). Order for `hold`/`gripper`: `bad_arg` → lease → `fc_unavailable`.
5. **Arguments:** `alt_m` < 0 → `bad_arg`, above `max_alt_m` → cut. `climb_mps` ≤ 0 → `bad_arg`, above
   `max_climb_mps` → cut (`clamped: true`). One gripper command at a time; a second one while it waits → `rejected`
   "gripper busy".
6. **Outgoing counters:** an optional field `sent` in the `fc.service` payload (contract §9: additive, no version bump),
   e.g. `{"HEARTBEAT": n, "COMMAND_LONG/511": n, "COMMAND_LONG/512": n, "COMMAND_LONG/211": n,
   "SET_POSITION_TARGET_LOCAL_NED": n}`. Counted at the one send point in `link.py`. `snapshot` carries it.
7. **Ranges of the new knobs** (`settings.py` and role asserts): `setpoint_timeout_s` 0.2–1.0;
   `setpoint_rate_hz` 2–50; `lease_ttl_default_s` 0.2–2.0; `alt_kp` > 0 and ≤ 5; `gripper_ack_timeout_s` 0.1–2.0.
8. **GUIDED means the mode name `GUIDED` only** (not `GUIDED_NOGPS`, which takes attitude targets).

9. **Combining `set_velocity` and `set_altitude`** (architect, after Pass A). `swarm.api` always sends `up`, so "setting
   `up` cancels an altitude target" means **`up ≠ 0`**. `set_velocity` with `up == 0` keeps an active altitude target.
   Each target has its own refresh time: horizontal = the last `set_velocity` while it is fresh, else 0; vertical = the
   altitude controller while the altitude target is fresh, else the last `up` while fresh, else 0. When neither is fresh:
   hold once, then silence (decision 1).
10. **The ceiling is enforced on every streamed setpoint**, not only when the command arrives: each tick, a positive
    vertical speed is cut to 0 at or above `max_alt_m` or without a valid altitude (the drone keeps climbing while one
    setpoint is repeated).

Scope discipline (user, 2026-12-08): implement what §2–§5 require; no polishing. Small bugs, edge cases and improvement
ideas found on the way go into the final report under **"Improvements / known issues"** (one line each: what, impact,
where). Don't fix them unless they block D4. The architect copies them to `README.md` "Known Issues".

Delivery: phase 1 in three developer passes, each reviewed by the architect:
- **A**: settings/role knobs, `safety.py`, `lease.py` (§4.1–4.2);
- **B**: `link.py` send methods + counters, `setpoint.py`, `altitude.py`, fake FC, never-send (§4.3–4.5, §4.10);
- **C**: `gripper.py`, `commands.py`, `service.py` wiring, API compatibility, timing, coverage (§4.6–4.9).

## 9. Progress and resume point (2026-12-08 13:05, paused by the user)
**Done:**
- Phase 1 (laptop), architect-approved. `track/D` head **`cb35064`** (rebased onto `RON_GEHECNC` `306dd30`; not merged,
  not pushed). Commits: knobs `fc_control`; `safety.py` + `lease.py`; `link.py` sends + counters; `setpoint.py` +
  `altitude.py` + service wiring; stream tests + never-send; `gripper.py` + `commands.py` + service wiring; command,
  timing and API tests; `app/scripts/fc_cmd_check.py`. Last architect run (Pass C): lint 0, `make test` 2008 passed /
  1 skipped, new modules 100 %; with the script: 2020 passed / 1 skipped (developer's run).
- 4.7.3 source check: mask `0x05C7` (frame 9) cited in `link.py`; z-position + xy-velocity in one message is **not**
  accepted (mask groups are all-or-nothing), so the Pi altitude controller stays.
- Phase 2, steps §5.1–5.2 on drone1: before-state STABILIZE / disarmed / connected; setup pair run 2 `changed=0`,
  verify 118 PASS 3 WARN 0 FAIL. drone1 runs the D4 `swarm-fc` (fc.env has the 5 new keys, `fc_cmd_check.py`
  deployed, `fc.service.sent` 0 setpoints, 0 gripper). Evidence: `swarm-coord/handover/D4_20261208/` (`INDEX.txt`).
- drone1.lock released, `DRONE1 FREE` on the board.

**To resume (phase 2b):**
1. Re-confirm with the user: propellers off, FC on its own power and disarmed, mode switch not GUIDED, ESP32 not
   swapped yet (H2 comes after D4, user decision "option A").
2. Developer: board tail, lock, `DRONE1 RESERVED`; `fc.status` STABILIZE/disarmed/connected; `git log -1` = `cb35064`
   (rebase if `RON_GEHECNC` moved; if code changed, re-run lint/test and the user re-runs the setup pair).
3. §5.3–5.5: `ssh akalexsey@drone1.local 'swarm-run fc_cmd_check.py'` → all PASS, exit 0 (covers lease, refusals,
   expiry, bad args, the API step, the `sent` deltas).
4. §5.6: shell 1 `swarm-run fc_cmd_check.py --restart-check`; at `READY:` shell 2
   `ssh akalexsey@drone1.local 'kill -9 $(systemctl show -p MainPID --value swarm-fc)'` (no sudo: `User=akalexsey`).
   Don't use `pkill -f "swarm.fc"` over ssh (the pattern matches the ssh shell).
5. §5.7: the user runs `make verify HOST=drone1` from `swarm-wt-D` (0 FAIL); `fc.status` unchanged.
6. Developer: evidence + `INDEX.txt`, `DRONE1 FREE`, `READY: track/D <sha> (D4 N3 commands)`. Architect review →
   merge `--ff-only` into `RON_GEHECNC` with the user's OK. Then the user does H2.

## 10. Result (2026-12-08): DONE, merged
- Phase 2b on drone1: `fc_cmd_check.py` 16 PASS / 0 FAIL (exit 0); `--restart-check` 5 PASS / 0 FAIL (systemd restart
  about 2 s, `Restart=always`, `RestartUSec=2s`; old token `lease_required`); `make verify` 118 PASS 3 WARN 0 FAIL;
  `fc.status` STABILIZE / disarmed throughout; `fc.service.sent` 0 setpoints, 0 COMMAND_LONG 211.
- Architect review: APPROVED. Merged `--ff-only` into `RON_GEHECNC` at **`8c639f2`** with the user's OK (not pushed).
- Open for later: the GUIDED path on a real FC (N10), the gripper on hardware (N9), the known issues in `README.md`.
- Questions for D5/N10: `swarm-control` must not touch the lease or the stream; N10 needs the Matek for `LOCAL_POSITION_NED`.

