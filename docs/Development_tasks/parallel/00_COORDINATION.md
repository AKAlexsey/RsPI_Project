# Parallel development: coordination rules

Applies to every track. Each track prompt (`A_*.md`, `B_*.md`, `C_*.md` in this folder) refers to this file.
Keep it simple: **own branch, own folder, one drone lock, one board file.**

## 1. Tracks

| Track | What | Where it works | Branch | Needs drone1? |
|---|---|---|---|---|
| A | Ansible on drone1: **M6 services** now, **M5 FC** when the FC is connected | `/home/akalexsey/AI_Projects/swarm-wt-A` (git worktree) | `track/A` | yes (lock) |
| B | **M4 Pi side**, **M8 `verify`** (done), **M7 `wifi_guard`** | `/home/akalexsey/AI_Projects/swarm-wt-B` (git worktree) | `track/B` | yes (lock) |
| C | **ESP32 firmware** (JSON lines + UART OTA with rollback) | `/home/akalexsey/AI_Projects/swarm-esp32-fw` (separate git repo) | its own `main` | no (ESP32 on laptop USB) |
| main tree | user's own work + architect (docs, reviews, merges) | `/home/akalexsey/AI_Projects/Swarm_Intelligence` | `RON_GEHECNC` | as needed (lock) |

**Iteration 2 uses tracks D (FC), E (ToF, comm, API) and F (ESP32 firmware)**, with worktrees `swarm-wt-D`/`swarm-wt-E`. See
[02_Iteration2_plan.md](../02_Iteration2_plan.md) §5 and [iteration2/](../iteration2/). Tracks A and B only finish their
iteration 1 items (M7, A6).

Start each track in its own terminal: `cd <folder> && claude --agent developer`, then paste the track prompt.
Track C has no `.claude/agents` folder, so start it with plain `claude`.

### 1.1 Status (2026-12-04 morning; the board has the live state)

| Track | Status | Next |
|---|---|---|
| A | M6, A4, A5, **A2 (`mavlink_router`, M5 complete)** merged | Queued: A6 router restart backoff (should-fix from the A2 review), after B4's drone runs |
| B | M4, M8 merged; M7 stage 1 approved (code) | **B4: M7 stage 2 on drone1 + spec 1.3.9 identity** (`B4_M7_stage2_drone.md`). Stage 3 (`enforce`) with the user |
| C | `FW READY a92b660` | Nothing until a firmware change is needed |

## 2. Coordination folder (outside all repos)

`/home/akalexsey/AI_Projects/swarm-coord/`
- `BOARD.md`: the only communication channel between tracks. **Each track edits only its own section.** In it:
  - status lines;
  - `Q:` questions for the architect or another track;
  - `READY: <branch> <sha>` when done.

  The architect answers in the same section, with `A:` lines, `APPROVED` or findings.
- `drone1.lock`: the drone lock (§3).
- `firmware/esp32/`: Track C publishes builds here (`firmware.bin`, `firmware-merged.bin`, `VERSION`, `SHA256SUMS`).

Read the whole board at the start of every work session and before every merge.

## 3. The drone lock (the only orchestration needed)

Everything that **changes drone1 or runs a test on it** goes through the lock:
```bash
LOCK=/home/akalexsey/AI_Projects/swarm-coord/drone1.lock
flock -w 3600 $LOCK sh -c 'make setup HOST=drone1 && make setup HOST=drone1'   # idempotency pair under ONE lock
flock -w 3600 $LOCK sh -c 'make deploy HOST=drone1 && ssh drone1.local "swarm-run i2c_scan.py"'
```
- Not locked: read-only `ssh drone1.local 'cat|ls|systemctl status|journalctl ...'`, `make lint`, `make test`, laptop-only work.
- `make deploy` rsyncs **your tree's** `app/` with `delete: true`, so the drone runs whatever was deployed last.
  Always deploy and test inside the same `flock` call.
- Keep the lock as short as possible. Never hold it while you write code.
- Two trees deploying to the same drone undo each other's files: the first `make setup` after another track's run
  reports changes. That is not an idempotency failure. Prove `changed=0` only with a setup pair inside ONE lock call.
- Use `drone1.local`, never an IP: the address changes between boots (`.169`, `.145`, `.146` so far).
- Give Ansible your own SSH control directory, e.g. `ANSIBLE_SSH_CONTROL_PATH_DIR=~/.ansible/cp-<track>`: a shared
  connection left over from an old address stalls plays.
- **If drone1 becomes unreachable:** stop, release the lock, and run
  `getent hosts drone1.local; ping -c3 drone1.local; arping -I wlo1 -c3 <that address>` (arping if installed).
  Post the output and the time on the board, then wait. Don't retry in a loop. Never power-cycle the drone
  yourself; the user decides. Known cause so far: the laptop loses the path to the Pi after NetworkManager logs an IP
  conflict, while the Pi itself stays up (its `swarm-linkmon` journal lines keep reaching the gateway). Wait a few
  minutes before asking the user for a power-cycle.

## 4. File ownership (to avoid merge conflicts)

**Iteration 2 (tracks D, E, F):** the ownership table in [02_Iteration2_plan.md](../02_Iteration2_plan.md) §5 replaces the one below for
new work. The rest of this file (lock, board, merge flow) still applies.

| Track | Owns (creates/edits freely) |
|---|---|
| A | `roles/services/`, `roles/fc_usb/`, `roles/mavlink_router/`, `playbooks/services.yml`, `app/swarm/{runtime,comm,tof,fc,logic}.py`, `app/scripts/fc_heartbeat.py`, `app/scripts/gripper_test.py`, their tests |
| B | `roles/esp32/`, `playbooks/esp32_flash.yml`, `app/swarm/esp32/` (new package), `app/scripts/esp32_*.py`, `tests/test_esp32*.py`, `tests/fake_esp32.py`; M8: `roles/verify/`, `playbooks/verify.yml`, `tests/test_verify*.py`; M7: `roles/wifi_guard/`, `app/swarm/wifi_guard/`, `tests/test_wifi_guard*.py`, plus one `# track B: M7` block in `playbooks/services.yml` (A-owned file, allowed by the architect) |
| C | everything in its own repo |
| architect | `docs/**`, `README.md`, `CLAUDE.md`, the spec |

**Shared files** (`site.yml`, `inventory/group_vars/drones/main.yml`, `Makefile`, `app/requirements.txt`,
`requirements-dev.txt`):
- Small edits only, kept in a clearly separated block with a comment `# track A: ...` / `# track B: ...`.
- Never reformat or reorder other lines.
- On a rebase conflict, keep both sides.

Don't touch another track's files. If you need a change there, ask on the board.

## 5. Interfaces between tracks

| Interface | Producer → consumer | Definition |
|---|---|---|
| ESP32 UART protocol v1 | C ↔ B | `docs/contracts/esp32_uart_protocol.md` (architect-owned; propose changes on the board) |
| `{{ swarm_etc }}/services.yaml` | A → B | Rendered by the `services` role: `services: [{name, devices: [..], enabled: bool}]`, from `swarm_services`. `esp32ctl flash` reads it to stop/start the services whose `devices` contain `esp32_uart`. Missing file = no services to stop. In use since M6 + M4 (verified on drone1 2026-12-03). |
| Firmware artifacts | C → B | `swarm-coord/firmware/esp32/` with `firmware.bin` (app image), `firmware-merged.bin`, `VERSION`, `SHA256SUMS`. B copies them into its tree's `firmware/esp32/` (gitignored). |

## 6. Merge flow (target branch: `RON_GEHECNC`)

**Since 2026-12-08 (user): the working and merge branch is `RON_GEHECNC`.** `automate-setup` and `master` stay as
history at `86d4edc`; nothing new is merged into them.

1. Commit on your track branch (conventional commits, `Co-Authored-By` trailer, never push).
2. When the task's acceptance passes:
   - `git fetch . RON_GEHECNC:RON_GEHECNC 2>/dev/null; git rebase RON_GEHECNC`
   - Then `make lint && make test` again.
   - Then post `READY: track/X <sha>` and the evidence summary on the board.
3. The user tells the architect. The architect reviews `git diff RON_GEHECNC...track/X`.
   - It posts `APPROVED` or numbered findings on the board.
   - If APPROVED, it merges from the main tree: `git merge --ff-only track/X`.
4. The other tracks rebase onto the new `RON_GEHECNC` at their next convenient point.

## 7. Physical hardware ownership

- **ESP32:** **wired to the Pi since 2026-12-03** (VIN ← 5 V, GND, TX0 → GPIO15, RX0 ← GPIO14, EN ← 1 kΩ ← GPIO23).
  It runs `a92b660`, id `DRONE_1`, MAC `8C:94:DF:60:CD:A4`. Update it only through the Pi (`make flash`, `esp32ctl`).
  Its USB stays unplugged; never connect USB and the Pi harness at the same time. Laptop USB work needs the user to
  disconnect it from the Pi first. (Until `FW READY` it belonged to Track C on the laptop's USB.)
- **ToF sensors / I2C:** free for the user's bench work. M6 stub services don't open devices.
- **Flight controller:** Track A (M5) once the user connects it. **Propellers removed**, always.

## 8. Escalate to the user (through your own terminal), not the board

- Anything physical: rewiring, a power-cycle, fitting a jumper, plugging/unplugging USB.
- Anything that could arm the FC (propellers off!).
- Anything that changes a decision in spec §1.3.
