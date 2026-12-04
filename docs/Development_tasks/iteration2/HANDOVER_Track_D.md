# Handover: Track D (flight controller, milestones N2 → N3 → N5 → N9 → N10)

Written by the Track D architect on **2026-12-04 at 16:05 CET**, when the user asked to stop development. A new LLM
session, as architect or developer, can pick up Track D from this file alone. Everything else is linked from here.

**Latest update:** the review findings in §11 are fixed and locally code-approved at `9e76a3c`; see §12.
D2 hardware acceptance and merging still await the user's go-ahead.

> **Check first that the snapshot below is still current.** The D2 developer agent was running when this file was
> written. The architect killed its drone script and posted a STOP on the board, but the agent itself may have kept
> going for a while. Run these and compare the output with §4:
> ```
> git -C /home/akalexsey/AI_Projects/swarm-wt-D log --oneline track/B..track/D     # expected top: a3aff8a
> git -C /home/akalexsey/AI_Projects/swarm-wt-D status --short                     # expected: empty
> fuser -v /home/akalexsey/AI_Projects/swarm-coord/drone1.lock                     # no process from swarm-wt-D
> tail -5 /home/akalexsey/AI_Projects/swarm-coord/BOARD.md
> ```

---

## 1. What the project is (30 seconds)
- **swarm-pi** provisions a Raspberry Pi Zero 2W companion computer on each of 5 drones with Ansible.
  - Each Pi has an ESP32 on the UART (the ESP-NOW mesh), a ToF array on I2C, and an ArduPilot flight controller (FC) on USB.
  - The Pi runs the swarm software as systemd services.
- Iteration 1 (provisioning, services, verify) is almost done. **Iteration 2** integrates the systems:
  - services own the hardware;
  - a client API (`swarm.api`, namespaces `drone.fc`, `drone.tof`, `drone.esp32`);
  - a first velocity program, flown indoors.
- **Track D owns everything on the FC side** of iteration 2:
  - **N2** ArduPilot parameter management;
  - **N3** the real `swarm-fc` service with its safety layer and control mode;
  - **N5** collision avoidance (`OBSTACLE_DISTANCE`);
  - **N9** the gripper;
  - **N10** the first velocity program.
- The FC is a **GEPRC Taker H743** running **ArduCopter 4.7.3**. It's on USB `1209:5741` → `/dev/fc` → `ttyACM0`
  (dwc2 host driver). The Pi reaches it only through **mavlink-router v4**, which has UDP servers on 127.0.0.1 only:
  - 14551 `swarm`;
  - 14552 `guard`;
  - 14553 `tools`;
  - 14554 `params` (new, Track D; not yet on the drone).

## 2. Where everything is

### 2.1 Repos, worktrees, folders
| What | Path | Branch / notes |
|---|---|---|
| Main tree (architect: docs only, merges) | `/home/akalexsey/AI_Projects/Swarm_Intelligence` | `automate-setup` (top `3d2fdef` at writing). Never push |
| **Track D worktree** (developer) | `/home/akalexsey/AI_Projects/swarm-wt-D` | `track/D` at **`a3aff8a`**, based on `track/B` `346fa52` |
| Track B worktree (iteration 1, M7 + B4) | `/home/akalexsey/AI_Projects/swarm-wt-B` | `track/B` at `346fa52`. B4 developer was resumed by the user at about 15:30 |
| Track A worktree (iteration 1, A6 queued) | `/home/akalexsey/AI_Projects/swarm-wt-A` | `track/A` at `aa92884` |
| ESP32 firmware (Track F, suspended) | `/home/akalexsey/AI_Projects/swarm-esp32-fw` | `main`. See `HANDOVER_Track_F.md` |
| Coordination board (append-only log) | `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md` | READY / REVIEW / APPROVED / STOP / OUTAGE / LOG / Q lines |
| Drone lock | `/home/akalexsey/AI_Projects/swarm-coord/drone1.lock` | `flock -w 3600 <lock> <cmd>` around every drone run |
| **D2 evidence saved at the stop** | `/home/akalexsey/AI_Projects/swarm-coord/handover/D2_20261204_1600/` | The baseline parameter dump, the second dump, logs (see §4.3) |
| Parameter backups on the laptop | `<repo>/backups/fc_params/<host>/` | gitignored (`# track D: N2` block in `.gitignore`) |
| Vault (never commit, print or decrypt) | `inventory/group_vars/drones/vault.yml` | Untracked. Copy from the main tree into a worktree if it's missing. `make` passes `~/.config/swarm-pi/vault-pass` |

The test drone is **drone1**: `drone1.local`, user `akalexsey`, key auth. sudo needs the vault password, so anything
privileged goes through Ansible. drone2 is commented out of the inventory (not built).

### 2.2 Agentic configuration of the project (`.claude/` in the main tree)
- **`.claude/settings.json`**:
  - `"agent": "architect"`: a plain `claude` in the main tree starts as the architect.
  - Allowed: `make`, `ansible*`, `yamllint`, `ssh drone1.local`, `git status/diff/log/add/commit`.
  - Ask: `git push`, any other `ssh`.
  - Deny: `rm -rf /*`, `.env`, `*.key`.
- **`.claude/agents/architect.md`** (model `claude-opus-5-5`, effort high):
  - plans, delegates to `developer`, reviews, owns the docs;
  - may edit only the spec, `CLAUDE.md`, `docs/**`, `README.md`;
  - read-only on the drone.
  - Skills: `ansible-ops`, `gpio-config`, `git-workflow-and-versioning`, `requesting-code-review`, plus
    `verification-before-completion` and `systematic-debugging` by instruction.
- **`.claude/agents/developer.md`** (model `claude-sonnet-5-5`, effort high):
  - implements and runs on drone1;
  - idempotency, verify, commit per task, never push.
  - Skills: `ansible-ops`, `gpio-config`, `python-testing`, `systematic-debugging`, `verification-before-completion`,
    `git-workflow-and-versioning`.
- **`.claude/skills/`**: `ansible-ops`, `git-workflow-and-versioning`, `gpio-config`, `python-packaging`,
  `python-testing`, `requesting-code-review`, `systematic-debugging`, `verification-before-completion`, `wdio-testing` (unused).
- **`CLAUDE.md`**: the non-negotiable rules.
  - Idempotency: the second run gives `changed=0`.
  - Hardware evidence is required.
  - Never lock out SSH.
  - Propellers off for anything that can arm.
  - Commit per task, never push.
- **Working pattern this session:** the architect (main tree) writes a task file `docs/Development_tasks/iteration2/D<n>_*.md`,
  commits it on `automate-setup`, and starts a `developer` subagent with a short prompt that points at the task file
  (template in §6.2). The developer works only in `swarm-wt-D` and posts READY on the board. The architect reviews,
  re-runs lint and test itself, and merges with `--ff-only`.
- **Usage limits:** two agents this session stopped on the 5-hour usage limit. Keep tasks small, make the developer
  commit after each logical piece, and when resuming, start a *new* developer that inherits the worktree (§6.2 has
  the resume variant).

### 2.3 Binding documents (read in this order)
1. `CLAUDE.md`.
2. `docs/Development_tasks/02_Iteration2_plan.md`: the **binding** iteration 2 plan. Decisions D1–D9 are in §2, and
   N2/N3/N5/N9/N10 with their acceptance are in §4.
3. `docs/Development_tasks/iteration2/Track_D_FC.md`: Track D's context file (files owned, safety, finish flow).
4. The task files:
   - `docs/Development_tasks/iteration2/D1_N2a_fc_params.md` (tool + role, laptop; **done, code-approved**);
   - `docs/Development_tasks/iteration2/D2_N2a_fc_params_drone.md` (drone runs; **stopped at step 5**).
5. `docs/Development_tasks/parallel/00_COORDINATION.md`: the lock, the board, the merge flow, escalation.
6. The contracts:
   - `docs/contracts/swarm_bus.md` (bus v1, **draft**, revised 06d7e34);
   - `docs/architecture/PORTS_AND_IDS.md` (ports, MAVLink component ids: 191 swarm-fc, 192 wifi-guard, 193 tools, 194 fc-params).
7. The iteration 1 spec, `docs/Development_tasks/01_Ansible_automation.md`: §1.3.9 (Pi = onboard computer, never GCS),
   §4.5, §4.6, §7, §10 (extensibility contract), §12. Also `docs/ADDING_A_ROLE.md` and `docs/CONFIGURATION.md`.
8. The status pages: `docs/STATUS_iteration2.md` (live) and `docs/STATUS.md` (iteration 1 handover).

## 3. Standing instructions from the user (this session)
1. **N1 (the contracts) is written by another agent. Track D does not develop or edit N1.** The user says when it's
   finished and approved. Until then, do only work that the contract doesn't block.
2. **When a task finishes, don't start the next one.** Report and wait for the user's approval. Merges count as a next step.
3. **Matek 3901-L0X** (optical flow + rangefinder) is **not installed**. It comes later, possibly in stages. A
   placeholder parameter set is fine, and one now exists (`flow_matek`, defined, not enabled).
4. **Propellers:** the user confirmed "propellers off" on 2026-12-04 for D2. **Re-confirm in a new session** before
   any drone step that writes FC parameters, and always before anything that can arm or move a servo or motor.
5. **drone1 priority** (another architect session, 15:38, user decision): **B4 (Track B, M7 stage 2) first**, until
   it posts READY. Track D takes the lock after that.
6. **Altitude fence: answer only partly given.** The user said: enforce it, "keep the given altitude", "reduce it to
   50 cm", and when taking off below the minimum, climb to the minimum smoothly. **Still open:**
   - is 50 cm the ceiling (instead of 1.5 m) or a floor?
   - do they accept `FENCE_ENABLE=0` until the rangefinder is in?

   Facts already given to the user:
   - an ArduPilot fence triggers an action (Land, RTL or Brake). It never climbs *to* an altitude;
   - the smooth climb and "keep altitude" belong in the Pi program: clamp plus a `fc_max_climb_mps` of about 0.2 m/s;
   - `AVOID_ENABLE` with the fence bit gives a soft ceiling;
   - with baro-only height indoors (no rangefinder), a 50 cm limit will trip by mistake.
7. **Gripper servo output** (which `SERVOx`): asked, still **unanswered**.

## 4. State at 16:05 on 2026-12-04

### 4.1 Commits on `track/D` (`git log --oneline track/B..track/D`; nothing pushed or merged)
```
a3aff8a fix(fc_params): ArduCopter 4.7.3 names (MAV_SYSID, WP_SPD in m/s) and the flow_matek set (defined, not enabled)
91103ff feat(fcparams): MAV_SYSID, the 4.7 name of the vehicle id parameter (found in the drone1 dump)
f8ecc9a fix(fc_params): params port from the router endpoints, no fc_sysid fallback, fc_sysid unique per play (D1 review)
8ff5736 feat(fc_params): wire the role into site.yml and verify_roles, add the role tests (N2a)
a311a43 feat(fc_params): role - wanted values from the inventory, check-mode diff, verified apply, backups, verify rows (N2a)
72f02fe chore(inventory): params endpoint 14554, fc_max_* limits and the first fc_params sets (N2a)
407c55d feat(fcparams): fc-params tool - dump/get/set/diff/apply of ArduPilot parameters (N2a)
```
- The last five commits are D1 (reviewed by the architect as `accba58`…, then replayed onto `track/B` with
  `git rebase --onto track/B automate-setup track/D`).
- `f8ecc9a` holds the three D1 review fixes.
- `91103ff` and `a3aff8a` come from D2 steps 2–3. **They aren't reviewed yet.**

**What exists:**
- **Tool `fc-params`** (`app/swarm/fcparams/`, `python -m swarm.fcparams`, wrapper `/usr/local/bin/fc-params`):
  - commands `dump | get | set | diff | apply [--reboot]` and `--json`;
  - exit codes 0 ok/in sync, 3 diff, 2 error/unreachable, 4 refused;
  - MAVLink component 194, sysid `FC_SYSID`, onboard-computer heartbeat (through B4's `mavlink_link.connect(component=…)`).
  - Safety:
    - a fresh autopilot heartbeat and the armed bit clear, checked right before every `PARAM_SET`;
    - unknown names refuse the whole apply;
    - a backup before every write (newest N kept);
    - every write is read back twice (the echo and an explicit read);
    - comparison by `param_type`, float32-exact;
    - `reboot_required` is reported;
    - a reboot happens only with `--reboot`, which the role never passes;
    - there is no code path to arm, set a mode or override RC (tests check this).
- **Role `fc_params`**, gated by `features.fc_params: true` (group_vars), tag `fc_params`, in `site.yml` after
  `app_deploy`:
  - the wanted values = the enabled sets → `fc_params_host` → `MAV_SYSID` from `fc_sysid`;
  - renders `/etc/swarm/fc_params.json`;
  - `diff` runs read-only, also in `--check`;
  - `apply` runs only on a non-empty diff, never in check mode;
  - an unreachable FC gives a warning (or fails with `fc_params_require_fc: true`); an armed FC fails the run;
  - backups are fetched to `backups/fc_params/<host>/`;
  - `verify.yml` has 4 rows (files, FC reachable, drift, backup), registered in `roles/verify/defaults/main.yml`;
  - the port is derived from the `params` entry of `mavlink_router_endpoints`;
  - `fc_sysid` must be defined and unique across the play hosts.
- **Inventory** (`# track D: N2` blocks):
  - `features.fc_params: true`;
  - the `params` endpoint on 14554;
  - `fc_max_speed_mps: 0.5` and `fc_max_alt_m: 1.5` (the single source for the FC sets and N3's clamps);
  - `inventory/group_vars/drones/fc_params.yml` with the sets `base` (empty; `MAV_SYSID` is added by the role),
    `limits_indoor` (`FENCE_ALT_MAX: fc_max_alt_m`, `WP_SPD: fc_max_speed_mps`) and `flow_matek` (not enabled;
    `fc_params_matek_serial: null`; enabling it while that is null fails);
  - `fc_params_enabled_sets: [base, limits_indoor]`.
- **Why it isn't merged:** `features.fc_params: true` would make *every* track's `make setup` write FC parameters.
  Merge only after D2 is approved.

### 4.2 Verified numbers
- Laptop, at the D2 stop (developer logs, saved): `make lint` 0 failures (198 files); `make test` **763 passed,
  1 skipped**. The skip is `tests/test_mavlink_link.py:79`, because pymavlink isn't in the laptop venv; that's expected.
- The architect's own re-run at D1 (`accba58`): lint 0, 559 passed.
- **drone1 facts (D2 step 1, 15:35, read-only):**
  - FC heartbeat sysid 1 compid 1, type 2 (quad), autopilot 3 (ArduPilot), disarmed;
  - `AUTOPILOT_VERSION` 4.7.3 (`0x040703ff`);
  - **1197 parameters, a dump takes 9.2 s** (through `tools` 14553).
- **ArduCopter 4.7.3 renamed two parameters that iteration 2 planned to use:**
  - `SYSID_THISMAV` → **`MAV_SYSID`**;
  - `WPNAV_SPEED` (cm/s) → **`WP_SPD` (m/s)**. `WPNAV_SPEED` isn't in the dump.
  - **Every N2b name (`AVOID_*`, `PRX1_TYPE`, `GRIP_*`, `EK3_SRC*`, `SERVOx_FUNCTION`) must be checked against the
    baseline dump.** The plan's names are from ArduCopter 4.5/4.6.
- **Current FC values vs wanted** (D2 step 4b diff, read-only): `FENCE_ALT_MAX` 100 → 1.5, `WP_SPD` 10 → 0.5,
  `MAV_SYSID` 1 = 1. `reboot_required: []`.

### 4.3 What happened on drone1 (D2)
| Step | Result |
|---|---|
| 1 `make deploy` + read-only baseline | Done 15:35. deploy RECAP `ok=6 changed=3 failed=0`. Baseline `baseline-20261204T143516Z.param` (1197 lines) |
| 2 names/units | Done → commits `91103ff`, `a3aff8a` (`MAV_SYSID`, `WP_SPD` m/s). The name/unit table is in those commits' comments (`fc_params.yml`) |
| 3 Matek placeholder | Done (`flow_matek` set: `SERIAL{matek}_PROTOCOL: 32`, `SERIAL{matek}_BAUD: 115`, `FLOW_TYPE: 7`, `RNGFND1_TYPE: 32`; reboot needed for these, never done) |
| 4a `make check` | rc 0, RECAP `ok=278 changed=11 failed=0 skipped=65`. The role couldn't compare yet (no wrapper on the drone before the first real run; the role prints a NOTE, as designed) |
| 4b read-only `diff` through 14553 | rc 3, 2 differences (see §4.2) |
| 4c second dump vs baseline | **Differs only in `STAT_RUNTIME`** (a counter that changes on its own). The D2 acceptance "identical" was too strict; it's fixed in D2 now (ignore `STAT_*`) |
| 5 setup pair | **Not done.** Run 1 started 15:59 and was **killed by the architect at 15:59 in role `common`** (user's stop): no FC write, no router change, no fc_params install |
| 6–8 | Not done |

- **FC parameters: unchanged.** Nothing was ever written.
- The app code on the drone may be Track D's (step 1 deploy) or Track B's, depending on whichever deploy ran last. The next `make setup` from `track/D` fixes it.
- Saved evidence in `/home/akalexsey/AI_Projects/swarm-coord/handover/D2_20261204_1600/`:
  - `baseline-20261204T143516Z.param`, `dump2.param`;
  - `step1.sh`/`step1.log`, `stageA.sh`/`stageA.log`;
  - `check.log`, `setup1.log` (the killed run);
  - `test2.log`, `lint2.log`;
  - `fwver.py`, `baseline.txt`.

### 4.3a Extra facts from the D2 developer's final report (16:10, agent stopped, ACK on the board)
- **FC serial ports in use:**
  - SERIAL0 and SERIAL2: protocol 2 (MAVLink2);
  - SERIAL1: 42 (DisplayPort);
  - SERIAL4: 5 (GPS);
  - SERIAL8: 16 (ESC telemetry).
- **SERIAL3, SERIAL6 and SERIAL7 are free (-1).** These are the Matek candidates; the user chooses. `FLOW_TYPE` and
  `RNGFND1_TYPE` exist in this build, so optical flow is compiled in.
- `MAV_GCS_SYSID` = 255 (the 4.7 name of `SYSID_MYGCS`). `WP_SPD` has a range of 0.10–20 m/s. Related 4.7 names:
  `WP_SPD_UP` 2.5, `WP_SPD_DN` 1.5, `LOIT_SPEED_MS` 12.5.
- **Units checked against the ArduPilot source at tag `Copter-4.7.3`.** `flow_matek` uses a `{matek}` token in its
  keys, because ansible-core 2.22 doesn't template dict keys. The role replaces it with `fc_params_matek_serial`, which
  must be 1..9.
- **`make check` can't show the fc_params diff before the first real setup.** The wrapper isn't installed yet, and the
  role prints a NOTE. Accept the NOTE as the step 4 evidence on a fresh drone, or run `make setup` with
  `--tags fc_params` first. From the second check on, the diff appears. `make check` takes about 9 min on the Zero 2W.
- **Should-fix candidate:** the role doesn't print the apply JSON (`written`, `backup`, `reboot_required`) unless the
  run is `-v`. Add a short summary `debug` after the apply.
- `make setup` puts `wifi_guard_mode` back to the inventory value `off`. Track B's `monitor` test runs set it at
  runtime, so coordinate setup runs with B.
- Comments that still say `SYSID_THISMAV` (Track B files: the `fc_sysid` comment in `group_vars/drones/main.yml`,
  `mavlink_link.py`) and the docs (plan N2, spec, `Track_D_FC.md`, `PORTS_AND_IDS.md`) should say `MAV_SYSID` on 4.7.
  This is a docs task for the architect, and a note for B.

### 4.4 Other tracks (as far as they touch Track D)
| Track | State at 16:05 | Effect on D |
|---|---|---|
| B (B4 + M7 stage 2) | Running (user resumed it). `346fa52` code-reviewed by the architect: OK, nit: the mavlink_router verify probe doesn't pass `FC_SYSID`. No READY yet | D is based on `346fa52`. **Track B must not rewrite `346fa52`** (only new commits on top). Merge order **B, then D** |
| N1 contracts | Draft, waiting for the user's approval. Revised 06d7e34: `ts_ms` (int, monotonic ms); `fc.rangefinder` → `fc.lidar_altitude`; `fc.esc` removed; **`set_mode` removed from v1** (the pilot switches modes; `control_mode` stays configurable) | Blocks N3 (and E0, which N3 needs). **The plan's N3 bullet "SET_MODE only in follower" conflicts with contract v1.** The architect raises it with the user when N3 is planned |
| E (E0, N4, N8, N7) | Not started (waits for N1) | N3 needs E0. N5 needs N4. N9/N10 need N8 |
| F (N6 firmware) | Suspended 15:55 | None |
| A (A6 router backoff) | Queued | Touches `roles/mavlink_router/` (Track D owns that role in iteration 2; A6 is the iteration 1 leftover). Expect a small rebase conflict in the router defaults |

## 5. Next steps, in order (only after the user says to continue)
1. **Check the snapshot** (the commands at the top). If the D2 agent committed more after 16:00, review that too.
2. **Gates for D2 steps 5–8:**
   - B4 has posted READY, or the user releases the drone;
   - `drone1.lock` is free;
   - the user **re-confirms propellers off** and the FC is on battery and USB.
3. **Resume D2 from step 4** (the task file is up to date: the step 4c `STAT_*` fix and the step 7 name `WP_SPD`).
   - Rebase `track/D` only if `track/B` gained commits: `git rebase track/B` from `swarm-wt-D`. track/D is already on
     top of `346fa52`.
   - Steps 4–7 go under **one** lock:
     - `make check`, then the second dump compared with the baseline, ignoring `STAT_*`;
     - the setup pair (expect run 1: the router restart for 14554, the role install and an apply of `FENCE_ALT_MAX`
       and `WP_SPD`; run 2: `changed=0`);
     - `make verify` with 0 FAIL;
     - the drift test: `fc-params set WP_SPD 0.6`, verify FAILs naming it, `make setup` restores it, verify PASSes.
4. **The architect reviews D2:**
   - `91103ff` and `a3aff8a`, plus the evidence;
   - the checklist in §8;
   - re-run lint and test.
5. **Merge** (needs the user's approval, rule §3.2):
   1. rebase `track/B` onto `automate-setup` (only docs differ), then `--ff-only` merge B;
   2. `git rebase --onto automate-setup 346fa52 track/D` (or onto B's rebased tip), then `--ff-only` merge D;
   3. update `docs/STATUS_iteration2.md` (N2a done) and post APPROVED on the board.
6. **N2b** (needs user answers): the fence semantics (§3.6), the gripper output (§3.7), and later the Matek SERIALx.
   - Then sets for fence enable/type/action, `AVOID_*` with `PRX1_TYPE=2`, `GRIP_*` + `SERVOx_FUNCTION=28`, and the
     EKF3 flow sources. Check every name in the 4.7.3 dump first.
   - A reboot only with `--reboot`, with the user there, propellers off.
   - Also update plan D5 (altitude) once the user has decided.
7. **N3** (`swarm-fc` real service + `fc_control` role + `swarm-control` CLI + `make services CONTROL=`): only after
   N1 is approved and E0 is done. Resolve the `set_mode` conflict with the user first.
   - Then come N5 (needs N4), N9 (needs N8) and N10 (needs N3, N5, N8).

## 6. How to start the agents

### 6.1 Architect
`cd /home/akalexsey/AI_Projects/Swarm_Intelligence && claude` (`settings.json` selects `architect`). Give it this
file plus: "You are the Track D architect. Read `HANDOVER_Track_D.md`, check the snapshot, then wait for my instruction."

### 6.2 Developer prompt template (what worked this session)
Start it as a `developer` subagent from the architect session, or run `cd swarm-wt-D && claude --agent developer`.
Keep the prompt short and point at files:
```
You are the developer on Track D (flight controller) of swarm-pi, iteration 2. Task: <D2 steps 4-8 | ...>.
Read first (binding): CLAUDE.md; docs/Development_tasks/iteration2/Track_D_FC.md (below ---);
docs/Development_tasks/iteration2/<task file> (your task: gates, steps, acceptance); D1_N2a_fc_params.md (rules still hold);
docs/Development_tasks/parallel/00_COORDINATION.md. Read the main-tree copies of docs.
State: worktree /home/akalexsey/AI_Projects/swarm-wt-D, branch track/D at <sha>. User confirmed propellers off at <time>.
Hard limits: nothing arms, changes mode or reboots the FC; no --reboot; no writes outside the enabled sets except the
drift test; no FENCE_ENABLE/TYPE/ACTION; drone steps under ONE flock with your own ANSIBLE_SSH_CONTROL_PATH_DIR;
never kill another track's run; if drone1 is unreachable: stop, release the lock, OUTAGE on the board, no power-cycle.
Don't edit Track B files, docs/**, README.md, CLAUDE.md. Never git stash / push / merge; never touch vault.yml.
Finish: conventional commits with trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`;
READY line + 3 evidence lines on the board. Final report: the commits, the evidence per step (PLAY RECAPs and verify
rows verbatim), deviations, open questions.
```
**Resume variant:** add "A previous developer stopped mid-task. Its work is in the worktree (list it). Read it
critically, don't trust it blindly, fix and commit, then continue."

## 7. Rules for Track D (summary; full text in `Track_D_FC.md` §6 and the task files)
- **Never arm.** Reading telemetry is free. Commands that make the FC act (gripper, mode, motor test,
  `OBSTACLE_DISTANCE` on an armed FC, velocity in `GUIDED`) need the propellers off, confirmed by the user each time.
- Parameter writes:
  - disarmed only, with a backup first;
  - only values the user asked for (the enabled sets);
  - every name checked against this FC's dump;
  - an FC reboot only with an explicit flag, the user there, propellers off.
- **Flights** are done by the user. The agents prepare and observe.
- Every drone run goes under `drone1.lock`. Never kill another track's run. If drone1 is unreachable: stop, release
  the lock, `getent hosts drone1.local; ping -c3 drone1.local`, post OUTAGE. No power-cycles: only the user restarts the drone.
- Idempotency: the setup pair's second run gives `changed=0`. `make lint`, `make test` and `make verify` (0 FAIL) are clean.
- Files owned by Track D:
  - `roles/{fc_params,fc_control,mavlink_router,fc_usb,services}/`, `playbooks/services.yml`;
  - `app/swarm/fc/`, `app/swarm/fcparams/`, `app/swarm/mavlink_link.py` (after B4 merges), `app/programs/`;
  - `app/scripts/fc_*.py`, `app/scripts/gripper_test.py`;
  - `inventory/group_vars/drones/fc_params.yml`;
  - their tests.
- Shared files take small `# track D: Nn` blocks only. Never edit `docs/**`, `README.md`, `CLAUDE.md`, the contracts,
  or Track E/F files.
- Commit per task, never push. The architect merges with `--ff-only`.

## 8. Review checklist for the architect (D2)
- [ ] `91103ff`, `a3aff8a`:
  - `MAV_SYSID` handled everywhere `SYSID_THISMAV` was (tool special case, role, tests, reboot pattern list);
  - `WP_SPD` derived from `fc_max_speed_mps` without a literal;
  - `flow_matek` is not in `fc_params_enabled_sets`, and enabling it with a null serial fails (with a test).
- [ ] Step 4: check mode wrote nothing (the second dump equals the baseline apart from `STAT_*`).
- [ ] Step 5:
  - run 1 applied only `FENCE_ALT_MAX` and `WP_SPD` (the apply JSON `written` list), with a backup before it, and the
    backup fetched to the laptop;
  - run 2 gives **`changed=0`**, verbatim RECAP.
- [ ] mavlink-router has the `params` endpoint on 127.0.0.1:14554 only, and `TcpServerPort=0` is unchanged.
- [ ] Step 6: verify 0 FAIL, the fc_params rows PASS.
- [ ] Step 7: verify FAIL names `WP_SPD`, setup restores it, verify PASS. `fc-params set` made a backup.
- [ ] No `--reboot`, no `FENCE_ENABLE`/`FENCE_TYPE`/`FENCE_ACTION`, no `flow_matek` write anywhere in the logs.
- [ ] `make lint` 0, `make test` green (re-run by the architect), and `git log` trailers.

## 9. Open questions and known risks
1. **Fence semantics** (§3.6) and the baro-only height indoors: the real limit stays the Pi clamp until the rangefinder is in.
2. **Gripper servo output** (§3.7) is unanswered. It blocks the N2b gripper set and N9.
3. **4.7 renames:** every planned N2b name must be checked against the 4.7.3 dump (see §4.2).
4. `FENCE_ALT_MAX`: the docs give a range of 10–1000 m. A `PARAM_SET` isn't range-checked, so 1.5 should read back.
   Confirm it in step 5 from the read-back.
5. `WP_SPD` 0.5 m/s: check the 4.7.3 metadata minimum; the read-back shows it if it's clamped.
6. **Contract vs plan:** bus v1 removed `set_mode`, but plan D1/N3 lets `follower` switch to `GUIDED`. Resolve this
   with the user before N3.
7. `fc_sysid: 1` is the group default (B4). Each real drone needs its own `fc_sysid` in `host_vars`, and the role
   asserts uniqueness across the play.
8. The `tools` endpoint (14553) serves only one client at a time. The D2 step 1 dump used it because 14554 didn't
   exist yet; don't run the verify probe at the same time.
9. A6 (Track A) and Track D both touch `roles/mavlink_router/`. Coordinate the order on the board.
10. Agent usage limits (§2.2): keep each developer task to one logical step and commit often.

## 10. Status pages to keep current
- `docs/STATUS_iteration2.md` (the N2 row, open questions);
- `BOARD.md` (READY/REVIEW/APPROVED/STOP lines);
- this file (update §4 when the state changes);
- `D2_N2a_fc_params_drone.md` (task text).

## 11. Architect review after handover (2026-12-04)

**Verdict: changes required before resuming FC writes or approving a merge.** Review only; no implementation changes,
drone contact, parameter writes, reboots, rebases or merges were performed. The user confirmed that drone1 is online,
the FC has independent power, and the ESC/motors (without propellers) and ELRS receiver are connected.

### Current snapshot and scope

- Main tree `automate-setup` was `662d888`; `track/D` remains clean at `a3aff8a`, based on `track/B` `346fa52`.
- The board now records **N1 approved** and **B4 READY and reviewed**; B4's merge remains pending.
- Primary review: `f8ecc9a..a3aff8a` (`91103ff`, `a3aff8a`), with inspection of the surrounding D1 safety and integration
  code. An independent architect reviewer used GPT-6.1 Sol with high reasoning effort.
- The new commits consistently handle `MAV_SYSID` in ordering, readback and reboot patterns. `WP_SPD` derives directly
  from `fc_max_speed_mps`. `flow_matek` is disabled, with serial validation when enabled. No additional regression was
  substantiated in these two commits. The findings below are existing D1 defects.

### Findings

1. **Blocker for further parameter writes: lossy backups.** `app/swarm/fcparams/values.py:112` expands scientific notation
   with `format(..., "f")`, which defaults to six decimal places. A local reproduction through `engine.format_dump()`
   and `engine.parse_wanted()` showed float32 `1e-7` saved as `0` and restored as zero; `1.234567e-5` was saved as
   `0.000012`. Backups cannot reliably restore the FC's original parameters. `json_value()` also uses this formatter,
   so JSON evidence can misreport the values. Preserve a representation that round-trips every finite float32 and add
   regression coverage for small values in dumps, backups and JSON reports. Take a new baseline after the fix; the old
   dumps cannot establish the exact values of any parameters affected by this formatting.
2. **Should-fix before merge: transmitted and resolved identities can disagree.** `app/swarm/fcparams/link.py:32`
   passes the host/port/component but not `Settings.sysid` into the connection factory. The shared helper independently
   reads process `FC_SYSID`. A local mock reproduced target sysid 3 (`--sysid 3`) with transmitted source sysid 1
   (`FC_SYSID=1`). Direct module invocation using a non-default id from `drone.env` has the same gap. After an id write,
   `client.py:247` updates the target but leaves the connection's transmitted source unchanged. Keep the resolved
   target and onboard-computer source identity consistent, including after a vehicle-id change, and test the real
   factory boundary rather than replacing `open_link()` throughout the test.
3. **Minor, already noted in §4.3a:** normal Ansible output hides a successful apply's JSON. A short summary of
   `written`, `backup` and `reboot_required` would make D2 evidence visible without `-v`.

### Evidence and remaining gates

- Saved baseline and second dump both contain 1197 parameters. Direct comparison found only
  `STAT_RUNTIME: 20569 -> 21964`; no non-`STAT_*` difference. This supports the earlier read-only check but is subject to
  the backup precision defect above.
- Saved step-1 output confirms ArduCopter 4.7.3, sysid 1/compid 1, disarmed, with a 9.215 s dump. The enabled names and
  the `flow_matek` names for SERIAL3 are present in the saved baseline.
- Fresh local checks at `a3aff8a`: `make lint` **0 failures, 0 lint warnings, 198 files**; `make test` **763 passed,
  1 skipped in 154.85 s**. The skip is `tests/test_mavlink_link.py:79` because laptop `pymavlink` is absent.
  `site.yml` and `playbooks/verify.yml` both passed `--syntax-check` with a synthetic inventory (no drone contact).
  `git diff --check track/B..track/D` passed. Logs are saved in
  `/home/akalexsey/AI_Projects/swarm-coord/handover/D2_review_20261204/`.
  The initial sandbox run could not use required local IPC sockets or the default Ansible temporary directory;
  the successful run used Ansible temporary paths in `/tmp` and permission to use local IPC sockets.
- D2 steps 5–8 are still unperformed: parameter apply/readback, fetched backup, the second setup with `changed=0`,
  verify and drift/recovery evidence remain required. No milestone or hardware acceptance is approved by this review.
- Not judged here: live firmware enforcement or reboot behavior, N2b fence semantics, the actual Matek UART and gripper
  output. These remain their existing hardware or user-decision gates.
- **Next action:** report this review and wait for the user to authorize the developer fixes. Do not start a new task
  or merge automatically (standing instruction §3.2).

## 12. D2a review fixes complete, local code approved (2026-12-04)

The user authorized the fixes after §11. Task: [D2a_fc_params_review_fixes.md](D2a_fc_params_review_fixes.md).
Developer GPT-6.1 Sol at medium effort; independent architect reviewer GPT-6.1 Sol at high effort.

- **`f4d3c8a`** preserves exact float32 values in dumps, backups and JSON reports. Decimal expansion no longer rounds
  small values to zero. Signed zero is preserved, and overflowing intermediate candidates near the largest finite
  float32 are skipped while searching for an exact decimal.
- **`9e76a3c`** passes the resolved source id through the real connection factory. An additive `source_system` argument
  to `mavlink_link.connect()` preserves environment-based behavior for existing callers. After either vehicle-id
  parameter changes, both `conn.source_system` and the packet encoder's `conn.mav.srcSystem` follow the new id before
  explicit readback. Invalid vehicle ids are refused during planning, before any backup or parameter write, including
  mixed applies with other valid changes.
- Regressions demonstrated red/green: **22** float failures, **4** identity-boundary failures (with 2 passing controls),
  and **16** invalid-id preflight failures before their respective fixes. Final focused checks: **232 passed, 1 skipped**.
- Developer full run: **812 passed, 1 skipped in 165.19 s**. Architect independent full rerun: **812 passed, 1 skipped
  in 163.67 s**. Both lint runs passed with **0 failures, 0 lint warnings, 199 files**. The expected skip remains the
  laptop's missing `pymavlink` constants test; no dependency was installed or changed.
- Architect property check: **11,994 finite float32 patterns** round-trip through public dump/parse and JSON paths
  without a failure (the original formatter failed 5,295 of those samples). File checksums confirm that the code and
  tests checked by the architect match the final committed files. `git diff --check` passes; Track D is clean.
- Independent code review found **no remaining findings** in the scoped fixes. Track B remains unchanged at `346fa52`.
  The exception allowing minimal shared-helper edits was confined to `track/D`.
- Evidence: `/home/akalexsey/AI_Projects/swarm-coord/handover/D2a_review_fixes_20261204/`, including red/green logs,
  developer and architect full checks, `architect-float-property.log`, and `implementation-notes.txt`.

**Approval is local code approval only.** No drone contact, deploy, lock, parameter write, reboot, rebase, merge or push
occurred in D2a. The minor apply-summary suggestion from §11 was outside these two fixes and remains open.

**Next action (requires the user's go-ahead, §3.2):** resume D2 hardware acceptance. Deploy the patched tool and take a
**new baseline before any FC write or check-mode comparison**; retain the old dumps as historical evidence only, since
the old formatter could lose precision. Then complete D2's check, setup pair, readbacks/backups, verify and drift/recovery
under the coordinated drone lock. This does not start N2b or authorize a merge.

## 13. D2 hardware acceptance done (2026-12-04 21:15, Claude architect)

- **APPROVED on hardware evidence**: `track/D` `9e76a3c`; evidence `/home/akalexsey/AI_Projects/swarm-coord/handover/D2_resume_20261204_1957/`.
  - The new baseline `baseline-20261204T185814Z.param` has 1197 parameters (sha256 `f21c08f0…a2f3`).
  - The setup pair: run 1 `changed=6`, wrote only `FENCE_ALT_MAX` 100 → 1.5 and `WP_SPD` 10 → 0.5, with a backup first. Run 2 `changed=0`.
  - `make verify` 105 PASS, 0 WARN, 0 FAIL.
  - The drift test: `WP_SPD` 0.6 → verify FAIL naming it → setup restored it → verify PASS.
- **FC state now:** `FENCE_ALT_MAX` 1.5 (the fence is still disabled), `WP_SPD` 0.5, `MAV_SYSID` 1.
- **Not merged (needs the user's approval).** The trial merges are clean, and Track E (`2029b08`, E0 approved) has no file
  overlap with D. Order:
  1. `track/B`: rebase onto `automate-setup` (docs only), then ff-merge;
  2. `track/D`: rebase onto that, then ff-merge.

  Until D merges, a deploy from any other branch removes `swarm/fcparams` from drone1, and the fc_params verify rows fail.
- **Still open:**
  - nit: the role prints the apply summary only at `-v`;
  - N2b: the fence semantics, the gripper output, the Matek UART (SERIAL3/6/7 free).
- **N3 is unblocked once E0 is merged:** N1 is approved, N2a is done, and E0 is approved.

**Update 21:35:** merged with the user's OK. track/B, then track/D, fast-forwarded into `automate-setup` `10e6aef` after a rebase onto `automate-setup`, which included E0 `291ef4a`. The combined tree gives lint 0 and 867 passed / 1 skipped. N2a is closed. Next for Track D: N3 (waits for the user's go).
