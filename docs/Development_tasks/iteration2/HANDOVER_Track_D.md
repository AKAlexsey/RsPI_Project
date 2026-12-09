# Handover: Track D (flight controller, iteration 2)

**Written:** 2026-12-04 at 21:50 CET by the Track D architect, when the user paused the track after N2a was merged.
**Updated:** 2026-12-05 at 10:05 CET. N3 started with **D3 (telemetry)**, and the user stopped it during the laptop
phase to delegate it to another agent. **Start with §12**: the current task and how to resume it.
**Purpose:** a new LLM session, as architect or developer, can continue Track D from this file alone. Everything else
is linked from here. This version replaces the earlier ones; the history is in git (`git log -- <this file>`) and in §11.

> **Check first that this snapshot is still current** (other sessions work in parallel):
> ```
> git -C /home/akalexsey/AI_Projects/Swarm_Intelligence log --oneline -5 automate-setup   # contains 10e6aef
> git -C /home/akalexsey/AI_Projects/Swarm_Intelligence worktree list
> tail -15 /home/akalexsey/AI_Projects/swarm-coord/BOARD.md
> fuser -v /home/akalexsey/AI_Projects/swarm-coord/drone1.lock      # who uses the drone now
> ```

---

## 1. The project in 30 seconds
- **swarm-pi** provisions, with Ansible, a Raspberry Pi Zero 2W companion computer on each drone of a 5-drone swarm.
  Each Pi is connected to:
  - an ESP32 on the UART (the ESP-NOW mesh between drones);
  - a ToF sensor array on I2C (obstacle distances);
  - an ArduPilot flight controller (FC) on USB.

  The Pi runs the swarm software as systemd services that talk over a local ZeroMQ bus.
- **Iteration 1** (provisioning, services, verify) is done, except M7 stage 3 (the Wi-Fi guard `enforce` test with the user).
- **Iteration 2** integrates the systems:
  - the services own the hardware;
  - a client API `swarm.api` (`drone.fc`, `drone.tof`, `drone.esp32`);
  - a first program that flies by velocity, indoors.
- **Track D owns the FC side of iteration 2:**

  | Milestone | Content | State |
  |---|---|---|
  | **N2** | ArduPilot parameter management | **N2a done and merged.** N2b waits for the user |
  | N3 | The real `swarm-fc` service | Unblocked; waits for the user's go |
  | N5 | Collision avoidance | Later |
  | N9 | The gripper | Later |
  | N10 | The first velocity program | Later |
- **The FC:** GEPRC Taker H743 running **ArduCopter 4.7.3**, on USB `1209:5741` → `/dev/fc` → `ttyACM0` (dwc2 host
  driver). The Pi reaches it only through **mavlink-router v4**, whose UDP servers listen on 127.0.0.1 only:

  | Port | Endpoint | Client |
  |---|---|---|
  | 14551 | `swarm` | `swarm-fc`, component 191 |
  | 14552 | `guard` | wifi-guard, 192 |
  | 14553 | `tools` | scripts and the verify probe, 193 |
  | 14554 | `params` | `fc-params`, 194 |

  Pi clients identify as an **onboard computer** with the vehicle's sysid (spec §1.3.9), never as a ground station.

## 2. Where everything is

### 2.1 Repos, worktrees, folders
| What | Path | Branch / state at writing |
|---|---|---|
| Main tree: docs, merges, architect | `/home/akalexsey/AI_Projects/Swarm_Intelligence` | `automate-setup` (`2c422da`). Contains A, B, E0 and D. **Never push** |
| Track D worktree (developer) | `/home/akalexsey/AI_Projects/swarm-wt-D` | `track/D` = `10e6aef` = merged. Rebase onto `automate-setup` before new work |
| Track B worktree (iteration 1) | `/home/akalexsey/AI_Projects/swarm-wt-B` | `track/B` `1895f23`, merged. M7 stage 3 still open |
| Track A worktree (iteration 1) | `/home/akalexsey/AI_Projects/swarm-wt-A` | `track/A` `aa92884`, merged. A6 (router restart backoff) queued |
| Track E worktree | `/home/akalexsey/AI_Projects/swarm-wt-E` | `track/E`. E0 merged as `291ef4a`. N4 (`swarm-tof`) planned |
| Track F: ESP32 firmware, separate C repo | `/home/akalexsey/AI_Projects/swarm-esp32-fw` | `main`. F2 (UART v2) in progress, laptop and USB boards only |
| Coordination board (append-only log) | `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md` | Line types: `READY`, `REVIEW`, `APPROVED`, `MERGED`, `STOP`, `OUTAGE`, `LOG`, `Q` |
| Drone lock | `/home/akalexsey/AI_Projects/swarm-coord/drone1.lock` | `flock -w 3600 <lock> <cmd>` around every drone run |
| Evidence folders | `/home/akalexsey/AI_Projects/swarm-coord/handover/` | Track D: `D2_20261204_1600/`, `D2_review_20261204/`, `D2a_review_fixes_20261204/`, `D2_resume_20261204_1957/` (the accepted D2 run) |
| Parameter backups on the laptop | `<worktree>/backups/fc_params/drone1/` | gitignored. Baseline `baseline-20261204T185814Z.param` (1197 parameters, sha256 `f21c08f0…a2f3`) + 3 apply backups |
| Vault | `inventory/group_vars/drones/vault.yml` | Untracked. **Never commit, print or decrypt it.** Copy it into a new worktree from the main tree. `make` passes `~/.config/swarm-pi/vault-pass` |

- **Test drone:** **drone1** (`drone1.local`, last seen at 192.168.2.139), user `akalexsey`, key auth.
- **sudo** needs the vault password, so anything privileged goes through Ansible.
- **drone2** is commented out of `inventory/hosts.yml` (not built).

### 2.2 Agentic configuration of the project (references)
| File | What it is |
|---|---|
| [CLAUDE.md](../../../CLAUDE.md) | Project rules for every agent: idempotency, hardware evidence, never lock out SSH, propellers off for anything that can arm, commit per task, never push. It describes the team (architect + developer) and the workflow |
| [.claude/settings.json](../../../.claude/settings.json) | `"agent": "architect"`: a plain `claude` in the main tree starts as the architect. **Allow:** `make`, `ansible*`, `yamllint`, `ssh drone1.local`, `git status/diff/log/add/commit`, reading `/dev`. **Ask:** `git push`, other `ssh`. **Deny:** `rm -rf /*`, `.env`, `*.key` |
| [.claude/agents/architect.md](../../../.claude/agents/architect.md) | Architect, model `claude-opus-5-5`, effort high. It plans, delegates to `developer`, reviews (numbered blocker / should-fix / nit), and owns `docs/**`, `README.md`, `CLAUDE.md` and the spec. Read-only on the drone. **Never approves without hardware evidence and a second idempotent run** |
| [.claude/agents/developer.md](../../../.claude/agents/developer.md) | Developer, model `claude-sonnet-5-5`, effort high. It implements and runs on drone1. Its rules: idempotent tasks, no hard-coded values in roles, boot files only through `boot_config` blocks, Python only in `/opt/swarm/venv`, libgpiod v2 only, stop and report on spec doubts |
| [.claude/skills/](../../../.claude/skills/) | `ansible-ops` (role quality, FQCN, idempotency, the review format), `gpio-config` (pins, strapping), `python-testing` (pytest), `python-packaging` (not used: the app is deployed by rsync), `systematic-debugging` (root cause first), `verification-before-completion` (evidence before "done"), `requesting-code-review`, `git-workflow-and-versioning` (conventional commits), `wdio-testing` (unused) |
| [skills-lock.json](../../../skills-lock.json) | Where each skill came from (GitHub source, commit, hash) |
| `.opencode/` | An old, gitignored, unused toolkit. Ignore it |
| [Track_D_FC.md](Track_D_FC.md) | **Track D's self-contained context file.** Paste everything below its `---` line into a new developer. It covers the files owned, the safety rules and the finish flow |
| [../parallel/00_COORDINATION.md](../parallel/00_COORDINATION.md) | The lock, the board, the merge flow (`READY` → review → `APPROVED` → `--ff-only` merge by the architect), escalation |
| [README.md](README.md) (this folder) | An index of the iteration 2 track files |

**How the sessions worked:**
1. The architect, in the main tree, writes a task file `docs/Development_tasks/iteration2/D<n>_*.md` and commits it on `automate-setup` with an explicit path.
2. It starts a `developer` subagent with a short prompt that points at the task file (template in §8.2).
3. The developer works only in `swarm-wt-D`, puts its evidence under `swarm-coord/handover/<task>_<date>/`, posts `READY` on the board, and returns a full report.
4. The architect reviews the diff, re-runs `make lint` and `make test`, checks the drone side read-only, posts `APPROVED`, and merges **only with the user's OK**.

Other architect sessions (Claude, and one Codex/GPT-6.1 Sol session that reviewed D2 and ran the D2a fixes) worked in
parallel on the same docs and board. That's allowed: each track has its own files, and the board is the shared log.

**Lessons from this session (apply them):**
- **Usage limits:** two developer agents stopped on the 5-hour limit. Keep each task to one logical step, commit after
  each piece, and resume with a *new* developer that inherits the worktree.
- **Background agents can't be stopped by the architect's tools.** To stop one: post `STOP` on the board, kill its
  drone processes (whole process group, `kill -TERM -<pgid>`), and ask the user to stop the agent in the VS Code panel.
  Developers must re-read the board tail before each drone stage.
- **The main tree's git index is shared** by the architect sessions. Commit with explicit paths: `git add <files>`, never `-A`.
- **`make deploy` / `make setup` mirror `app/` with rsync `--delete`.** A deploy from a branch that lacks another
  track's code deletes that code on the drone. Every track rebases onto `automate-setup` before a drone deploy.
- **mDNS on the laptop sometimes fails for a few seconds** ("Could not resolve hostname drone1.local"). It isn't a drone
  outage. Check with `getent hosts drone1.local; ping -c3 drone1.local` before calling it an OUTAGE. For a long run,
  `EXTRA="-e ansible_host=<ip>"` pins the address for that run only.

### 2.3 Binding documents (read in this order)
1. [CLAUDE.md](../../../CLAUDE.md).
2. [02_Iteration2_plan.md](../02_Iteration2_plan.md): **binding**. Decisions D1–D9 in §2; milestones and acceptance in §4.
3. [Track_D_FC.md](Track_D_FC.md).
4. [../../contracts/swarm_bus.md](../../contracts/swarm_bus.md): **bus contract v1, approved**. **§4 is N3's specification.**
5. [../../architecture/PORTS_AND_IDS.md](../../architecture/PORTS_AND_IDS.md): ports, sockets, MAVLink ids.
6. The iteration 1 spec [01_Ansible_automation.md](../01_Ansible_automation.md): §1.3.9, §4.5, §4.6, §7, §10 (extensibility contract), §12. Also
   [ADDING_A_ROLE.md](../../ADDING_A_ROLE.md) and [CONFIGURATION.md](../../CONFIGURATION.md).
7. Track D task files (history and rules):
   - [D1_N2a_fc_params.md](D1_N2a_fc_params.md);
   - [D2_N2a_fc_params_drone.md](D2_N2a_fc_params_drone.md);
   - [D2a_fc_params_review_fixes.md](D2a_fc_params_review_fixes.md).
8. Status: [../../STATUS_iteration2.md](../../STATUS_iteration2.md) (live) and [../../STATUS.md](../../STATUS.md) (iteration 1).

## 3. Standing instructions from the user
1. **Don't start the next task without the user's explicit go.** Report and wait. Merges count as a next step.
2. Contracts (N1) are owned by the architect and changed only through a board proposal. N1 is approved; Track D doesn't edit it.
3. **The Matek 3901-L0X** (optical flow + rangefinder) **isn't installed.** It comes later, possibly in stages. A placeholder
   parameter set exists (`flow_matek`, defined, not enabled). The free FC UARTs are SERIAL3, SERIAL6 and SERIAL7; the user chooses.
4. **Propellers:** the user confirmed "propellers off" on 2026-12-04 at 19:55, with the FC on its own power and the ESC,
   ELRS receiver and motors connected. **Re-confirm in every new session** before any drone step that writes FC
   parameters, and always before anything that can arm or move a servo or motor.
5. **Altitude fence: only partly answered.** The user wants it enforced, "keep the given altitude", "reduce to 50 cm",
   and a smooth climb to the minimum after takeoff. **Still open:**
   - is 50 cm the ceiling (instead of 1.5 m) or a floor?
   - is `FENCE_ENABLE=0` OK until the rangefinder is installed?

   Facts the user has already been given:
   - an ArduPilot fence triggers an action (Land, RTL or Brake); it never climbs *to* an altitude;
   - a smooth climb and holding the altitude belong in the Pi (bus `set_altitude` with `climb_mps`, and the clamps);
   - `AVOID_ENABLE` with the fence bit gives a soft ceiling;
   - indoors with baro-only height, a 50 cm limit will trip by mistake.
6. **Gripper servo output** (which `SERVOx`): **unanswered.**
7. drone1 is shared: one lock, and never kill another track's run.

## 4. State at 21:50 on 2026-12-04

### 4.1 Track D milestones
| # | State |
|---|---|
| **N2a** (tool + role + first sets) | **DONE.** Hardware-approved on drone1 at 21:15, **merged into `automate-setup` at 21:35** (`10e6aef`, together with track/B) |
| N2b (fence, avoidance/proximity, gripper, EKF flow sources, Matek enable) | Waiting for the user's answers (§3.3, §3.5, §3.6) |
| **N3** `swarm-fc` | **D3 (telemetry) in progress, stopped in its laptop phase on 2026-12-05 at 10:01** (uncommitted WIP, see §12). D4 and D5 follow. Sketch in §5.1 |
| N5 collision avoidance | Needs N3 and Track E's N4 (`swarm-tof`, planned in `N4_tof_service.md`) |
| N9 gripper | Needs N3 and Track E's N8 (`swarm.api`), plus the gripper output |
| N10 velocity program | Needs N3, N5 and N8 |

### 4.2 What exists (merged)
- **Tool `fc-params`** (`app/swarm/fcparams/`, `python -m swarm.fcparams`, wrapper `/usr/local/bin/fc-params`):
  - commands `dump | get | set | diff | apply [--reboot]`, plus `--json`;
  - exit codes 0 (ok / in sync), 3 (diff), 2 (error / unreachable), 4 (refused).
  - Safety:
    - a fresh autopilot heartbeat and the armed bit clear, checked right before **every** `PARAM_SET`;
    - unknown names refuse the whole apply;
    - a backup before every write (the newest 20 are kept);
    - two read-backs per write;
    - float32-exact comparison and backups (D2a);
    - the source sysid follows the resolved vehicle id (D2a);
    - `reboot_required` is reported; a reboot happens only with `--reboot`, which the role never passes;
    - there is no code path that arms, sets a mode or overrides RC (tests check this).
- **Role `fc_params`** (`features.fc_params: true`, tag `fc_params`, in `site.yml` after `app_deploy`):
  - the wanted values are merged as: enabled sets → `fc_params_host` → `MAV_SYSID` from `fc_sysid`;
  - it renders `/etc/swarm/fc_params.json`;
  - `diff` is read-only, also in `--check`;
  - `apply` runs only on a non-empty diff, never in check mode;
  - an unreachable FC is a warning (or a failure with `fc_params_require_fc: true`); an armed FC fails the run;
  - backups are fetched to the laptop;
  - `verify.yml` has 4 rows (tool/files, FC reachable on 14554, drift, backup);
  - the port comes from the `params` entry of `mavlink_router_endpoints`;
  - `fc_sysid` is required and must be unique across the play.
- **Inventory** (`# track D: N2` blocks in `inventory/group_vars/drones/main.yml`):
  - `features.fc_params: true`;
  - the `params` endpoint 14554;
  - `fc_max_speed_mps: 0.5` and `fc_max_alt_m: 1.5` (the single source for the FC sets and N3's clamps).
- **`inventory/group_vars/drones/fc_params.yml`:**
  - `limits_indoor` = `FENCE_ALT_MAX: fc_max_alt_m`, `WP_SPD: fc_max_speed_mps` (m/s on 4.7);
  - `flow_matek` (not enabled; the `{matek}` key token is replaced by `fc_params_matek_serial`, which must be 1..9);
  - `fc_params_enabled_sets: [base, limits_indoor]`.
- **Checks on the merged tree (A + B + E0 + D):** `make lint` 0 failures (201 files); `make test` **867 passed,
  1 skipped**. The skip is `tests/test_mavlink_link.py:79`, because pymavlink isn't in the laptop venv; that's expected.

### 4.3 drone1 / FC facts
- **ArduCopter 4.7.3** (`AUTOPILOT_VERSION` `0x040703ff`, official): 1197 parameters, a dump takes about 10 s.
- **4.7 renames:**
  - `SYSID_THISMAV` → **`MAV_SYSID`**;
  - `SYSID_MYGCS` → `MAV_GCS_SYSID` (255);
  - `WPNAV_SPEED` (cm/s) → **`WP_SPD` (m/s, range 0.10–20)**; also `WP_SPD_UP` 2.5, `WP_SPD_DN` 1.5, `LOIT_SPEED_MS` 12.5.
  - **Check every planned N2b name** (`AVOID_*`, `PRX1_TYPE`, `GRIP_*`, `SERVOx_FUNCTION`, `EK3_SRC*`) against the baseline dump.
- **FC values now:** `FENCE_ALT_MAX` 1.5 (the fence is **disabled**; `FENCE_ENABLE` was never written), `WP_SPD` 0.5, `MAV_SYSID` 1.
- **Serial ports:** SERIAL0/2 MAVLink2, SERIAL1 DisplayPort (42), SERIAL4 GPS (5), SERIAL8 ESC telemetry (16), **SERIAL3/6/7 free**.
- **The FC sends almost nothing by default** (72 messages in 60 s). N3 must request streams with `SET_MESSAGE_INTERVAL`.
- **On the drone:**
  - the `params` endpoint on 127.0.0.1:14554 and `TcpServerPort = 0`;
  - 3 backups in `/var/lib/swarm/fc-params/backups/`;
  - `swarm-fc` is still the **iteration 1 stub** (logs a heartbeat).
  - The app on the drone is whatever was deployed last. Run `make deploy HOST=drone1` from `automate-setup` before the next drone task.

### 4.4 Other tracks (touch points with D)
| Track | State | Touch point |
|---|---|---|
| B (iteration 1) | Merged. M7 stage 3 (`enforce` test, user at the drone) open | `make setup` puts `wifi_guard_mode` back to the inventory value (`off`) |
| A (iteration 1) | Merged. A6 queued | **A6 touches `roles/mavlink_router/`** (Track D owns that role in iteration 2). Schedule it after any D router change, then rebase |
| E | E0 merged. N4 (`swarm-tof`) planned | N3 uses E0's `swarm.bus.CommandServer`. N5 needs N4's `tof.obstacles`. N9/N10 need N8 (`swarm.api`) |
| F | F2 (UART v2) in progress, separate repo | None |

## 5. Next steps (only after the user's go)

### 5.1 N3: real `swarm-fc` service (sketch for the task file; bus contract §4 is binding)
Split it into small developer tasks (laptop with a fake FC first, then drone1 with the FC **disarmed**):
1. **D3: telemetry.**
   - Package `app/swarm/fc/`, replacing `fc.py`; `python -m swarm.fc` must keep working.
   - MAVLink through endpoint `swarm` 14551, component 191, with `mavlink_link.connect(component=COMPONENT_SWARM_FC)`.
   - `SET_MESSAGE_INTERVAL` at start and after an FC reconnect, with the rates from `/etc/swarm/fc.env`.
   - Publish with `swarm.bus.Publisher`: `fc.status`, `fc.attitude`, `fc.local_position`, `fc.lidar_altitude`,
     `fc.flow`, `fc.battery`, `fc.gps`, `fc.event`, `fc.service`. Every payload has `v` and `ts_ms` (monotonic ms).
   - Tests use a fake FC. Acceptance on drone1: the rates are measured on the bus, e.g. with `app/scripts/bus_cmd.py`
     and a subscriber.
2. **D4: commands + safety layer.** `swarm.bus.CommandServer` on `ipc:///run/swarm/fc.cmd.sock`.
   - Commands: `acquire`/`renew`/`release` (the lease), `set_velocity` (body frame), `set_altitude`, `hold`, `gripper`,
     plus the common `ping`/`version`/`snapshot`.
   - Clamps: speed 0.5, climb 0.3, yaw rate 45, altitude 1.5.
   - A 0.5 s setpoint timeout → hold once.
   - `not_guided` / `not_armed` / `fc_unavailable` errors.
   - **No arm and no mode command in v1.**
   - Acceptance: the clamp and the timeout proven with the fake FC; on drone1 (disarmed), commands refused outside `GUIDED`.
   - Gripper and real `GUIDED` tests only with the user, propellers off.
3. **D5: role `fc_control` + CLI.**
   - `/etc/swarm/fc.env`: `fc_control_mode: pilot|follower` (default `pilot`), the limits, the rates, the timeouts.
   - New inventory knobs: `fc_max_climb_mps` 0.3, `fc_max_yaw_rate_dps` 45, `fc_setpoint_timeout_s` 0.5, and the lease TTL.
   - `swarm-control pilot|follower|status`, the same pattern as `wifi-guard`: a runtime change that the next Ansible run resets.
   - `make services CONTROL=pilot|follower`: no `HOST` = the whole fleet; a `# track D: N3` block in the Makefile.
   - `verify.yml`.
   - The role goes into `site.yml` and `playbooks/services.yml`.
- **Acceptance (plan §4 N3):**
  - unit tests with the fake FC;
  - telemetry at the configured rates on drone1;
  - refusals outside `GUIDED`;
  - clamp and timeout proven;
  - `swarm-control` switches without a reinstall;
  - two idempotent setup runs;
  - `make verify` with 0 FAIL.

### 5.2 N2b (needs the user's answers)
- **Fence:**
  - `FENCE_ENABLE`/`FENCE_TYPE`/`FENCE_ACTION` per the user's answer (§3.5);
  - plan D5 updated (the altitude value);
  - `fc_max_alt_m` changed if the ceiling becomes 0.5 m.
- **Avoidance:** `PRX1_TYPE=2` (MAVLink, for N5) and `AVOID_*`.
- **Gripper:** `GRIP_ENABLE`/`GRIP_TYPE` and `SERVOx_FUNCTION=28` once the output is known.
- **EKF3 flow sources + `flow_matek` enable** once the Matek is wired. These parameters need a reboot:
  `fc-params apply --reboot` only with the user there, propellers off.

### 5.3 Small open items
- **nit:** the role shows the apply summary (`written`, `backup`, `reboot_required`) only at `-v`. Add a short `debug`.
- **docs (architect): DONE 2026-12-09.** `MAV_SYSID`/`WP_SPD` in the plan N2 and `Track_D_FC.md` (the spec already had
  them); `CONFIGURATION.md` §3 `CONTROL`, §6.2 flags, §6.5 `fc_sysid`, §6.6 `params` endpoint, §6.9 limits and `swarm-fc`,
  §6.10 FC parameters, §7.6–7.7 role knobs, recipes.
- **nit (developer, code comments):** the `fc_sysid` comment in `inventory/group_vars/drones/main.yml:82` and the
  docstring in `app/swarm/mavlink_link.py:9` still say `SYSID_THISMAV`; say `MAV_SYSID` (`SYSID_THISMAV` before 4.7).
- **nit (from the B4 review):** the mavlink_router verify probe doesn't pass `FC_SYSID` (it always uses sysid 1).

## 6. Rules for Track D (full text in `Track_D_FC.md` §6 and `CLAUDE.md`)
- **Never arm.** Reading telemetry is free.
- **Commands that make the FC act** (gripper, mode, motor test, `OBSTACLE_DISTANCE` on an armed FC, velocity in
  `GUIDED`) need the propellers off, confirmed by the user each time.
- **Parameter writes:**
  - disarmed only, with a backup first;
  - only values the user asked for, and every name checked in this FC's dump;
  - an FC reboot only with an explicit flag, the user there, propellers off.
- **Flights** are done by the user. The agents prepare and observe.
- **Every drone run goes under `drone1.lock`.**
  - Never kill another track's run.
  - If drone1 is unreachable: stop, release the lock, check name/ping, post OUTAGE. No power-cycles: only the user restarts the drone.
- **Idempotency:** the second run gives `changed=0`; `make lint`, `make test` and `make verify` (0 FAIL) are clean.
- **Files owned by Track D:**
  - `roles/{fc_params,fc_control,mavlink_router,fc_usb,services}/`, `playbooks/services.yml`;
  - `app/swarm/fc/`, `app/swarm/fcparams/`, `app/swarm/mavlink_link.py`, `app/programs/`;
  - `app/scripts/fc_*.py`, `app/scripts/gripper_test.py`;
  - `inventory/group_vars/drones/fc_params.yml`;
  - their tests.
- **Shared files** (`site.yml`, `group_vars/drones/main.yml`, `host_vars`, `Makefile`, `requirements`): small `# track D: Nn` blocks only.
- **Never edit:** `docs/**`, `README.md`, `CLAUDE.md`, the contracts, Track E/F files.
- **Commit per task, never push.** The architect merges `--ff-only` with the user's OK.

## 7. Review checklist for the architect (any Track D task)
- [ ] The diff stays inside Track D's files plus marked blocks. No hard-coded values in roles. Knobs are `<role>_<knob>` in `defaults/main.yml`.
- [ ] Feature flag, tags and `verify.yml` are present. Check mode changes nothing.
- [ ] Safety:
  - no arm or mode path (and a test proves it);
  - clamps and timeouts are tested with fakes;
  - nothing can lock out SSH.
- [ ] Evidence, verbatim:
  - the setup pair's RECAPs (second run `changed=0`);
  - `make verify` 0 FAIL;
  - the acceptance outputs.
- [ ] The architect re-runs `make lint` and `make test` and checks the drone side read-only.
- [ ] Conventional commits with the trailer. Rebased onto `automate-setup`. Merge only with the user's OK.

## 8. How to start the agents

### 8.1 Architect
`cd /home/akalexsey/AI_Projects/Swarm_Intelligence && claude` (`settings.json` selects `architect`). First message:
"You are the Track D architect. Read `docs/Development_tasks/iteration2/HANDOVER_Track_D.md`, check the snapshot,
report the state, then wait for my instruction."

### 8.2 Developer prompt template (as a `developer` subagent from the architect, or `cd swarm-wt-D && claude --agent developer`)
```
You are the developer on Track D (flight controller) of swarm-pi, iteration 2. Task: <D3 ...>.
Read first (binding, main-tree copies): CLAUDE.md; docs/Development_tasks/iteration2/Track_D_FC.md (below ---);
docs/Development_tasks/iteration2/<task file>; docs/contracts/swarm_bus.md §<n>; docs/Development_tasks/parallel/00_COORDINATION.md.
State: worktree /home/akalexsey/AI_Projects/swarm-wt-D, branch track/D; first `git rebase automate-setup`.
<User confirmed propellers off at <time>.>
Hard limits: nothing arms, changes mode or reboots the FC; drone steps under ONE flock with your own
ANSIBLE_SSH_CONTROL_PATH_DIR; re-read the BOARD tail before each drone stage (STOP = stop); never kill another track's
run; unreachable drone: stop, release the lock, OUTAGE on the board, no power-cycle. Don't edit docs/**, README.md,
CLAUDE.md, contracts, Track E/F files. Never git stash / push / merge; never touch vault.yml. Evidence to
swarm-coord/handover/<task>_<date>/. When the task is done, don't start another.
Finish: conventional commits with trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`; READY + 3 evidence
lines on the board. Final report: commits, evidence per step (RECAPs and verify rows verbatim), deviations, open questions.
```
**Resume variant:** "A previous developer stopped mid-task. Its work is in the worktree (list it). Read it critically,
fix and commit, then continue."

## 9. Open questions and risks
1. The fence semantics (§3.5). Until the rangefinder is in, the real altitude limit is the Pi clamp.
2. The gripper output (§3.6). It blocks the N2b gripper set and N9.
3. 4.7 renames: check every N2b name in the dump.
4. **Contract vs plan:** bus v1 has no mode command, while plan D1/N3 says `follower` may switch to `GUIDED`. Contract
   v1 rules for now (`follower` is only reported). A mode command comes with the later follower logic, as a contract change.
5. `fc_sysid: 1` is the group default. Each real drone needs its own value in `host_vars`; the role asserts uniqueness.
6. The `tools` endpoint (14553) serves one client at a time. Don't run scripts and the verify probe together.
7. A6 (Track A) vs Track D on `roles/mavlink_router/`: coordinate on the board.
8. The indoor position: no GPS and no flow sensor yet, so `fc.local_position.valid` will be false. N3 must publish that
   honestly, and N10 can't fly by velocity until the Matek is in.

## 10. Status pages to keep current
- [../../STATUS_iteration2.md](../../STATUS_iteration2.md) (the N2/N3 rows, open questions);
- `BOARD.md`;
- this file (§4 when the state changes);
- the task file of the running task.

## 11. Timeline of 2026-12-04 (short)
| Time | Event |
|---|---|
| ~12:30 | Track D started ahead of N1 (user). D1 = tool + role, laptop |
| ~14:30 | The first developer hit the usage limit; a new developer finished D1. Lint 0, 559 tests. Code-approved, not merged (the feature flag would write FC params from any track's setup) |
| 15:35 | D2 on drone1: baseline dump. Found ArduCopter 4.7.3 with renamed parameters (`MAV_SYSID`, `WP_SPD`); fixed |
| 15:59 | The user paused Track D. The architect killed the setup run in role `common` (no FC write). First handover |
| ~19:30 | A Codex architect reviewed D2 and found 2 defects (float32 backup precision, source sysid). D2a fixed them (`f4d3c8a`, `9e76a3c`); 812 tests |
| 19:57–20:58 | D2 resumed. A laptop mDNS glitch at 20:09 (one retry). Setup pair 6/0, verify 105/0/0, drift test passed |
| 21:15 | D2 approved on the hardware evidence |
| 21:35 | The user approved the merge. track/B, then track/D, ff-merged after a rebase onto `automate-setup` (with E0). 867 tests |
| 21:50 | The user paused the track. This handover |

## 12. Current task: D3 (N3 part 1, telemetry), stopped at 10:01 on 2026-12-05

**Task file (binding, complete):** [D3_N3_fc_telemetry.md](D3_N3_fc_telemetry.md). It covers the scope, the code, the
Ansible, the tests, the drone acceptance, the hard limits and the finish. The developer prompt used is in §12.4.

### 12.1 State at the stop
> **Correction at 10:12 on 2026-12-05.** The stopped Claude developer hadn't seen the STOP. Before it did, it **committed the laptop phase on `track/D`** (10:07–10:08, no drone contact):
> - `da01e66` swarm.fc package + tests;
> - `f7c3d91` services `env_files`;
> - `14dd422` the fc_control role + wiring;
> - `2dd2ec0` fc_bus_rates.py.
>
> Its last full `make test` gave 1083 passed and 1 failed (the registry test, fixed in `14dd422`); `make lint` 0.
> **The D3 owner is now the Codex agent** (board LOG "Codex, Track D, user: resume"). Its uncommitted review edits
> in `swarm-wt-D` started at 10:09.
> - The snapshot below is **older** than these commits. Use it only if the branch is lost.
> - The drone acceptance (D3 §5) is **not done**.

- The user said "resume" at 09:43. The task file was committed as `658f52b`, and the developer started at 09:50. The
  user stopped it at 10:01 to delegate the track to another agent. A STOP is on the board.
- **Only the laptop phase was reached.** No drone contact, no lock, no Ansible run, no FC traffic. drone1 is unchanged
  from the N2a state (§4.3); `swarm-fc` there is still the iteration 1 stub.
- **Nothing is committed** on `track/D` (still `10e6aef` + rebase). The work is **uncommitted in `swarm-wt-D`**, and it is
  **unverified**: `make lint` and `make test` weren't run on it by the architect. Treat it as a draft.
- **A snapshot of the WIP** (in case the worktree changes or is lost):
  `/home/akalexsey/AI_Projects/swarm-coord/handover/D3_wip_20261205_1001/`
  - `base_sha.txt`, `status.txt`;
  - `tracked.diff` (159 lines);
  - `untracked.tgz` + `untracked_files.txt` (20 new files, about 3,200 lines).

  To restore on a clean `track/D`: `git apply tracked.diff && tar -xzf untracked.tgz`.

### 12.2 What the WIP contains (as listed at 10:01)
| Kind | Files |
|---|---|
| New package (replaces `app/swarm/fc.py`, deleted) | `app/swarm/fc/{__init__,__main__,link,service,settings,telemetry}.py` |
| New script | `app/scripts/fc_bus_rates.py` (rates per topic on the bus, D3 §5.4) |
| New role | `roles/fc_control/{defaults,handlers,meta}/main.yml`, `tasks/{main,verify}.yml`, `templates/fc.env.j2` |
| Shared files (`# track D: N3` blocks, reviewed briefly by the architect: consistent with D3 §3) | `inventory/group_vars/drones/main.yml` (`features.fc_control`, `env_files` on the `swarm-fc` entry, `fc_control_mode`, `fc_max_climb_mps`, `fc_max_yaw_rate_dps`, `fc_control_env_path`, `fc_telemetry_rates_hz`); `site.yml`; `playbooks/services.yml`; `roles/verify/defaults/main.yml`; `roles/app_deploy/defaults/main.yml` (the expected-file list: `swarm/fc.py` → `swarm/fc/__init__.py`, `swarm/fc/service.py`) |
| Track D roles changed | `roles/services/templates/swarm-service.j2` (`EnvironmentFile=-<path>` per `env_files`), `roles/services/tasks/main.yml` |
| Tests | `tests/fake_fc_stream.py`, `tests/test_fc_{telemetry,service,bus,bus_rates,never_send,control_role}.py` |

### 12.3 How to resume D3 (for the next agent)
1. **Make sure the previous developer is stopped:** no new file changes in `swarm-wt-D` for a few minutes, and no
   process with that working directory.
2. In `swarm-wt-D`, run `git status`. It should match `status.txt` in the snapshot. If the worktree is gone or
   different, restore from the snapshot (§12.1).
3. Run `git rebase automate-setup` (commit or set the WIP aside first with a WIP commit; **never `git stash`**). Then
   read the WIP **critically** against D3 §2–§4 and the bus contract §4.1:
   - the topic payloads and units;
   - the `connected` and reconnect logic (the intervals must be requested again);
   - the never-send list;
   - lazy pymavlink;
   - settings defaults equal to the role defaults.
4. Finish the laptop phase: tests green, `make lint` 0, commits in logical pieces (D3 §7).
5. **Drone phase (D3 §5):** in one `flock`, with the evidence in `swarm-coord/handover/D3_<date>/`:
   - check;
   - the setup pair (second run `changed=0`);
   - verify with 0 FAIL;
   - 60 s of rates on the bus;
   - the payload samples;
   - a kill -9 restart;
   - CPU, RSS and journal volume;
   - the other MAVLink clients still OK.

   Keep the drone's **ESP32 connected**: verify and setup query it (§12.5).
6. Post READY on the board. The architect reviews, and merges only with the user's OK. **Don't start D4.**

### 12.4 The developer prompt used for D3 (reuse it)
The essentials:
- the read-first list: `CLAUDE.md`, `Track_D_FC.md`, `D3_N3_fc_telemetry.md`, the bus contract §1–§4.1/§6/§7, this
  handover §2.2/§4.3/§6, and `00_COORDINATION.md`;
- the code to build on: `swarm.bus` (E0: `Publisher`, `CommandServer`, `now_ms`), `swarm.runtime`, `mavlink_link`
  (`connect(component=, source_system=)`), the `fcparams` patterns, and the `services`/`fc_params`/`wifi_guard` roles;
- **Hard limits:**
  - `swarm-fc` sends only HEARTBEAT, `SET_MESSAGE_INTERVAL` and `REQUEST_MESSAGE` (a test proves it);
  - the user does the FC replug;
  - re-read the board before each drone stage;
  - don't edit `docs/**` or Track E/F files (`swarm.bus` is Track E's: a `Q:` on the board instead);
  - `# track D: N3` blocks in shared files;
  - no stash, push or merge; no vault;
  - don't start D4.
- **The final report covers:**
  - the commits and files;
  - test counts;
  - §5 evidence verbatim (RECAPs, verify rows, rates table, samples, CPU/RSS, kill -9 lines);
  - the never-send test names;
  - deviations;
  - D4 questions (how 4.7.3 takes GUIDED velocity setpoints: message, frame, type mask).

### 12.5 Facts and notes for D3
- **Keep the drone's ESP32 connected.** `make verify` has esp32 rows ("esp32ctl info answers", "firmware matches the
  recorded hash"), and the esp32 role queries it during setup. Without it, D3's "0 FAIL" and "`changed=0`" evidence
  would be polluted.
- **Expected indoors:**
  - `fc.local_position.valid=false` (no GPS, no flow);
  - no `fc.lidar_altitude` and no `fc.flow` (no Matek);
  - `fc.gps` may be absent.
- **The FC sends almost nothing by default** (72 messages in 60 s). Without working `SET_MESSAGE_INTERVAL` requests,
  every topic stays empty.
- **`SET_MESSAGE_INTERVAL` is per link** on ArduPilot. All Pi clients share the USB link through mavlink-router, so they
  all see the higher rates. That's expected.
- **The laptop venv has no pymavlink.** Tests use fakes; pymavlink is imported lazily, only on the drone.
- `fc_control_env_path` lives in `group_vars`, not in the role defaults, because the services entry references it.
  `EnvironmentFile=-…` keeps a missing `fc.env` non-fatal.
