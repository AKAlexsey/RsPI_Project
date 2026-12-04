# D1: N2a phase 1, `fc-params` tool + `fc_params` role (Track D, laptop only)

Architect task for Track D, 2026-12-04. Binding: [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N2, the track file
[Track_D_FC.md](Track_D_FC.md), and the iteration 1 spec (§4.5, §4.6, §7, §10, §12).

## 0. Why N2 is split

| Part | Content | Gate |
|---|---|---|
| **N2a phase 1 (this task)** | Tool, role, tests, base parameter set. **Laptop only. Don't touch drone1, don't take the lock.** | None (user started Track D on 2026-12-04, ahead of N1; N2 needs from N1 only the port and id, fixed in §2 below) |
| N2a phase 2 | Read-only dump on drone1, names checked, setup pair, `make check`, `make verify`, drift test | B4 merged into `automate-setup` (onboard identity, `fc_sysid`, `COMPONENT_PARAMS`) |
| N2b | Parameter sets for the Matek flow and rangefinder, EKF3 sources, `PRX1_TYPE`/`AVOID_*`, `FENCE_ENABLE`/`FENCE_ACTION`, gripper `GRIP_*`/`SERVOx_FUNCTION`, plus the reboot flow with the user | The user gives the Matek SERIALx, the gripper servo output and the fence decision |

## 1. Setup
- Create the worktree (see the track file §1): `git -C /home/akalexsey/AI_Projects/Swarm_Intelligence worktree add /home/akalexsey/AI_Projects/swarm-wt-D -b track/D automate-setup`.
  Work **only** in `/home/akalexsey/AI_Projects/swarm-wt-D`.
- Copy `inventory/group_vars/drones/vault.yml` from the main tree if it's missing. Never commit, print or decrypt it.
- `make lint && make test` must be green **before** you start (baseline).

## 2. Architect decisions for N2 (binding; they go into the N1 port and id registry)
1. **Own mavlink-router endpoint `params`, UDP 14554**, on 127.0.0.1. A mavlink-router UDP server endpoint answers
   only the last client it heard from, so `tools` 14553 can't be shared with the verify probe and scripts. Add it to
   `mavlink_router_endpoints` in `inventory/group_vars/drones/main.yml`, in a `# track D: N2` block. Check that the
   mavlink_router role's template, verify and tests take a 4th endpoint without changes (you own the role, so fix it if they don't).
2. **Identity (spec §1.3.9):** sysid = `FC_SYSID`, component **194**, heartbeat `MAV_TYPE_ONBOARD_CONTROLLER` /
   `MAV_AUTOPILOT_INVALID`. **Don't edit `app/swarm/mavlink_link.py` in this task.** B4 (track/B, commit 8142b33,
   not merged yet) changes it. Write against B4's API (`git show track/B:app/swarm/mavlink_link.py`:
   `connect(mode, host, port, component=...)`, `COMPONENT_PARAMS`, `send_heartbeat`, `is_autopilot_heartbeat`).
   Keep the import lazy, in **one** link-factory function that tests replace with a fake. Phase 2 rebases onto B4 and
   runs it for real.
3. **The FC must be disarmed for every write.** Arming is never sent, for any reason.

## 3. The tool: `app/swarm/fcparams/` + the wrapper `fc-params`
`python -m swarm.fcparams` from the venv. The role installs `/usr/local/bin/fc-params` (same pattern as `esp32ctl`).
It runs as `{{ swarm_user }}`, never as root. Its settings (port, timeouts, backup dir, reboot patterns) come from a
rendered env file, with CLI flags taking precedence.

| Command | Behaviour |
|---|---|
| `dump [--out FILE]` | Reads every parameter (`PARAM_REQUEST_LIST`, then the missing indices one by one with `PARAM_REQUEST_READ`, with retries and a total timeout). Writes the Mission Planner `.param` format (`NAME,VALUE`, sorted). Without `--out`: stdout |
| `get NAME…` | Reads the named values |
| `set NAME VALUE` | One write, through the same safety path as `apply` (backup, disarmed, read back) |
| `diff WANTED` | Compares the wanted file with the FC. Writes nothing |
| `apply WANTED [--reboot]` | Backup → diff → write each differing value → read every one back. `--reboot` is the only path to `MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN`: only disarmed, only when a written parameter needs it. The role never passes it |

Every command takes `--json`: one JSON object on stdout for Ansible. Exit codes: **0** ok / in sync, **3** diff found
(`diff` only), **2** error (FC unreachable, timeout, read-back mismatch), **4** refused (armed, or no fresh heartbeat,
or a wanted name the FC doesn't have, or an invalid value). Document the codes in the module docstring.

**Rules the tests must prove (with a fake FC; no real MAVLink needed):**
1. **Disarmed only.** It needs a fresh autopilot HEARTBEAT (sysid `FC_SYSID`, compid 1, at most N s old; a knob) with
   the armed bit clear. It checks again **right before each `PARAM_SET`**. If the FC is armed or the heartbeat is
   stale, exit 4, and **no** `PARAM_SET` has been sent (not even a partial apply).
2. **Unknown names** (not in the FC's own list) → the whole apply is refused before the first write.
3. **A backup before every write** (`apply` and `set`): a full dump to `<backup_dir>/<host>-<UTC timestamp>.param`.
   It keeps the newest N (a knob). If the backup fails, nothing is written.
4. **Read-back:** after each write, check the `PARAM_VALUE` echo **and** an explicit `PARAM_REQUEST_READ`. A mismatch →
   exit 2, naming the parameter.
5. **Comparison = idempotency.** Compare by the FC's `param_type`: integer types exactly, `REAL32` after rounding the
   wanted value to float32 (`struct.pack('<f', …)`). `diff` after `apply` must be empty: 0.1, 1.5, 50 and
   `SYSID_THISMAV` are test cases.
6. **Parameters that need a reboot** are listed in the JSON (`reboot_required`). They match a list of name patterns
   in a knob, with the defaults `SERIAL*_PROTOCOL`, `SERIAL*_BAUD`, `FLOW_TYPE`, `RNGFND*_TYPE`, `PRX*_TYPE`,
   `GRIP_ENABLE`, `EK3_SRC*`, `SYSID_THISMAV`. Without `--reboot`, nothing reboots.
7. **Never arms:** a test asserts that no command sends `MAV_CMD_COMPONENT_ARM_DISARM`, `SET_MODE` or
   `DO_SET_MODE`, and no `RC_CHANNELS_OVERRIDE`.
8. Read-only commands (`dump`, `get`, `diff`) work while the FC is armed.

## 4. The role `roles/fc_params/`
- Gated by `features.fc_params` (add `fc_params: true` to `features:` in a `# track D: N2` block). Tag `fc_params`.
  In `site.yml`, after `app_deploy` and before `esp32`, in a `# track D: N2` block.
- `defaults/main.yml`: every knob as `fc_params_*` (wrapper path, env file, wanted-file path
  `{{ swarm_etc }}/fc_params.json`, backup dir `{{ swarm_state }}/fc-params/backups`, keep count, timeouts, port 14554,
  reboot patterns, `fc_params_require_fc: false`, laptop fetch dir).
- **The wanted values come from the inventory.** In the new file `inventory/group_vars/drones/fc_params.yml`:
  - `fc_params_sets`: named sets (`name → {PARAM: value}`);
  - `fc_params_enabled_sets`: a list of set names (group level);
  - `fc_params_host`: a dict for per-drone overrides (`host_vars`, default `{}`).
  - The role merges them in that order. `SYSID_THISMAV` always comes from `fc_sysid`, so it can't be set any other way.
  - It renders them to the wanted file (JSON, sorted keys, 0644).
- **Flow per run:**
  1. `fc-params diff --json`: `check_mode: false`, `changed_when: false`, read-only.
  2. **Check mode** (`make check`): prints the diff (name, FC value, wanted value). It reports `changed` for the
     parameters that differ, and writes nothing.
  3. **Real run:** `fc-params apply --json` runs only when the diff isn't empty. `changed_when` = at least one write;
     it lists `reboot_required` as a warning that names them. **No reboot.**
  4. The FC isn't reachable → a clear warning, and the run goes on (the default). With `fc_params_require_fc: true` → fail.
     Armed → fail with a clear message (writes refused).
  5. Backups are fetched to the laptop, `backups/fc_params/<inventory_hostname>/` (`flat`, only new files). Add
     `backups/` to `.gitignore` in a `# track D: N2` block.
- `tasks/verify.yml` (iteration 1 verify contract, like `roles/mavlink_router/tasks/verify.yml`) has these rows:
  - wrapper and wanted file present → PASS/FAIL;
  - FC reachable on 14554 → PASS, or WARN when it isn't;
  - **drift**: `diff` empty → PASS, not empty → FAIL, naming the parameters;
  - at least one backup on the drone → PASS, or WARN when there's none.

  Register the role in `roles/verify/defaults/main.yml` `verify_roles`: one line,
  `{ name: fc_params, feature: fc_params }`, with a `# track D: N2` comment. That file is Track E's; the architect allows this line.
- Idempotent: a second run with nothing to change gives `changed=0`. The fetch counts as changed only for a new file.
- `meta/main.yml` with the dependency notes, as the other roles have them.

## 5. The first parameter sets (N2a only)
These values are covered by user decision D5 (limits enforced by FC parameters too):
- Add `fc_max_speed_mps: 0.5` and `fc_max_alt_m: 1.5` to `inventory/group_vars/drones/main.yml` in a `# track D: N2`
  block. They are the single source; N3 uses the same names.
- Set `base`: `SYSID_THISMAV` (from `fc_sysid`, added by the role).
- Set `limits_indoor`, derived from the two variables (no literal numbers):
  - `FENCE_ALT_MAX: "{{ fc_max_alt_m }}"`;
  - `WPNAV_SPEED: "{{ (fc_max_speed_mps * 100) | int }}"` (cm/s).
  Mark the units and the names in a comment: **to be checked against the drone1 dump in phase 2**. A name that's
  missing or has other units on this firmware is fixed in phase 2, not guessed now.
- `fc_params_enabled_sets: [base, limits_indoor]`.
- **Not in N2a:** `FENCE_ENABLE`/`FENCE_TYPE`/`FENCE_ACTION`, `LOIT_*`, and every N2b parameter. Don't put them in the
  file, not even commented out.

## 6. Acceptance for phase 1 (laptop)
1. `make lint` 0 failures, `make test` all green. Give the counts: before vs after.
2. New tests:
   - the tool, with a fake FC: dump with lost indices + retries, diff (float32, int), apply + read-back, a read-back
     mismatch, armed → refused with 0 `PARAM_SET`, a stale heartbeat → refused, an unknown name → refused, backup
     before write + rotation, `reboot_required`, never-arm, CLI exit codes and `--json`;
   - the role: the wanted file merges `sets → enabled → host`, `SYSID_THISMAV` from `fc_sysid`, and its rendering is
     stable (byte-identical twice); the mavlink_router config has the `params` endpoint.
3. `ansible-playbook --syntax-check site.yml` and `playbooks/verify.yml` OK.
   `ansible-inventory --host drone1 | jq '.fc_params_enabled_sets, .mavlink_router_endpoints'` shows the values.
4. **Never** contact drone1 in this task (no `make setup/check/verify`, no ssh, no lock).

## 7. Finish
- Conventional commits, one per logical piece (e.g. `feat(fcparams): …`, `feat(fc_params): …`, `chore(inventory): …`),
  with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`. Never push or merge.
- Rebase onto `automate-setup`, then run lint and test again.
- At the end of `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`, post:
  `READY: track/D <sha> (N2a phase 1, laptop only, no drone run)` + 3 lines of evidence.
- Report to the architect:
  - the files changed;
  - the test counts;
  - every deviation from this file, with the reason;
  - open questions for phase 2. In particular: which names in §5 you expect to differ on ArduCopter 4.5/4.6, and how you'd check them in phase 2.
