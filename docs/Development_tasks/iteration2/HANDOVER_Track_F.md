# Handover: Track F (ESP32 ESP-NOW mesh firmware, milestone N6)

**N6 DONE, 2026-12-05 at about 19:30 CET: `FW READY edad59c (N6, proto 2)`.**
- **The release:** `swarm-coord/firmware/esp32/` holds `firmware.bin` (sha256 `6f4e0b7107751ea10e1962493c978d3931867e6522f87ad8a5b55950353c1b56`,
  byte-identical to the image tested on the boards), `firmware-merged.bin`, `VERSION` and `SHA256SUMS`. The old
  `a92b660` drop is in `archive/a92b660/`.
- **History after F2b:**
  - F3b hardware acceptance: PASS with findings;
  - F3c (`be9c195` `set_id` mailbox, `e955558` `ota_send.py` waits for `hello`, `f50af18` measured TX-power table,
    `edad59c` meshtest waits for `dbg_status`): approved;
  - the clean-clone gate passed: `make test` 2,816,145/0, `make fuzz` 9,234,786/0, sim-check 3/3, 0 warnings.
- **Boards:** A runs `edad59c` and is handed to Track E for N7. B is free and also runs `edad59c`.
- **For Track E:** `make flash` reads `Swarm_Intelligence/firmware/esp32/` (gitignored, inventory
  `esp32_ota_firmware_local`). Copy the four files there from the drop first.
- **2026-12-06:**
  - the user chose (a): the contract §8.1 now has the TX-power note (`2e3de44`);
  - pushed to GitHub: firmware `main` → `edad59c`, Swarm_Intelligence `automate-setup` → `2e3de44`;
  - the RSSI/TX-power measurement is agreed with the user. Distances: 1 m line of sight, 3–5 m, and through a wall.
    It needs both boards data-connected to the laptop, and board A borrowed from Track E for about 25 min.
- **2026-12-06, later:**
  - the user **dropped the RSSI/TX-power measurement** for now. New **ESP32-WROOM-32U** boards with external 2.4 GHz
    antennas replace the DOIT PCB-antenna boards in the next iteration, so measure with those;
  - nothing was flashed, and boards A/B still run release `edad59c`. Board A is back with Track E;
  - the unfinished `meshtest.py` power-sweep start is saved, unreviewed, in
    `swarm-coord/handover/RSSI_20261206/` and was reverted from the tree.
- **Next iteration, new boards (ESP32-WROOM-32U, e.g. DevKitC V4):**
  - the same firmware should run (same ESP32 chip);
  - check the flash size (4 MB, the partition table needs it) and the header pins (UWB reservation in
    `PORTS_AND_IDS.md` §5; GPIO16/17 free on WROOM);
  - check that the board has IO0 for the bootloader;
  - **never transmit without the antenna attached**;
  - then run the RSSI/TX-power characterisation (1 m / 3–5 m / through a wall, sweep 2–18 dBm, 10 s settle) and pick
    the default `tx_power_dbm` from the data.
- **Open (historical; (1) is resolved, (2) is deferred to the new boards):**
  - (1) a contract note on TX-power quantisation (driver: 2–3 dBm → 0, 19–20 → 18; the architect recommends documenting
    the effective value rather than narrowing the range);
  - (2) the RSSI/TX-power measurement with the boards ≥ 1 m apart (`meshtest.py --only power`, about 3 min).
- **Track F has no further milestone in iteration 2.** UWB ranging is a later stage (D9; pins reserved, the `ranging`
  module and the time base are ready).

**State as of 2026-12-05 evening:** F2b approved, hardware next (§5.1). Earlier note — **state as of 2026-12-05 at about 10:30 CET.** The user asked to stop Track F after F2b items 1–2 and to update this
handover. A new LLM session, as architect or developer, can continue Track F from this file alone.

> **Check first.** The F2b developer was stopped by the user at about 10:16. Expected state:
> ```bash
> git -C /home/akalexsey/AI_Projects/swarm-esp32-fw log --oneline -1   # 4c03767 fix(mesh): a lost radio send status ...
> git -C /home/akalexsey/AI_Projects/swarm-esp32-fw status --short     # 7 modified files = the unreviewed F2b item-3 WIP (§4.1)
> pgrep -af "sim_check|hostsim"                                       # nothing running
> ```
> If any of that differs, read the new commits and the diff before you do anything else.

---

## PARKED 2026-12-08 at about 13:10 CET (user): resume here
- **Track F state:**
  - N6 is released (`FW READY edad59c`);
  - N12 F4a PASS: U1/U2 accepted, and smoke_v2 is board-tolerant (`f313575`);
  - no Track F agent is running;
  - laptop boards U1/U2 are idle on release `edad59c`, ports free.
- **Repos:**
  - firmware `main` = `f313575` (not pushed: it holds Track G's unpublished UWB code with the vendored Qorvo driver;
    pushing is the user's call);
  - Swarm_Intelligence is on branch **`RON_GEHECNC`** (not `automate-setup`), docs committed, not pushed.
- **Backup:** `swarm-coord/handover/F_20261208_park/`: git bundles of both repos (all refs), copies of the board and
  this handover, SHA256SUMS.
- **Next for N12, in order:**
  1. **E3 phase 1** (Track E, laptop): the user's go is pending, and it isn't started. The prompt is in
     `N12_esp32_devkitc_antenna.md` §4;
  2. the architect reviews it, then tells the user to do **H2** (N12 §3 H2, U1 into drone1 plus GPIO24 → 1 kΩ → IO0);
  3. **E3 phase 2** on drone1, including the GPIO24 boot-pull check (N12 §4 step 5);
  4. **F4b**, the RF survey: board A plus `tools/rf_survey.py` (F4 part 0, not written yet).
- **Track G** bases G3a on firmware `main` ≥ `f313575`.

## 0. Latest (2026-12-08): N12 F4a PASS
- **The boards:**
  - U1 is `90:15:06:94:C4:BC` (by-path `usb-0:2`, CP2102N `2080a152…`);
  - U2 is `90:15:06:94:C0:C4` (`usb-0:3`, CP2102N `bcff3b28…`);
  - both are ESP32-D0WD-V3 rev 3.1 with 4 MB flash, on release `edad59c`, ids `SMOKE_U1`/`SMOKE_U2`;
  - the CP2102N serials are unique, so their by-id names work too.
- **Results:** `smoke.py` 69/0 on each, `pair_v2` U1↔U2 326/0, `smoke_v2` all but 2 checks. Evidence:
  `swarm-coord/handover/F4_20261208/`.
- **Finding:** the TX-power readback mapping is board-specific. On U1/U2: 2→2, 4→2, 5→5, 9–10→8, 11→11, 13→13,
  14→14, 20→19 dBm, which differs from the DOIT table in contract §8.1. The firmware reports the effective value
  (the contract rule holds).
- **Open:**
  - (1) the contract example wording (the user decides);
  - (2) make `smoke_v2.py`'s TX-power check tolerant of board-specific quantisation. `smoke*.py` belongs to Track G on
    `track/G` (G3a), so coordinate;
  - (3) F4b (the RF survey: external antenna against PCB) reports effective dBm and needs board A plugged in.
    `tools/rf_survey.py` (F4 part 0) isn't written yet.
- **Done after F4a:**
  - contract §8.1 now has the two boards' TX-power tables (`306dd30`, user OK);
  - `smoke_v2.py` is board-tolerant (`f313575` on firmware `main`, not pushed: max(0, R−3) ≤ eff ≤ R, monotonic, and
    status equals the reply);
  - U1/U2 `smoke_v2` 347/0.
- **Next:** U1 goes to the user for H2 once E3 phase 1 is approved (Track E, **not started** at 2026-12-08). U2 stays
  on the laptop.

## 1. The project in 30 seconds
- **swarm-pi** provisions a Raspberry Pi Zero 2W companion computer on each of 5 drones with Ansible. Each drone also
  carries an **ESP32**, wired to the Pi's UART, as the ESP-NOW mesh gateway between the drones.
- **Track F** owns the ESP32 firmware. It's a separate C repo (ESP-IDF 5.5.3 via PlatformIO, DOIT DevKit V1 /
  ESP32-WROOM-32).
- Iteration 2's goal for Track F is **N6**: mesh firmware that speaks **UART protocol v2** to the Pi, with the radio
  ready for UWB later.
- Track E (the Pi side: `swarm-comm`, milestone N7) waits for Track F's `FW READY`.

## 2. Where everything is

### 2.1 Repos and folders
| What | Path | Notes |
|---|---|---|
| Main project (Ansible, docs, Pi code) | `/home/akalexsey/AI_Projects/Swarm_Intelligence` | branch `automate-setup`. The architect edits only `docs/**`, `README.md`, `CLAUDE.md` |
| **Firmware repo (Track F)** | `/home/akalexsey/AI_Projects/swarm-esp32-fw` | its own git, branch `main`, **never pushed**. Commits go to `main` directly; there's no merge step. It has no `.claude/` folder |
| Coordination | `/home/akalexsey/AI_Projects/swarm-coord/` | `BOARD.md` (the only channel between tracks), `drone1.lock`, `firmware/esp32/` (the release drop, still holding iteration 1's `a92b660`), `handover/` (backups, evidence) |
| **Backup of this suspend** | `swarm-coord/handover/F_20261204_2133_suspend/` | see §2.4 |
| Older Track F evidence | `swarm-coord/handover/F1b_20261204/`, `F1b_wip_20261204_1555_on_148a650.patch` | historical |
| Other worktrees (not Track F) | `swarm-wt-A`, `-B` (iteration 1), `swarm-wt-D`, `-E` (iteration 2) | don't touch them. `swarm-wt-A` has an old v1 copy of the contract, so don't read the contract there |

### 2.2 Agentic configuration of the project
| File | What it holds |
|---|---|
| `Swarm_Intelligence/CLAUDE.md` | Project rules: idempotency, evidence on real hardware, never lose SSH, propellers off, commit per task, never push. The team is **architect** (Opus) and **developer** (Sonnet); the workflow is plan → implement → review → fix |
| `Swarm_Intelligence/.claude/agents/architect.md` | The architect role: plan, delegate to `developer`, review (blocker / should-fix / nit), document. **Edits only docs.** Bash is for read-only inspection. Approves nothing without command-output evidence |
| `Swarm_Intelligence/.claude/agents/developer.md` | The developer role: implement, test, commit per task, verify before claiming done. It's written for Ansible; firmware prompts tell it to ignore the Ansible parts (§6.2) |
| `Swarm_Intelligence/.claude/settings.json` | Allowed: `make`, `ansible*`, git status/diff/log/add/commit, `ssh drone1.local`. **Asks first:** `git push`, `ssh`. The default agent is `architect` |
| `Swarm_Intelligence/.claude/skills/` | For Track F: `requesting-code-review` and `verification-before-completion` (architect); `systematic-debugging`, `python-testing` and `git-workflow-and-versioning` (developer); `gpio-config` (pins). The others (`ansible-ops`, `python-packaging`, `wdio-testing`) aren't needed |
| `Swarm_Intelligence/docs/Development_tasks/parallel/00_COORDINATION.md` | Board rules: each track writes only its own section; `READY`, `APPROVED` and `LOG` lines; the drone lock |

Several LLM sessions have worked on Track F: Claude (architect + developer subagents) and a Codex architect session in
the afternoon. Their board lines are signed. Commit trailers:
- developer: `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`;
- architect docs: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

### 2.3 Binding documents (read in this order)
1. `Swarm_Intelligence/docs/Development_tasks/02_Iteration2_plan.md`: the iteration 2 plan (**binding**). The goal,
   decisions D1–D9 (D8: out of scope; D9: UWB later, on the ESP32), and milestone **N6** in §4.
2. `…/iteration2/Track_F_ESP32_mesh.md`: the N6 scope and its split into tasks.
3. **`Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md`: the Pi ↔ ESP32 contract, v1 + v2, APPROVED.** It's
   the only interface to the Pi.
   - v1 is §1–§7, and v2 (mesh) is §8–§11.
   - §8.2a has the answers to Track F's questions.
   - §8.1a/§8.2 hold the user's amendment of 2026-12-04 (`2c422da`): `peers` in numbered parts and `rx.to`.
   - §10 is the firmware-internal rules.
   - Track F never edits the contract. A change needs the user's approval, then the architect writes it.
4. `Swarm_Intelligence/docs/architecture/PORTS_AND_IDS.md`: the registry. §5 has the ESP32 pins reserved for UWB
   (SPI 18/19/23, CS 4, IRQ 34, RST 27, UART2 16/17).
5. `Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md`: §1.3.2 (the ESP32 link) and Appendix A (RF).
6. The Track F task files, in `Swarm_Intelligence/docs/Development_tasks/iteration2/`, in history order:

   | File | Task | State |
   |---|---|---|
   | `F1_N6_mesh_core.md` | F1 mesh core (ignore its §9: it compared against an old draft) | done |
   | `F3a_N6_radio_glue.md` | F3a ESP-IDF radio glue, test-only meshtest build, two-board test plan | code done, **hardware pending** |
   | `F1b_F2_uart_v2.md` | F1b engine aligned with the contract; F2 UART v2 | done (F2a fixes on top) |
   | **`F2b_review_fixes_and_user_decisions.md`** | **F2b: the sim-check blocker, `peers` parts, `rx.to`, `sent` at the wire** | **in progress: next step** |
   | `F3b_N6_hardware_release.md` | F3b hardware acceptance (single board + two boards), release, `FW READY`. §0 identifies the boards | not started |
7. The firmware `swarm-esp32-fw/README.md`: build and test, layout, the air protocol, the mesh defaults, the pin plan,
   UART protocol v2, "The `sent` budget", the hardware procedure and the two-board test sequence.
8. Live status: `Swarm_Intelligence/docs/STATUS_iteration2.md` (the N6 row), and the `## Track F` and `## Architect`
   sections of `swarm-coord/BOARD.md`.

### 2.4 Backups (`swarm-coord/handover/`)
**Latest: `F_20261205_suspend_after_F2b_1b/`**
| File | What it is | Restore |
|---|---|---|
| `swarm-esp32-fw_all.bundle` | the whole firmware repo, all refs; `main` = `4c03767`. Verified | `git clone swarm-esp32-fw_all.bundle swarm-esp32-fw` |
| `Swarm_Intelligence_all.bundle` | the whole main project, all refs. Verified | `git clone …` |
| `F2b_item3_peers_WIP_on_4c03767.patch` | the **unreviewed, unfinished** F2b item 3 (`peers` parts) work that is still in the working tree (7 files, about 290 lines) | `git apply` on `4c03767` only if the working tree was lost; review it as a draft |
| `swarm-esp32-fw_commits.txt`, `_status.txt` | `a92b660..HEAD` and `git status` at backup time | – |
| `sim-check/` | the architect's 3 × `make sim-check` runs on a clean clone of `4c03767` | evidence for items 1–2 |
| `BOARD_copy.md`, `HANDOVER_Track_F_copy.md` | copies at backup time | – |
| `SHA256SUMS` | hashes | `sha256sum -c` |

Older: `F_20261204_2133_suspend/` (the state at `ee11aac`, the 4 failing F2a sim-check logs, the hostsim debug WIP).

## 3. Decisions and standing instructions from the user (2026-12-04)
1. **N6 is split** into tasks: F1 → F3a → F1b → F2 → F2a → F2b → F3b. Each task is one developer run.
2. **The contract:** N1 was developed by another agent and approved by the user (`c002152`), and its clarifications
   are in `f4d9469`.
   - Track F never edits it.
   - The architect added the user-approved amendment in `2c422da`.
   - For future contract changes, ask the user first.
3. **`peers` is split into numbered parts, as integers:** `"part":P,"parts":N` on **every** `peers` line, including
   `1/1`. All parts come from one snapshot and carry the same `rid`. The Pi discards an incomplete set. `"more":true`
   is gone. (The user's idea was the string `"1/4"`; integers were agreed.)
4. **`rx.to`:** `"*"` for a broadcast, or our own id for a message sent only to us. Both sending modes (to an id, to
   `"*"`) are needed.
5. **Hardware needs the user's go:** no board is flashed or tested until the user says so, after the laptop review of
   F2b.
6. **Boards** (the user confirmed: laptop USB only, no Pi harness):
   - Track F owns both until `FW READY`;
   - then board A goes to Track E (N7 laptop peer, release image) and B stays free;
   - whoever uses a board posts it on the board first.
7. **Commit after every step.** The account hits 5-hour usage limits; two developer runs stopped half-way today.
8. Answer concisely, end with the single next action, and ask when unclear. The user asks "what's the progress"
   often: answer from `git log` and the file modification times, never by guessing.
9. drone1 belongs to other tracks. **Track F never needs drone1 or `drone1.lock`, and never touches the drone's ESP32**
   (MAC `8C:94:DF:60:CD:A4`).

## 4. Current state

### 4.1 Firmware commits (`swarm-esp32-fw` `main`, base `a92b660` = iteration 1 `FW READY`)
| Commits | Task | What | Review |
|---|---|---|---|
| `332549b` `1df354a` `d961a81` `3cc4511` | F1 | pure-C mesh core (air codec, peers, engine, time base, ranging stub), tests, fuzz, README | approved (laptop) |
| `c3e5b1d` `c5c544d` `a6d7faf` | F3a | F1 review fixes; `components/mesh_esp/` ESP-IDF radio glue; test-only `esp32dev_meshtest` env and `tools/meshtest.py`; `package.py` refuses meshtest | code approved; **hardware pending** |
| `148a650` `b31a2b6` `866b3fa` `b251ef5` `724bbd1` `f9e85d8` | F1b | contract defaults/ranges (dBm), air v2 (sender id in every frame), empty id = silence, lost peers stay and board swap, `dup_id`, the `peer_state` gate, `sent` correlation | approved (Codex architect, independent review) |
| `530c063` `4ca5636` `ee63509` `61157f6` `827f92a` | F2 | UART v2: commands, writers, the `sw_mesh_uart` adapter, one UART writer, v2 fuzz, hostsim with 2 peers, `smoke_v2.py`, `esp32ctl` against hostsim, README | reviewed: OK, 2 should-fix → F2a |
| `075f977` `ee11aac` | F2a | `sent` ≤ 100 ms when queued (80 ms timeout + 2 ticks); `caps` from the real mesh state (a capped 1.5 s `hello` wait) | fixes OK; its sim-check failure was fixed in F2b item 1 |
| `b1a213e` | F2b item 1 | **§1:** hostsim keeps the simulated peers' frames in flight across a device reboot. Root cause of the red sim-check: a fixture bug that threw away the peers' frames and send statuses, so a peer waited forever | **approved** (laptop step, see §4.2) |
| `4c03767` | F2b item 2 | **§1b blocker:** send statuses get their own queue (`MESH_ESP_TXS_Q_DEPTH` = 2 × `SW_CFG_PENDING_MAX`, static-asserted), and the mesh task wakes on a notification; the engine reclaims a status still missing after `SW_CFG_STATUS_LOST_MS` = 1000 ms (`tx_status_lost`; a late one counts as `tx_status_nomatch`); engine, simulator and tool tests | **approved** (laptop step, see §4.2) |
| `8fc9255` `3d3f0c4` `3875c86` `255b210` | F2b items 3–6 | `peers` in numbered parts (`part`/`parts` on every line, one snapshot); `rx.to`; `sent` ≤ 100 ms **at the wire** (engine deadline 39 ms, 2 ms UART read slice while the mesh runs, events held back while a `send` is pending); README | **approved** (laptop step, 2026-12-05) |

**Working tree:** clean at `255b210` (F2b complete).

### 4.2 Verified numbers (architect, clean clone of `255b210`, 2026-12-05)
- `make test`: 2,816,107 checks, 0 failures. `make fuzz`: 9,234,786 checks, 0 failures. `make tools-test`: exit 0.
- `make sim-check`, 3 runs in a row: **exit 0, 22 PASS and 0 FAIL steps** each.
- `esp32dev`: 0 warnings, RAM 80,708 B (24.6 %), flash 642,811 B (31.6 %). `esp32dev_meshtest`: 0 warnings, RAM
  75,844 B, flash 642,459 B.
- `components/ota` and `components/identity` are unchanged since `a92b660`.
- Worst-case lines: `peers` 454 B per part (4 parts for 16 peers); `rx` 301 B; `peer_state` 288 B; the v1 error echo
  475 B. All within the 512 B limit.
- The `sent` wire bound by model (developer): worst 95 ms over 38,640 trials, 0 above 100 ms.

### 4.3 Milestone view (N6)
| Task | State | Needs |
|---|---|---|
| F1, F3a code, F1b, F2, F2a, F2b | **done, approved (laptop)** | – |
| **F3a §4.2 + F3b hardware** | **next** | **the user's go** + boards A/B connected |
| Release, `FW READY` | not started | F3b passed |

## 5. Next step (as soon as the user says to continue)

### 5.1 Hardware acceptance (F3a §4.2 + F3b), only after the user's go
- **Boards:** A and B, connected to the laptop and identified by MAC (F3b §0).
- **Order:** single board (F3b §1), then two boards (F3a §4.2 + the F3b two-board part), then the release image back
  on both boards.
- **Watch on hardware:**
  - `tx_fail` against reachable peers, and `tx_status_nomatch`. The `sent` deadline is 39 ms, so a MAC ACK slower
    than that is reported as a failure; see §10;
  - `txs_q_drops` and `tx_status_lost`, which must stay 0;
  - `loop_gap_ms_max`, the time to `hello`, UART0 silence, and the OTA speed with the radio on.

## 6. How to start the agents

### 6.1 Architect
```bash
cd /home/akalexsey/AI_Projects/Swarm_Intelligence && claude --agent architect
```
Paste: "Read `docs/Development_tasks/iteration2/HANDOVER_Track_F.md` and continue Track F from §5." The architect
delegates to the `developer` subagent (Agent tool, `subagent_type: developer`, in the background). It never edits
firmware code itself. It re-runs the evidence itself before approving.

### 6.2 Developer prompt template (it worked for every Track F task today)
Start with:

> You are the firmware developer on Track F of the swarm project (iteration 2). This task is ESP32 firmware in C,
> NOT Ansible: ignore the Ansible-specific parts of your standing instructions (roles, make setup, drone1 runs). The
> general rules still apply: verify before you claim done, use systematic debugging (root cause first), make atomic
> commits, never push.

Then give:
- the task file path and the exact section(s) to do;
- the reading order (this file §7, the contract, the repo README and the code);
- the repo, branch and HEAD;
- the WIP note when resuming ("a colleague's unreviewed draft: review it, don't throw it away without a reason";
  for F2b: "the hostsim.c WIP is only debug counters");
- the §7 constraints;
- "commit after each item, the session may hit a usage limit";
- the board line to post;
- the exact report contents.

You can also open a plain `claude` in `swarm-esp32-fw` and paste the same prompt.

## 7. Rules for Track F
- **Laptop only**, until the user gives the hardware go. No serial port before that.
- **Boards:**
  - check the MAC with `esptool flash_id` before every flash;
  - check `fuser <port>` first;
  - use the by-path ports from F3b §0, because both boards' by-id names are the same.
- **Never** touch the drone's ESP32 or drone1.
- `components/ota` and `components/identity` stay unchanged. Every v1 command answers exactly as in contract
  §4–§5, so the v1 steps of `make sim-check` and, on hardware, `tools/smoke.py` stay green.
- `components/mesh/` is pure C11 behind HAL and sink vtables, with static buffers, built under `-Werror` with
  ASan/UBSan. The ESP-IDF code goes only in `components/mesh_esp/` and `src/`.
- Green before every commit:
  - `make test`, `make fuzz`, `make sim-check`, `make tools-test`;
  - `make -C test coverage` (mesh ≥ 90 %) and `coverage-link`;
  - `pio run -e esp32dev` and `-e esp32dev_meshtest`, both with 0 warnings.
  If `sdkconfig.defaults` changes, delete the generated `sdkconfig.esp32dev*` first.
- Never push. Never publish to `swarm-coord/firmware/esp32/` before the F3b release. Never flash a meshtest image to
  a drone.
- Board: the developer writes only in `## Track F`; the architect writes `REVIEW`, `APPROVED` and `LOG` in
  `## Architect`. Re-read `BOARD.md` right before editing it, because many agents write to it.

## 8. Review checklist (architect)
- **Contract conformance**, field by field: §3, §4, §6 (timing at the wire), §8.1, §8.1a, §8.2, §8.2a, §8.3, §9
  and §10.
- **Re-run the evidence yourself:** `make test` and `make fuzz` once, and **`make sim-check` 3 times in a row**.
  A single green run proved nothing today.
- **v1 unchanged:** `git diff --stat a92b660..HEAD -- components/ota components/identity` is empty, and every v1
  test passes.
- **Safety:**
  - received radio data is re-validated before it reaches the UART;
  - every line is 512 B or less, with a worst-case test per line;
  - `rx` and `sent` are never dropped;
  - the mesh pauses during an OTA;
  - `caps` reflects the real mesh state.
- **N6 approval** needs hardware evidence: F3a §4.2 + F3b, two boards, the OTA regression with the radio on, and a
  10-minute soak.

## 9. Later stages (after F2b)
1. **The user's go for hardware.** Boards (F3b §0):
   - A: `/dev/serial/by-path/pci-0000:00:14.0-usb-0:5:1.0-port0`, MAC `8C:94:DF:8F:36:08`;
   - B: `/dev/serial/by-path/pci-0000:00:14.0-usb-0:2:1.0-port0`, MAC `8C:94:DF:8F:48:24`.
2. **Single board** (F3b §1): the release build, `smoke.py` (v1 with the radio on), `smoke_v2.py` against the real
   board, the OTA at 460800/921600 with every fault mode and the rollback, UART0 silence, the time to `hello`, and
   `loop_gap_ms_max`.
3. **Two boards** (F3a §4.2 + F3b):
   - discovery, unicast and broadcast through UART v2, the state rate, RSSI and loss;
   - leave and re-join, and the quick-reset resync;
   - channels 1 and 13, and the TX power read-back;
   - a 10-minute soak with the heap and stack figures.
   Use the meshtest image only for telemetry. Put the release image back on both boards at the end.
4. **Release:** `make package` (it refuses a dirty, stale or meshtest build), copy the artifacts into
   `swarm-coord/firmware/esp32/`, then post `FW READY <version> (N6, proto 2)` with three lines of evidence. Update
   `STATUS_iteration2.md`.
5. **Hand board A to Track E** for N7: the release image, posted on the board. Track E flashes drone1's ESP32 through
   the Pi (`make flash`).
6. **N11 docs (architect):** the registry pin confirmation (UWB IRQ GPIO34 is final), the measured numbers in the
   architecture docs, and the spec cross-references.

## 10. Open questions and known risks
0. **The `sent` deadline is 39 ms (F2b item 5).** That's needed for `sent` ≤ 100 ms at the wire (contract §6). A unicast MAC
   ACK later than 39 ms is reported `tx_fail` (the late status is counted in `tx_status_nomatch`, never mis-attributed).
   The user decides after the hardware numbers. If late ACKs show up, the option is to raise the contract's 100 ms.
1. **Fixed (2026-12-05):** the red sim-check was a hostsim fixture bug (`b1a213e`). The same mechanism was a real
   firmware blocker, a dropped send status silencing a destination until a reboot, fixed in `4c03767` (§1b). On
   hardware, check that `txs_q_drops` and `tx_status_lost` stay 0 during the soak.
2. **Link budget:** at `state_hz` 10 with 180 B `data` and 4 peers, about 12.6 KB/s exceeds 115200 baud, so
   `uart_drops` is expected. The Pi should use `state_hz` ≤ 5 or smaller data until `link_baud` exists. That's a later
   contract item.
3. **Interpretations accepted by the architect,** to report to Track E (they're on the board):
   - beyond the budget, radio frames are refused and counted in `uart_drops`;
   - an id change is reported as `peer` lost (old id) followed by joined (new id);
   - a broadcast `send` can get `queue_full` while the board's own frame awaits its status, so the Pi retries;
   - a raw CR in `data` gives `bad_arg`;
   - if the radio fails, mesh commands answer `busy` and `caps` is `["ota"]`.
4. **TX power quantisation:** 8 dBm reads back as 7 dBm. The firmware reports the read-back value.
5. **Hardware-only risks:**
   - whether UART0 stays silent with the radio on;
   - OTA speed with the 642 KB image (compare ms per frame);
   - a brownout on laptop USB power;
   - IRAM margin during flash writes;
   - the real time to `hello` (computed: 0.5–0.7 s, capped at 1.7 s);
   - the mesh tick gap ≤ 10 ms;
   - the mesh task stack (5120 B, computed);
   - the quick-reset resync.

## 11. Status pages to keep current
- `Swarm_Intelligence/docs/STATUS_iteration2.md`: the N6 row.
- `swarm-coord/BOARD.md`: `## Track F` (developer) and `## Architect` (reviews, approvals, logs).
- This file: update §4 and the top box whenever Track F is suspended again.
