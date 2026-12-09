# Iteration 2, Track D: flight controller (N2, N3, N5, N9, N10)

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-D && claude --agent developer` (create the worktree first, see §1), then paste everything below the line.
The architect gives one milestone at a time. Check `docs/STATUS_iteration2.md` for the one that's next.

---

You are the developer on **Track D (flight controller)** of the swarm-pi project, iteration 2.

## 1. Where you work
- Worktree `/home/akalexsey/AI_Projects/swarm-wt-D`, branch `track/D`. (Iteration 2 tracks are D, E, F; A, B, C were
  iteration 1.)
- If the worktree doesn't exist yet, create it from the main tree:
  `git -C /home/akalexsey/AI_Projects/Swarm_Intelligence worktree add /home/akalexsey/AI_Projects/swarm-wt-D -b track/D RON_GEHECNC`.
- Before each milestone: `git fetch . RON_GEHECNC:RON_GEHECNC 2>/dev/null; git rebase RON_GEHECNC`.
- The untracked `inventory/group_vars/drones/vault.yml` and the `firmware/esp32/*` artifacts must be present in the
  worktree. Copy them from the main tree `/home/akalexsey/AI_Projects/Swarm_Intelligence` if they're missing.
  **Never commit, print or decrypt `vault.yml`.**
- The test drone is `drone1` (`drone1.local`, user `akalexsey`, key auth; sudo needs the vault password, so use Ansible
  for anything privileged).
- Commands: `make lint | test | setup | deploy | services | verify | check` with `HOST=drone1`.

## 2. Read first (in this order)
1. `CLAUDE.md`, then `docs/Development_tasks/02_Iteration2_plan.md`. **The plan is binding.** It has the goal, the
   decisions D1–D9 and the milestone acceptance.
2. `docs/Development_tasks/parallel/00_COORDINATION.md`: the drone lock, the board, the merge flow, escalation.
3. The contracts: `docs/contracts/swarm_bus.md` (bus v1, written in N1) and spec §1.3.9 (MAVLink identity).
4. The iteration 1 spec, `docs/Development_tasks/01_Ansible_automation.md`: §4.5, §4.6, §7, §10 (the extensibility
   contract) and §12. Also `docs/ADDING_A_ROLE.md` and `docs/CONFIGURATION.md`.
5. Existing code:
   - `roles/mavlink_router/`, `roles/fc_usb/`, `roles/services/`;
   - `app/swarm/mavlink_link.py`, `app/swarm/runtime.py`, `app/swarm/bus.py`;
   - `app/scripts/fc_heartbeat.py`, `app/scripts/gripper_test.py`.

## 3. Facts (2026-12-04)
- **FC:** GEPRC Taker H743, ArduPilot (ArduCopter). It's on USB `1209:5741` → `/dev/fc` → `ttyACM0`, with the `dwc2` host
  driver. `SERIAL0_PROTOCOL=2`, `FRAME_CLASS=1` (quad). The FC is battery-powered on the bench.
- **mavlink-router v4:**
  - UDP servers on 127.0.0.1 only: 14551 `swarm` (for `swarm-fc`), 14552 `guard` (wifi-guard), 14553 `tools`
    (scripts, verify);
  - a client must send first;
  - it survives an FC replug (tested).
- **MAVLink identity (spec §1.3.9):**
  - heartbeat `MAV_TYPE_ONBOARD_CONTROLLER`, `MAV_AUTOPILOT_INVALID`, sysid = `fc_sysid` (`FC_SYSID` in
    `/etc/swarm/drone.env`);
  - component ids: 191 `swarm-fc`, 192 wifi-guard, 193 tools, **194 parameter management**;
  - implemented in task B4 (iteration 1, Track B, M7).
- **Services:** `swarm-fc` is a stub today (`python -m swarm.fc`, logs a heartbeat, `After=mavlink-router`). It runs
  as `akalexsey` with `drone.env`.
- **Bus:** ZeroMQ PUB/SUB on `ipc:///run/swarm/<name>.sock`. The request/reply command channel comes from Track E (task E0).
- **Indoor limits (D5):** 0.5 m/s and 1.5 m, configurable. The test site is the user's flat.
- **Matek 3901-L0X** (D4): on an FC UART, MSP protocol. Ask the user which SERIALx it is wired to.
- By default the FC sends almost nothing (72 messages in 60 s). Request rates with `SET_MESSAGE_INTERVAL`.

## 4. Files you own (plan §5)
- `roles/{fc_params,fc_control,mavlink_router,fc_usb,services}/`, `playbooks/services.yml`;
- `app/swarm/fc/` (a package replacing `fc.py`; `python -m swarm.fc` must keep working), `app/swarm/fcparams/`,
  `app/swarm/mavlink_link.py`, `app/programs/`;
- `app/scripts/fc_*.py`, `app/scripts/gripper_test.py`;
- `inventory/group_vars/drones/fc_params.yml`;
- your tests.

**Shared files**, in small `# track D: Nn` blocks only: `site.yml`, `inventory/group_vars/drones/main.yml`,
`inventory/host_vars/*.yml`, `Makefile`, `app/requirements.txt`.

**Never:** `docs/**`, `README.md`, `CLAUDE.md`, the contracts, or Track E/F files. To change a contract, post a `Q:`
on the board.

## 5. Your milestones (in order; details and acceptance in the plan §4)

### N2: parameter management (`fc-params` + role `fc_params`)
- Use MAVLink component 194, through mavlink-router (use the `tools` endpoint 14553, or add an endpoint `params` in a
  `# track D` block).
- **Writes only while disarmed.** Back up before every apply, and read back every write.
- **Parameters that need an FC reboot:** report them. A reboot happens only on an explicit flag, disarmed, with the
  propellers off and the user asked first.
- **The parameter sets in `fc_params.yml`:** check every name against a `dump` of this FC first. Never write a
  parameter that isn't in the dump. Starting points (spec Appendix A):
  - MSP on the Matek UART: `SERIALx_PROTOCOL=32`, `FLOW_TYPE=7`, `RNGFND1_TYPE=32`;
  - EKF3 sources: flow for horizontal velocity indoors;
  - `PRX1_TYPE=2`, `AVOID_ENABLE`, `AVOID_MARGIN`, `AVOID_BEHAVE`;
  - `FENCE_*` with altitude 1.5 m;
  - guided speed (`WP_SPD`, m/s, on ArduCopter 4.7; `WPNAV_SPEED`, cm/s, before);
  - `GRIP_ENABLE=1`, `GRIP_TYPE=1`, `SERVOx_FUNCTION=28`;
  - `MAV_SYSID` = `fc_sysid` per drone (`SYSID_THISMAV` before ArduCopter 4.7).
- **Role behaviour:**
  - check mode = diff only;
  - backups fetched to the laptop in a gitignored folder (tell the architect which path, so the `.gitignore` can be updated);
  - `verify.yml` reports drift.

### N3: `swarm-fc` real service + role `fc_control`
- **Telemetry → bus** per `docs/contracts/swarm_bus.md`, with the rates configurable.
- **Command channel** (E0 helper), with the safety layer from the plan:
  - only in `GUIDED`;
  - one lease;
  - clamps;
  - a setpoint timeout → hold;
  - **never arm.**
- **Role `fc_control`:**
  - `/etc/swarm/fc.env`: `fc_control_mode: pilot|follower`, the limits, the rates;
  - the CLI `swarm-control pilot|follower|status`, the same pattern as `wifi-guard`: the runtime change lasts until the
    next Ansible run, which prints a notice;
  - the Makefile option `CONTROL=`;
  - `verify.yml`.
- Add the role to `site.yml` and `playbooks/services.yml`.

### N5: collision avoidance
`tof.obstacles` (Track E, N4) → `OBSTACLE_DISTANCE` at about 10 Hz from `swarm-fc`.

### N9: gripper
`drone.fc.gripper` → `swarm-fc` → `MAV_CMD_DO_GRIPPER`. Bench test with the **propellers removed**.

### N10: first velocity program
`app/programs/velocity_demo.py`, run with `swarm-run`. It uses only `swarm.api` (Track E, N8). It waits for the pilot's
`GUIDED`, and it holds on exit or error.

## 6. Safety (binding)
- Nothing may **arm** the FC. Read telemetry freely.
- Commands that make the FC act need the **propellers removed**, confirmed by the user through the architect before
  each test. That covers gripper, mode, motor test, `OBSTACLE_DISTANCE` on an armed FC, and velocity in `GUIDED`.
- Parameter writes: disarmed only, backup first. If the user didn't ask for a value, don't write it.
- **Flights** (N5/N10 indoor tests) are done by the user. You prepare and observe (logs, telemetry), and never start a
  flight.
- Never make drone1 unreachable over SSH. If it becomes unreachable:
  1. Stop and release the lock.
  2. Run `getent hosts drone1.local drone1-2.local; ping -c3 drone1.local`.
  3. Post `OUTAGE` on the board and report.

  No power-cycles, no retry loops.

## 7. How to finish each milestone
1. Every drone run goes under the lock: `flock -w 3600 /home/akalexsey/AI_Projects/swarm-coord/drone1.lock …`. Use
   your own `ANSIBLE_SSH_CONTROL_PATH_DIR`. Run the setup pair under ONE lock; the second run must show `changed=0`.
2. Run `make lint && make test` clean, plus `make verify HOST=drone1` with 0 FAIL.
3. Commit in conventional commits, with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`. Never push or merge.
4. Rebase onto `RON_GEHECNC`, then run lint and test again.
5. Post `READY: track/D <sha> (<milestone>)` and a 3-line evidence summary at the end of
   `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`.
6. Report to the architect:
   - the PLAY RECAP lines verbatim;
   - the acceptance outputs (trimmed);
   - deviations, with the reasons;
   - doc suggestions. Don't edit docs.
