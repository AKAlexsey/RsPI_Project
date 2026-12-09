# D5: N3 part 3, control mode (`swarm-control`, `make services CONTROL=`) (Track D)

Architect task for Track D, 2026-12-08. N3 is split into three tasks: D3 telemetry (**done**, `e561edb`), D4 commands
and safety layer (**done**, merged `8c639f2`), and **D5** (this one, the last part of N3).

Binding:
- [02_Iteration2_plan.md](../02_Iteration2_plan.md) decision **D1** and §4 N3 (the CLI, the fleet option, the acceptance);
- [swarm_bus.md](../../contracts/swarm_bus.md) §4.1 (`fc.status.control_mode`) and §4.2 rule 1. If anything here
  disagrees with the contract, the contract wins; post a `Q:`;
- spec [01_Ansible_automation.md](../01_Ansible_automation.md) §8.2 (the `wifi-guard` runtime-toggle pattern this
  copies) and §10 (role contract);
- [Track_D_FC.md](Track_D_FC.md) §4 (files), §6 (safety); [D4_N3_fc_commands.md](D4_N3_fc_commands.md) §8–§10 (what exists).

## 0. What D5 is, and what it isn't
- **Is:** where the control mode lives on a drone, how it's switched (on the Pi, and fleet-wide from the laptop), and
  that `swarm-fc` reports the current value in `fc.status.control_mode` without a restart.
- **Isn't:** any behaviour change. In contract v1, `control_mode` is **only reported** (rule 1: no mode or arm command
  exists). `follower` gains its meaning with the later follower logic (a contract change, out of iteration 2 per D8).
  D5 adds no bus command, touches neither the lease nor the setpoint stream, and sends nothing new to the FC.

**Two phases, as in D4:** phase 1 on the laptop (all the code); phase 2 on drone1 (about 30–45 min, the user runs every
`sudo` step).

## 1. Setup
1. `cd /home/akalexsey/AI_Projects/swarm-wt-D && git status` (clean), then `git rebase RON_GEHECNC` (`track/D` is at
   `8c639f2`; `RON_GEHECNC` has docs commits on top: a fast-forward of the base).
2. `make lint && make test`: record the baseline counts **before** editing (about 6 min; don't edit while it runs).
3. Read: `app/swarm/fc/settings.py`, `service.py` (how `control_mode` reaches `fc.status` today);
   `roles/fc_control/` (tasks, handlers, `verify.yml`, `fc.env.j2`); the `wifi-guard` pattern:
   `app/swarm/wifi_guard/cli.py` (sudo re-exec, atomic mode-file write, `status`), `roles/wifi_guard/tasks/main.yml`
   (the runtime-mode NOTICE), `roles/wifi_guard/templates/wifi-guard.j2` (the wrapper); the `Makefile` (`EXTRA`,
   `WIFI_GUARD=`).

## 2. Design (architect decisions)
1. **One source of truth on the drone: the mode file `{{ swarm_etc }}/fc_control.mode`** (`root:root 0644`, one line,
   `pilot` or `follower`), like `wifi_guard.mode`. The role writes it from `fc_control_mode`; `swarm-control` changes
   it at runtime. **`FC_CONTROL_MODE` leaves `fc.env`**; `fc.env` gets `FC_CONTROL_MODE_FILE=<path>` instead, so two
   places can never disagree.
2. **`swarm-fc` re-reads the file while running, no restart** (the one deliberate difference from `wifi-guard`, which
   restarts its daemon). A restart would drop the lease and stop the setpoint stream, possibly in flight. Check the
   file at most once per second (`stat` mtime + size, then read on change), so it costs nothing per message. On a change:
   one journal line `control mode pilot -> follower`, and `fc.status` is published at once (status dirty).
3. **Missing, unreadable or invalid file → `pilot`** (the conservative mode: the pilot keeps authority) and one
   rate-limited WARNING, plus the reason in `fc.service.detail` while it lasts (state stays `ok` if the FC is fine;
   don't fail the service over it). At start, the same rule; the service never refuses to start over the mode file.
4. **`swarm-control`** in `/usr/local/bin` (a wrapper like `wifi-guard.j2`, running `python -m swarm.fc.control_cli`):
   - `swarm-control pilot|follower`: re-runs itself under `sudo` when not root (same mechanism as `wifi-guard`),
     writes the file atomically (`tmp` + `os.replace`), then **waits up to 3 s** for `fc.status.control_mode` (bus
     `snapshot`, no lease) to show the new value and prints it. If `swarm-fc` isn't running, it says so: the mode applies
     when it starts. Writing the same value again is fine (prints "already <mode>"). Exit 0 on success, 1 on an error,
     2 if the file was written but `swarm-fc` didn't confirm in 3 s.
   - `swarm-control status [--json]`: no sudo. Prints the file's mode, `fc.status.control_mode` from the bus (or
     "swarm-fc not answering"), the unit's active state, and the lease holder (`fc.status.lease`). Exit 0.
   - It never sends a lease or movement command; it reads only `snapshot`.
5. **Ansible is the source of truth** (spec §8.2): the next `make setup`/`make services` writes `fc_control_mode` back.
   When the file on the drone differs from the inventory, the role prints a `NOTICE:` (copy the `wifi_guard` task)
   and overwrites it. The mode file change needs **no handler** (decision 2). The `fc.env` change (the key swap of
   decision 1) restarts `swarm-fc` once through the existing handler; that's expected on the first D5 install.
6. **Fleet option:** `make services CONTROL=pilot|follower` → `-e fc_control_mode=<value>` (a `# track D: N3` block
   in the Makefile `EXTRA`, like `WIFI_GUARD=`; add it to the `help` options line). No `HOST` = every drone in the
   inventory (the existing `LIMIT` logic). The role's existing assert rejects any other value before a change. Like
   `WIFI_GUARD=`, it's a one-run override: the next plain run puts the inventory value back (with the NOTICE).
7. **`verify.yml`** (read-only, cheap; extend the existing `fc_control` rows):
   - mode file present with a valid value → PASS, else FAIL;
   - `fc.status.control_mode` equals the file → PASS, else FAIL (the service didn't pick it up);
   - the file differs from the inventory `fc_control_mode` → **WARN** "runtime switch active (swarm-control)", not FAIL.

## 3. Files
| File | Change |
|---|---|
| `app/swarm/fc/control_mode.py` (new) | `read_mode(path) -> (mode, problem)`; a small watcher with an injectable clock (`poll(now) -> new mode or None`). Pure apart from the file read |
| `app/swarm/fc/settings.py` | drop `FC_CONTROL_MODE` from `SCALARS`; add `FC_CONTROL_MODE_FILE` (default `/etc/swarm/fc_control.mode`). Keep `CONTROL_MODES` |
| `app/swarm/fc/service.py` | own the watcher, call it from `step()`, use the current mode in `fc.status`, the journal line, the `detail` note |
| `app/swarm/fc/control_cli.py` (new) | the CLI of §2.4 |
| `roles/fc_control/defaults/main.yml` | `fc_control_mode_file`, `fc_control_wrapper_path: /usr/local/bin/swarm-control`, `fc_control_cli_module`, the 3 s confirm timeout |
| `roles/fc_control/templates/` | `fc.env.j2` (key swap), `swarm-control.j2` (wrapper, `0755`) |
| `roles/fc_control/tasks/main.yml`, `verify.yml` | mode file + NOTICE, wrapper; the 3 verify rows |
| `Makefile` | `CONTROL=` in a `# track D: N3` block |
| tests | below |

`fc_control_mode` stays in `inventory/group_vars/drones/main.yml` (fix its comment: "reported in fc.status; no
behaviour in contract v1"). Per-drone values go to `host_vars` if ever needed.

## 4. Tests (laptop, `make test`)
1. `read_mode`: `pilot`, `follower`, surrounding whitespace, empty, garbage, missing file, unreadable → `pilot` + problem.
2. Watcher + service (fake clock, temp file): a change is reported within one check period; `fc.status.control_mode`
   updates and is published at once; the journal line appears once per change; no re-read more than once per second;
   an invalid file gives `pilot` + one WARNING + the `detail` note; **the lease and the stream are untouched by a
   switch** (hold a lease, switch, `renew` still OK, a streaming setpoint test keeps its rate).
3. CLI: argument parsing; the sudo re-exec argv; the atomic write; confirmation succeeds / times out (exit 2) /
   service down (notice); `status` text and `--json` against a fake bus; it never sends anything but `snapshot`.
4. Role (the existing `ansible-playbook` test pattern): renders the mode file and the wrapper; NOTICE when the file
   differs; idempotent second run; `fc.env` has `FC_CONTROL_MODE_FILE` and no `FC_CONTROL_MODE`; a bad
   `fc_control_mode` fails the assert before any change; the defaults equality test still covers everything.
5. Makefile: `make -n services CONTROL=follower` contains `-e fc_control_mode=follower`; without `CONTROL` it doesn't.
6. Never-send (`tests/test_fc_never_send.py`): still green; add the new modules to its file set.

**Laptop acceptance:** `make lint` 0 failures; `make test` green, counts before/after; the new modules ≥ 90 % covered
(`pytest-cov` is in the laptop `.venv` only). Post `STATUS: D5 phase 1 done (laptop)` and **stop**.

## 5. Drone acceptance (phase 2: drone1, about 30–45 min; ONE `flock`, `DRONE1 RESERVED`; the user runs every `sudo` step)
**Timing:** before the ESP32 swap (H2), or after Track E's E3 phase 2 has shown the new board boots normally:
`make setup` runs the ESP32 step too. The FC may stay connected (disarmed, not GUIDED); D5 sends nothing to it.
1. **Before:** `fc.status.control_mode` (expected `pilot`), `swarm-fc` MainPID, `fc.env`.
2. **Install:** the user runs `make setup HOST=drone1` twice from `swarm-wt-D` → run 2 `changed=0`. Check: the mode
   file holds `pilot`, `fc.env` has `FC_CONTROL_MODE_FILE`, `/usr/local/bin/swarm-control` exists.
3. **Runtime switch** (user, on the Pi: `ssh -t akalexsey@drone1.local sudo swarm-control follower`): confirmed
   within 3 s; the developer sees `fc.status.control_mode` = `follower` on the bus; **MainPID unchanged**; one journal
   line. Then `swarm-control status` (no sudo) and `sudo swarm-control pilot` back.
4. **Fleet option:** the user runs `make services HOST=drone1 CONTROL=follower` → `follower` without a restart; then
   `make services HOST=drone1` → the NOTICE, back to `pilot`; the MainPID is still the same.
5. **After:** `make verify HOST=drone1` (user) → 0 FAIL; with a runtime `follower` left in place, the WARN row
   appears (optional, then switch back).

Evidence to `swarm-coord/handover/D5_<date>/` with `INDEX.txt`.

## 6. Hard limits
- No arming, no mode change on the FC, no RC, no parameter write, no motor test, no reboot, no gripper. D5 sends
  nothing new to the FC.
- No new bus command and no contract change. Don't touch the lease or the setpoint stream logic.
- Agents never run `sudo` (the vault route is denied): the user does.
- drone1 unreachable: `getent hosts drone1.local; ping -c3 drone1.local`, retry once, otherwise release the lock,
  post `OUTAGE` and report. No power-cycles.
- Don't edit `docs/**`, `README.md`, `CLAUDE.md`, the contracts, or Track E/F/G files. Shared files (`Makefile`,
  `group_vars`) take small `# track D: N3` blocks only.
- **Scope discipline (user):** what this file requires, no polishing. Small bugs, edge cases and ideas go into the
  final report under "Improvements / known issues" (what, impact, where); fix them only if they block D5.
- Never push, merge or touch `vault.yml`. Run the full suite once after the last edit; leave no background watchers.

## 7. Finish
- Logical conventional commits, trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`.
- Phase 1 final report: commits and files; counts before/after; coverage lines; the CLI output samples (`follower`,
  `pilot`, `status`, `status --json`, service down); the verify rows; deviations; "Improvements / known issues";
  the exact phase-2 command lines.
- After phase 2: `READY: track/D <sha> (D5 N3 control mode)` + 3 evidence lines. The architect reviews and merges with
  the user's OK. N3 is then complete.

## 8. Result (2026-12-09): DONE, merged
- **Merged:** `track/D` → `RON_GEHECNC` fast-forward at `74908ca` (`8ee15b7` app, `f784c2b` role/wrapper/verify/Makefile,
  `74908ca` `.coverage` untracked). Not pushed.
- **Laptop:** lint 0, `make test` 2145 passed / 1 skipped (pymavlink import test).
- **drone1** (FC connected, propellers off, user ran every `sudo` step):
  - `make setup EXTRA="--skip-tags esp32"`: run 1 changed=7 (FC unplugged then: 4 `mavlink_router` UDP rows FAIL only
    because `/dev/fc` was missing); run 2 changed=0.
  - `sudo swarm-control follower` / `status` / `pilot`: confirmed via `fc.status.control_mode`, `swarm-fc` MainPID unchanged.
  - `make services CONTROL=follower` then plain `make services`: changed=1 each, mode follows, MainPID 1662 unchanged.
  - The mode file survived a reboot (battery swap); after the reboot mode file = `fc.status` = `pilot`.
  - `make verify`: 121 PASS, 4 WARN, 0 FAIL, changed=0. WARNs not from D5: ESP32 fw 80224d1 (Track G) vs recorded
    edad59c, two UWB rows (uwb error/config, no peers), one not named (needs the verify output).
  - D4 regression `fc_cmd_check.py`: 16/16, RC=0; 0 setpoints, 0 gripper commands; FC STABILIZE, disarmed throughout.
- **Incident:** a `make services` from the main tree (no D5 yet) at 11:16 put the pre-D5 `fc.env` back and restarted
  `swarm-fc`; a run from `swarm-wt-D` restored it. Lesson: before a merge, drone runs come only from the track worktree.
- **Evidence:** `swarm-coord/handover/D5_20261208/INDEX.txt`. Known issues: README "Known Issues" (D5 rows).
