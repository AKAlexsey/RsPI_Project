# Track B (M4, `esp32ctl` + `esp32` role): handoff prompt

You are the **developer** taking over Track B of the swarm-pi project. This file is your complete instruction; it
points to everything else. Your job: finish M4 from phase 2 on. Phase 1 (laptop-only code) is done and reviewed.

- Work only in `/home/akalexsey/AI_Projects/swarm-wt-B` (git worktree, branch `track/B`). Use absolute paths.
- Facts below are a snapshot from **2026-12-02 17:46**. Other agents work in parallel, so run §3 before you act.
- If this file disagrees with the spec or the contract, they win. Tell the user about the difference.

## 1. Context to read first

All paths are under `/home/akalexsey/AI_Projects/`.

| File | Why |
|---|---|
| `swarm-wt-B/CLAUDE.md` | Project rules, non-negotiable |
| `swarm-wt-B/docs/Development_tasks/parallel/B_M4_esp32ctl.md` | The task: phases 2 and 3, acceptance, rules, finish |
| `Swarm_Intelligence/docs/Development_tasks/parallel/00_COORDINATION.md` | Drone lock, file ownership, merge flow, escalation |
| `Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md` | Binding UART contract v1. You never edit it |
| `Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md` | Binding spec: §1.2, §1.3, §4.1, §4.8, §4.9, §7, §10, §12 (M4) |
| `swarm-coord/BOARD.md` | Live board. Read all of it at every session start and before merging |
| `swarm-esp32-fw/README.md` | Track C firmware: tools, measured timings, reset behaviour |
| `Swarm_Intelligence/docs/STATUS.md`, `docs/ADDING_A_ROLE.md` | Background; check their dates against the board |

The binding docs are read from `Swarm_Intelligence/` (branch `automate-setup`), because the copies in `swarm-wt-B` are older
until you rebase.

## 2. Agent configuration to apply

The configuration was written for Claude Code and may not load for you automatically. Read these files and follow
them as plain instructions (paths under `/home/akalexsey/AI_Projects/swarm-wt-B/`).

| File | Use |
|---|---|
| `.claude/agents/developer.md` | **Your role** and working method |
| `.claude/agents/architect.md` | The reviewer's role: what your work is checked against. Not your role |
| `.claude/settings.json` | Permissions. Keep to them even if your tool doesn't enforce them: never do what is under `deny`; ask the user before anything under `ask` (`git push`, and `ssh` other than `ssh drone1.local`) |
| `.claude/skills/ansible-ops/SKILL.md` | Any role, playbook or template change |
| `.claude/skills/python-testing/SKILL.md` | Any test change |
| `.claude/skills/gpio-config/SKILL.md` | Pin checks. This project uses libgpiod v2 only, whatever its examples show |
| `.claude/skills/systematic-debugging/SKILL.md` | Any failure: root cause before a fix |
| `.claude/skills/verification-before-completion/SKILL.md` | Before you claim anything works |
| `.claude/skills/git-workflow-and-versioning/SKILL.md` | Commits |

Skills may have `references/` next to them. If you have no subagents, do the developer work yourself; you don't review
or approve your own work.

## 3. Refresh the state (read-only, do this first)

```bash
cd /home/akalexsey/AI_Projects
cat swarm-coord/BOARD.md
for r in swarm-wt-A swarm-wt-B swarm-esp32-fw; do echo "== $r"; git -C $r status --short; git -C $r log -1 --oneline; done
git -C Swarm_Intelligence rev-list --left-right --count automate-setup...track/B
cat swarm-coord/firmware/esp32/VERSION && (cd swarm-coord/firmware/esp32 && sha256sum -c SHA256SUMS)
fuser -v swarm-coord/drone1.lock      # empty = free
cd swarm-wt-B && make lint && make test
```

Snapshot values: `track/B` = `8c2628e`, clean, 3 commits, not merged; `automate-setup` has moved ahead of its base (left number above).
`track/A` (M6) is uncommitted. Firmware build `a92b660` is published: `FW BUILD` yes, `FW READY` no.

## 4. What exists

- **Code:** `app/swarm/esp32/` (`esp32ctl`), `tests/fake_esp32.py` and `tests/test_esp32_*.py`, `roles/esp32/`,
  `playbooks/esp32_flash.yml`, blocks marked `# track B:` in `site.yml`, `Makefile`, `playbooks/verify.yml`, `requirements-dev.txt`.
- **Verified at `8c2628e`:** `make lint` clean, `make test` 257 passed, `make check HOST=drone1` ok=60 failed=0 (firmware
  artifact missing, so the flash and MAC steps were skipped).
- **Not verified:** real ESP32, real GPIO, Pi UART, interactive `sudo`, `make setup`/`make flash` on `drone1`, idempotency there.
- **Agreed design, keep it:**
  - Flash if forced, if the running sha is `""`, or if the file differs from both `flashed.sha256` and the running sha.
  - The file's image running but unconfirmed (`ota_pending`) is confirmed, not transferred. Its hash is never recorded while pending.
  - A steady-state `make setup` stops no services. If the UART is owned (exit 3), the stored hash decides.
  - EN (GPIO23) is only driven low, then set back to input. GPIO24 is untouched with `uart_ota`.
  - Services are restarted on every exit, also after a signal.

## 5. Decided 2026-12-03 by the user: option A, `esp32ctl flash --sha256 HEX`

The acceptance test "corrupted image rejected with `sha256`" needs it: without it `esp32ctl` announces the hash of the
file it sends, so a damaged file is only rejected later, as `write` (Track C measured this on hardware).
- `--sha256 HEX` (64 hex chars, normalised to lower case) is announced in `ota_begin` instead of the file's hash.
  If it differs from the file's hash, print a warning that the ESP32 will reject the image, then send it anyway.
- Skip/confirm/pending decisions keep using the file's real hash. The `hello` check uses the announced hash.
- The `esp32` role doesn't use it yet. Spec §4.8.1 and §12 (M4) name it.
- Acceptance: `esp32ctl flash bad.bin --sha256 <sha256 of the good firmware.bin>` → `ota_error sha256`, exit 1,
  `esp32ctl info` still shows the old `fw`.

## 6. Next steps

### Step 1: board
Update Track B's `STATUS` line (stale: it still says "waiting for architect re-review") and its "250 passed" line (257).
Re-read the file right before editing; change only the Track B section.

### Step 2: phase 2, laptop + real ESP32 over USB
1. Track C owns `/dev/ttyUSB0` and the ESP32. Post on the board that you want to run the conformance tests, and **wait for
   C's agreement** (or the user's) before opening the port. C's `FW READY` waits for this run, so don't wait for `FW READY`.
   The older board line "B does NOT open /dev/ttyUSB0 until C posts FW READY" was written before this was clear.
2. Ask C for a second build with a different `fw`: the board already runs `a92b660`.
3. Run from `swarm-wt-B`:
   ```bash
   PYTHONPATH=app .venv/bin/python -m swarm.esp32.cli --port /dev/ttyUSB0 --no-gpio <command>
   ```
   Cover contract §7: `info`, `ping`, `set-id DRONE_1`, `mac` (expect `8C:94:DF:60:CD:A4`), flash X → Y, `--no-confirm`
   rollback; then the same at `--ota-baud 921600` (default 460800).
4. Corrupted image: `esp32ctl flash bad.bin --sha256 <good hash>` (§5).
5. Limits on USB:
   - Every port open resets the board, and any reset rolls back an unconfirmed image. So a later `info` doesn't prove the
     30 s rule, and confirming a still-pending image on a re-run can't be tested here.
   - A USB-flashed image reports `"sha256":""`; after an OTA it reports the file's hash.
6. Fix your own bugs (failing test first). Report firmware bugs to C on the board, with the transcript.

### Step 3: before phase 3
1. Wait until Track A's M6 is merged into `automate-setup`. It provides `/etc/swarm/services.yaml`. Deploying B's tree
   earlier would replace A's app files on the drone (rsync `delete: true`).
2. `git rebase automate-setup` in `swarm-wt-B`. Likely conflict in `requirements-dev.txt`: keep both `numpy` and `pyserial`.
   Other shared files: keep both sides. Then `make lint && make test`.
3. Copy `firmware.bin` from `swarm-coord/firmware/esp32/` to `swarm-wt-B/firmware/esp32/` (gitignored).

### Step 4: phase 3 on drone1 (ask the user before starting)
Only the user does physical work. Propose each action and wait for confirmation.
1. Deploy to the drone and run the loopback test in one lock call:
   `swarm-run esp32_echo_test.py --send loopback --count 3`, after the user has fitted a GPIO14↔GPIO15 jumper. It must
   echo. Then the jumper comes off.
2. The user wires: VIN ← 5 V (**never 3V3**), common GND, TX0 → GPIO15, RX0 ← GPIO14, EN ← 1 kΩ ← GPIO23, **USB unplugged**.
3. Under one lock, the M4 acceptance in the task file (Phase 3, item 2): `esp32ctl reset --wait-hello`,
   `make flash HOST=drone1 FORCE=1`, `esp32ctl info`, corrupted image rejected and old firmware still running,
   `esp32ctl mac` = `8C:94:DF:60:CD:A4`, a second `make flash` skips, MAC in `inventory/collected/drone1.yml`,
   `make setup HOST=drone1` twice → `changed=0`, service stop/start around the flash in the journal.
4. `gpioinfo`: no line left driven.

### Step 5: finish
Follow `00_COORDINATION.md` §6: rebase, `make lint && make test`, then post `READY: track/B <sha>` with the real output on
the board and report to the user. The architect reviews and merges. You don't merge. The architect's "PHASE 1 REVIEW OK" on
the board is not merge approval.

## 7. Limits

- **Drone lock:** everything that changes or tests `drone1` goes through
  `flock -w 3600 /home/akalexsey/AI_Projects/swarm-coord/drone1.lock sh -c '<commands>'`. Not held while you write code.
- **Drone address:** use `drone1.local`, not an IP (it changed today). A shared Ansible SSH connection is tied to the old address and
  stalls plays, so set your own short `ANSIBLE_SSH_CONTROL_PATH_DIR` (e.g. `~/.ansible/cp-b`). Leave the shared one alone.
- **Unreachable drone:** it dropped off Wi-Fi several times on 2026-12-02. Follow `00_COORDINATION.md` §3: stop, release the
  lock, post ping output and time, wait. No retry loop, no power-cycle.
- **Never** make the drone unreachable over SSH (no changes to Wi-Fi, SSH or `cmdline.txt` in this task).
- **Files:** only Track B's (`00_COORDINATION.md` §4). Not `docs/**`, `README.md`, `CLAUDE.md`, the contract, or other worktrees.
  In `roles/common` only the already-made `esp32_fw` line. `Swarm_Intelligence/` may hold the user's uncommitted work: don't edit it.
- **Git:** one conventional commit per completed task, with a `Co-Authored-By` trailer naming you. Never push.
- **Flight controller:** propellers off, confirmed by the user, before any test that could arm it.
- **Leftovers:** `/tmp/role-harness-w8uvplza` and `/tmp/role-harness-zjuxke93` are old test folders. A delete was denied
  by the permission system; leave them to the user.
- **Stop and ask the user** for anything physical, anything that changes spec §1.3, any design change, and any change to the decision in §5.

## 8. Report

After each phase: commits, exact commands, real output, deviations, and what is still untested. Don't report a check you
didn't run. End with the single next action.
