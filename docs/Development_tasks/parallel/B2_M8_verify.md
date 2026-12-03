# Track B, task B2: M8 `verify` role and summary table (prompt)

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-B && claude --agent developer`, then paste everything below the line.

---

You are the developer on **Track B** of the swarm-pi project. Your task is **M8: the `verify` role**. M4 is done and
merged. Follow `docs/Development_tasks/parallel/00_COORDINATION.md` (drone lock, board, file ownership, merge flow).
Your worktree is `/home/akalexsey/AI_Projects/swarm-wt-B`, branch `track/B`. First rebase it onto `automate-setup`:
`git fetch . automate-setup:automate-setup 2>/dev/null; git rebase automate-setup`.

Track A may work on M5 (`fc_usb`, `mavlink_router`) at the same time. Their roles must plug into your role
**without either track editing the other's files** (see "Registry" below).

## Read first
- `CLAUDE.md`. In the spec: §4 intro ("provides `tasks/verify.yml` that the `verify` role includes"), §4.13, §6 (order in
  `site.yml`, `flush_handlers` before verify), §10, §12 row M8.
- `docs/ADDING_A_ROLE.md` §5 (the `verify_results` convention: `{role, check, status: PASS|WARN|FAIL, detail}`, never fails).
- Existing code: `playbooks/verify.yml` (plain includes + one debug line per result: this is what you replace),
  every `roles/*/tasks/verify.yml`, `site.yml` (commented `# M8` block at the end), `Makefile` (`verify`, `EXTRA`),
  `tests/test_services_verify.py` (how a task file is tested on localhost with fixtures).

## Deliver

### 1. `roles/verify/`
- `defaults/main.yml`:
  - **Registry** `verify_roles`: an ordered list, same order as spec §6:
    `common, boot_config, uart_esp32, i2c, fc_usb, servo_bench_pwm, python_env, mavlink_router, app_deploy, esp32, services, wifi_guard`.
    Each item has `name` and `feature` (the `features.<flag>`; `common` and `boot_config` have no flag and always run).
  - Thresholds as knobs, e.g. `verify_disk_warn_pct: 15`, `verify_disk_fail_pct: 5` (free space on `/`),
    `verify_temp_warn_c: 75`, `verify_temp_fail_c: 82`.
- `tasks/main.yml`:
  1. Reset `verify_results` to `[]`, so a `site.yml` run never reports a check twice.
  2. For every registry item whose feature is on: `include_role: name=<item> tasks_from=verify`.
     **Skip any item whose `roles/<name>/tasks/verify.yml` doesn't exist on the controller.** `features.fc_usb`,
     `mavlink_router` and `wifi_guard` are already `true` in group_vars, but those roles don't exist yet. List the
     skipped names in one line under the table (`not implemented yet: fc_usb, mavlink_router, wifi_guard`), not as WARN.
     Then M5 and M7 just appear once their roles exist, with no edit in your role.
  3. The verify role's own checks (role name `verify`), all read-only:
     - free space on `/` (% and MB), PASS/WARN/FAIL by the thresholds;
     - CPU temperature from `/sys/class/thermal/thermal_zone0/temp`, PASS/WARN/FAIL by the thresholds;
     - `vcgencmd get_throttled`: PASS if `0x0`, else WARN with the decoded flags (under-voltage, throttled, …;
       current and "has occurred" bits). WARN only, never FAIL.
     - Services: spec §4.13 says active state and `NRestarts` per service. The `services` verify already reports both
       (check that its detail shows `NRestarts`). **Don't duplicate the check.** If anything is missing, ask on the board,
       because `roles/services/` belongs to Track A.
  4. `tasks/summary.yml` (separate file, so it can be tested on localhost):
     - one table per host, one line per check, columns `STATUS | role | check | detail`, aligned, sorted in registry order
       (not by status);
     - a count line `drone1: 75 PASS, 1 WARN, 0 FAIL`;
     - the `not implemented yet` line;
     - it must stay readable with `result_format = yaml` (ansible.cfg). One `debug` whose `msg` is a list of
       pre-formatted lines is fine.
     - Then `ansible.builtin.fail` **only if FAIL > 0**, naming the failed checks. With `HOST` omitted, each drone fails on
       its own, and the other drones still print their tables.
     - In check mode (`make check`), print the table but don't fail: a fresh drone in check mode is allowed to show FAIL.
- `tasks/verify.yml` is not needed for this role. The `meta/main.yml` style should match the other roles.
- Everything is read-only: `changed_when: false`, `check_mode: false` on probes. `verify` must never report `changed`.

### 2. `playbooks/verify.yml`
Replace the include list and the debug loop with just the `verify` role (`hosts: drones`, `become: true`). Also remove
the `# track A` / `# track B` include blocks: the registry replaces them.

### 3. `site.yml`
Uncomment the `# M8` block **in place** (`flush_handlers` with `tags: [always]`, then the `verify` role with `tags: [verify]`).
Change nothing else.

### 4. Tests: `tests/test_verify_summary.py`
Run `roles/verify/tasks/summary.yml` on localhost with fixture `verify_results`, the same way as `test_services_verify.py`:
- all PASS → rc 0, count line right;
- PASS + WARN → rc 0;
- one FAIL → rc ≠ 0, and the output names the failed check;
- check mode with a FAIL → rc 0;
- the `not implemented yet` line appears when the skip list is non-empty.

Also test the registry-skip logic if it's separable. The whole pytest run must stay under ~30 s on top of the current suite.

## File ownership for this task
You own `roles/verify/`, `playbooks/verify.yml`, `tests/test_verify*.py`. Shared files: `site.yml` (only the M8
block). Don't touch other roles' `verify.yml`. If one emits a bad status or a wrong shape, report it on the board.
The architect updates `docs/ADDING_A_ROLE.md` §5 ("register in `verify_roles`") and the spec after review. Don't edit docs.

## Acceptance (trimmed output; PLAY RECAP lines verbatim)
a. `make lint` clean, `make test` passes.
b. `make check HOST=drone1`: ends with the summary table, `failed=0`.
c. Under one lock: `make setup HOST=drone1` twice. The second run shows `changed=0` and ends with the summary table.
   Expect the first run to report changes if Track A deployed from its tree in between (coordination §3).
d. `make verify HOST=drone1`: the table is printed, 0 FAIL, exit code 0. Paste the whole table once.
   The skip line lists `fc_usb, mavlink_router, wifi_guard`, unless M5 has merged by then.
e. **Deliberately broken check, without changing the drone:** `make verify HOST=drone1 EXTRA='-e drone_id=drone9'`.
   The `common` DRONE_ID check shows FAIL, the play fails naming it, and the make exit code is ≠ 0.
f. **Real breakage, reversible, under the lock:**
   `flock … sh -c 'ssh drone1.local sudo systemctl stop swarm-tof; make verify HOST=drone1; rc=$?; ssh drone1.local sudo systemctl start swarm-tof; exit $rc'`.
   The `swarm-tof` check shows FAIL and the exit code is ≠ 0. Afterwards `systemctl is-active swarm-tof` → `active`.
   Don't stop `swarm-comm`: it owns the ESP32 UART.
g. `make verify` without `HOST` runs too (only drone1 exists in the inventory now, so it's the same as d).

Timing: the laptop loses drone1 once an hour, starting about :18 past the hour. Don't start drone runs between :15 and :30.

## Finish
- Commits: `feat(verify): verify role, registry, summary table, FAIL fails the play`, then fixes as needed.
- Rebase, re-run `make lint && make test`, post `READY: track/B <sha>` and the evidence summary in your board section,
  and report to the user.
