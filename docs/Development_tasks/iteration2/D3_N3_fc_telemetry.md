# D3: N3 part 1, `swarm-fc` telemetry on the bus (Track D)

Architect task for Track D, 2026-12-05. It's the first of three N3 tasks:
- **D3** (this one): telemetry, plus the minimal `fc_control` role;
- D4: commands and the safety layer;
- D5: the `swarm-control` CLI and `make services CONTROL=`.

Binding:
- [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N3;
- **[swarm_bus.md](../../contracts/swarm_bus.md) §1–§4.1, §6 (built-in commands only), §7**;
- [Track_D_FC.md](Track_D_FC.md);
- [HANDOVER_Track_D.md](HANDOVER_Track_D.md) §4.3 (FC facts) and §6 (rules);
- the iteration 1 spec §1.3.9 (MAVLink identity), §7 (services), §10 (extensibility).

## 0. Scope
**In:**
- `swarm-fc` reads MAVLink from the FC and publishes every `fc.*` topic of contract §4.1 at the configured rates;
- it answers the built-in commands `ping`, `version` and `snapshot`;
- it reports its health on `fc.service`;
- a minimal role `fc_control` renders `/etc/swarm/fc.env`, and `swarm-fc` reads it.

**Out:**
- the lease and every movement command (D4);
- the `gripper` command (D4);
- the `swarm-control` CLI and the Makefile `CONTROL=` (D5);
- `OBSTACLE_DISTANCE` (N5).

**Never:** arming, a mode change, RC override, a parameter write, a motor test or a reboot. The only things `swarm-fc`
may send to the FC in D3 are:
- its onboard-computer `HEARTBEAT` (1 Hz);
- `COMMAND_LONG` `MAV_CMD_SET_MESSAGE_INTERVAL` (511), optionally `MAV_CMD_REQUEST_MESSAGE` (512) for `AUTOPILOT_VERSION`.

A test must prove this list.

## 1. Setup
1. `cd /home/akalexsey/AI_Projects/swarm-wt-D && git rebase automate-setup`. track/D is merged, so this is a fast-forward to the docs.
2. `make lint && make test`: record the baseline (867 passed / 1 skipped at the last merge).

## 2. Code: package `app/swarm/fc/` (replaces `app/swarm/fc.py`)
- **`python -m swarm.fc` must keep working:** the systemd unit runs it.
- Suggested layout (yours to refine): `__init__.py`, `__main__.py`, `settings.py` (env → dataclass), `link.py` (the only
  pymavlink user), `telemetry.py` (pure functions: MAVLink message → topic payload), `service.py` (the loop).
- **Settings.** Read from the process environment: the unit loads `drone.env` and `fc.env` (§3).
  - Every knob has a documented default in `settings.py`. The defaults are equal to the role defaults, and a test checks that.
  - Knobs:
    - host/port: `swarm` endpoint `127.0.0.1:14551`;
    - `FC_SYSID` (from `drone.env`);
    - the rate of each topic;
    - the heartbeat timeout: 3 s (`connected`);
    - `control_mode` and the four limits: reported in `fc.status` only.
- **Link.**
  - Use `mavlink_link.connect("udpout", host, port, component=mavlink_link.COMPONENT_SWARM_FC, source_system=<resolved
    sysid>)` and `mavlink_link.send_heartbeat`, once per second. This is the onboard identity (spec §1.3.9).
  - Accept only autopilot messages of `FC_SYSID`, compid 1 (`is_autopilot_heartbeat` for heartbeats).
  - pymavlink is imported **lazily**: the laptop venv has no pymavlink, so the tests run against a fake.
- **Stream rates.**
  - At start, and **again each time the FC comes back** after `connected` went false, send `SET_MESSAGE_INTERVAL` for:
    - `ATTITUDE` (30);
    - `LOCAL_POSITION_NED` (32);
    - `SYS_STATUS` (1) and/or `BATTERY_STATUS` (147);
    - `DISTANCE_SENSOR` (132);
    - `OPTICAL_FLOW` (100);
    - `GPS_RAW_INT` (24);
    - `EKF_STATUS_REPORT` (193);
    - `STATUSTEXT` (253, if needed).
  - The intervals come from the settings.
  - Log each `COMMAND_ACK` result **once**. A refusal or an unsupported result is a warning, never a crash.
- **Topics** (contract §4.1; every payload has `v: 1` and `ts_ms = bus.now_ms()`; units per §3):

  | Topic | Source | Notes |
  |---|---|---|
  | `fc.status` | HEARTBEAT (+ SYS_STATUS) | 2 Hz **and on change** of `connected`/`armed`/`mode`. `mode` is the ArduCopter name from `custom_mode`: use an own table in the code (no pymavlink on the laptop) that covers at least STABILIZE, ALT_HOLD, LOITER, GUIDED, LAND, RTL, BRAKE, POSHOLD, AUTO, SMART_RTL, FLOWHOLD; an unknown number gives `"MODE_<n>"`. `guided` = mode is GUIDED. `system_status` as a name. `control_mode` and `limits` from the settings. `lease: null` (D4 fills it) |
  | `fc.attitude` | ATTITUDE | rad → deg. `yaw` normalised to 0–360 |
  | `fc.local_position` | LOCAL_POSITION_NED + EKF_STATUS_REPORT | `alt_m = -z`. `valid` = a fresh position **and** the EKF flags say a horizontal and vertical position estimate. **Indoors, without GPS or flow, expect `valid=false`: publish that honestly** |
  | `fc.lidar_altitude` | DISTANCE_SENSOR, orientation 25 (down) | cm → m. `valid` = within min..max. Not published when there is no downward sensor (no Matek yet) |
  | `fc.flow` | OPTICAL_FLOW | Only if the FC sends it |
  | `fc.battery` | SYS_STATUS / BATTERY_STATUS | `null` where the FC reports "unknown" (−1) |
  | `fc.gps` | GPS_RAW_INT | Only if present. degE7 → deg, mm → m, `hdop` from eph/100 |
  | `fc.event` | STATUSTEXT | The severity name. Rate-limit identical texts (at most 1 per 5 s per text) |
  | `fc.service` | – | 1 Hz, contract §7. `state` is `degraded` while the FC isn't connected, with a detail saying why |

- **Loop:**
  - one process with a main loop (MAVLink receive with a short timeout, a publish scheduler, `CommandServer.poll()`);
  - clean stop on SIGTERM;
  - no per-message logging: the journald volume matters on the Zero 2W;
  - one log line per state change (connected/disconnected, mode, armed).
- **`CommandServer("fc", {}, service="swarm-fc", version=<app version>, snapshot=publisher.snapshot)`**: built-ins only in D3.
- Delete `app/swarm/fc.py`, and fix every reference to it (tests, docs strings in your files).

## 3. Ansible
- **New role `roles/fc_control/`** (Track D owns it): `defaults/main.yml`, `tasks/main.yml`, `templates/fc.env.j2`,
  `tasks/verify.yml`, `meta/main.yml`. Feature flag `features.fc_control: true` and tag `fc_control`, in `# track D: N3`
  blocks of `site.yml` and `playbooks/services.yml`. It goes after `app_deploy` and before `services`.
- **The role renders `/etc/swarm/fc.env`** (0644, root): the rates, the heartbeat timeout, `FC_CONTROL_MODE` and the limits.
  - The values come from the inventory.
  - **New shared knobs** in a `# track D: N3` block of `inventory/group_vars/drones/main.yml`:
    - `fc_control_mode: pilot`;
    - `fc_max_climb_mps: 0.3`;
    - `fc_max_yaw_rate_dps: 45`;
    - `fc_telemetry_rates_hz` (a dict per topic, with the contract defaults).
  - `fc_max_speed_mps` and `fc_max_alt_m` already exist (N2).
  - Assert that the mode is `pilot` or `follower` and that every limit is > 0.
- **The `swarm-fc` unit loads `fc.env`.** The services role (Track D owns it) gets an optional per-service list `env_files`.
  - Each entry is rendered as `EnvironmentFile=-<path>`; the `-` means a missing file isn't fatal.
  - The `swarm-fc` entry in `swarm_services` gets `env_files: [/etc/swarm/fc.env]` (the `# track D: N3` comment).
  - A change of `fc.env` restarts `swarm-fc` (handler; only if active).
  - No other service changes. The `services.yaml` interface for `esp32ctl` stays as it is.
- **`verify.yml` rows:**
  - `fc.env` present → PASS/FAIL;
  - `swarm-fc` active → PASS/FAIL;
  - over the bus, `ping` answers → PASS/FAIL (use `app/scripts/bus_cmd.py` from E0);
  - `snapshot` contains `fc.status` with `connected=true` → PASS, or WARN when the FC isn't connected;
  - `fc.service` state is `ok` → PASS, or WARN when `degraded`.

  Register the role in `roles/verify/defaults/main.yml` (one line, `# track D: N3`).
- Idempotent: the second setup run gives `changed=0`.

## 4. Tests (laptop, `make test`)
- A fake FC (extend `tests/fake_fc.py` or add a new one) that feeds message objects with the pymavlink attribute names.
- What the tests must cover:
  - every topic mapping, with the units (rad → deg, cm → m, degE7 → deg, −1 → null), yaw 0–360 and `alt_m = -z`;
  - the mode names, including an unknown one;
  - `valid` logic for local_position and lidar;
  - `connected` false after 3 s without a heartbeat → `fc.service` `degraded` + `fc.status` on change;
  - **intervals re-requested after a reconnect**;
  - `fc.status` 2 Hz plus on-change;
  - the publish rates follow the settings;
  - the STATUSTEXT rate limit;
  - `snapshot` returns the latest of every topic;
  - settings defaults = role defaults;
  - **never-send:** across every scenario, only HEARTBEAT, SET_MESSAGE_INTERVAL and REQUEST_MESSAGE leave the service.
    No ARM_DISARM, SET_MODE/DO_SET_MODE, RC_CHANNELS_OVERRIDE, PARAM_SET, MANUAL_CONTROL, SET_POSITION_TARGET or
    motor test, plus a source check.
- Role tests:
  - `fc.env` is rendered from the inventory and is byte-stable;
  - the unit gets `EnvironmentFile=-/etc/swarm/fc.env` only for `swarm-fc`;
  - the assert rejects a bad mode or limit.

## 5. Drone acceptance (drone1, FC connected and **disarmed**; all steps under ONE `flock`, your own `ANSIBLE_SSH_CONTROL_PATH_DIR`)
Evidence goes to `/home/akalexsey/AI_Projects/swarm-coord/handover/D3_<YYYYMMDD_HHMM>/`.
1. `make check HOST=drone1`: no failure. The new role shows as "would change".
2. The **setup pair**: run 1 changes, run 2 must give **`changed=0`**. Both RECAPs verbatim.
3. `make verify HOST=drone1`: **0 FAIL**. Copy the fc_control and fc_params rows.
4. **Rates on the bus.**
   - Add a small read-only script `app/scripts/fc_bus_rates.py` (Track D owns `app/scripts/fc_*.py`). It subscribes to
     `fc.*` for N seconds and prints the count, Hz and the max gap per topic. One sample payload per topic is printed with `--sample`.
   - Run it for 60 s on drone1 (as `akalexsey`; `swarm-run` or the venv).
   - **Expected:**
     - attitude and local_position ≈ 10 Hz;
     - status ≥ 2 Hz;
     - battery and service ≈ 1 Hz;
     - lidar_altitude and flow absent (no Matek yet);
     - gps absent or present (report which).
   - A table of all topics goes into the report.
5. **Payload sanity** (one sample each):
   - `fc.status` shows `connected: true`, `armed: false`, the real `mode`, `control_mode: "pilot"` and the limits 0.5 / 0.3 / 1.5 / 45;
   - attitude angles are plausible on the bench;
   - `local_position.valid` (expect false indoors: report it).
6. **Robustness, no FC writes:**
   - `systemctl kill -s KILL swarm-fc` (through Ansible or sudo is fine; the vault is used only by make) → it restarts within RestartSec;
   - `journalctl -u swarm-fc` shows a clean restart and intervals requested again.
   - **The FC USB replug is NOT done by you.** It needs the user; prepare the command and the expected log lines in the report.
7. **Cost:**
   - `swarm-fc` CPU% and RSS over 60 s (`pidstat` or `ps`);
   - the journal lines per minute of `swarm-fc` (it must be low: no per-message logs).
8. **Other clients still work:** `fc-params diff` (it has its own endpoint) and `make verify`'s mavlink_router probe still PASS.

## 6. Hard limits
- No arming, no mode change, no RC, no parameter write, no motor test, no reboot. The ESC and motors are connected.
- The only drone state changes are the Ansible role/unit installs and the `swarm-fc` restarts.
- Re-read the tail of `BOARD.md` before each drone stage. A STOP for Track D means stop at once.
- If drone1 is unreachable:
  1. check `getent hosts drone1.local; ping -c3 drone1.local`;
  2. a laptop-only name glitch may be retried **once**;
  3. otherwise stop, release the lock, post OUTAGE and report.

  No power-cycles.
- Don't edit `docs/**`, `README.md`, `CLAUDE.md`, the contracts, or Track E/F files (`swarm.bus` is Track E's). A missing
  bus feature becomes a `Q:` on the board, not an edit. Shared files take small `# track D: N3` blocks only.
- Never touch the git stash, push or merge. Never touch `vault.yml`. When the task is done, don't start D4.

## 7. Finish
- Commit in logical pieces (conventional commits, trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`).
- `make lint` and `make test` green, with the counts before and after.
- Post `READY: track/D <sha> (D3 N3 telemetry)` + 3 evidence lines on the board.
- The final report covers:
  - the commits and the files;
  - test counts;
  - each §5 step's evidence (RECAPs and verify rows verbatim, the rates table, the samples);
  - the never-send test names;
  - deviations;
  - open questions for D4. In particular: how `GUIDED` velocity setpoints should be sent on 4.7.3 (`SET_POSITION_TARGET_LOCAL_NED` in `MAV_FRAME_BODY_OFFSET_NED` and the type mask), checked against the 4.7.3 docs or source.
