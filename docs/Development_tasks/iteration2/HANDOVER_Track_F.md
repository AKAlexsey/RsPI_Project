# Handover: Track F (ESP32 ESP-NOW mesh firmware, milestone N6)

**State as of 2026-12-05 at about 10:30 CET.** The user asked to stop Track F after F2b items 1–2 and to update this
handover. A new LLM session, as architect or developer, can continue Track F from this file alone.

> **Check first.** The F2b developer was stopped by the user at about 10:16. Expected state:
> ```bash
> git -C /home/akalexsey/AI_Projects/swarm-esp32-fw log --oneline -1   # 4c03767 fix(mesh): a lost radio send status ...
> git -C /home/akalexsey/AI_Projects/swarm-esp32-fw status --short     # 7 modified files = the unreviewed F2b item-3 WIP (§4.1)
> pgrep -af "sim_check|hostsim"                                       # nothing running
> ```
> If any of that differs, read the new commits and the diff before you do anything else.

---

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

**Uncommitted, unreviewed (F2b item 3 WIP):** the developer had started item 3 (`peers` in numbered parts) when the
user stopped it. 7 files are modified: `components/link/{sw_fmt.c,sw_mesh_uart.c}`, `include/{sw_fmt.h,sw_mesh_uart.h}`,
`test/test_uart_v2.c`, `test/test_smoke_v2.py`, `tools/smoke_v2.py`. About 290 lines, **not tested by the architect.**
A copy is in the backup.

### 4.2 Verified numbers (architect re-runs on a clean clone of `4c03767`, 2026-12-05)
- `make test`: 2,404,444 checks, 0 failures.
- `make fuzz`: 9,234,759 checks, 0 failures.
- `make tools-test`: exit 0.
- `make sim-check` 3 runs in a row: **exit 0 in 3 of 3**, 22 PASS steps and 0 FAIL steps each (the 14 v1 steps, the v2 steps, the OTA-reboot step, `--no-mesh`, `esp32ctl`).
- Builds: `esp32dev` RAM 80,708 B (24.6 %), flash 642,359 B (31.6 %); `esp32dev_meshtest` RAM 75,844 B, flash 642,459 B. Both have 0 warnings.
- `components/ota` and `components/identity` are unchanged since `a92b660`. `tools/smoke.py` keeps its v1
  strictness.
- Worst-case lines (F2): the longest is 475 B (the v1 error echo); `rx` 277 B before `to` is added; `peer_state`
  288 B; `peers` ≤ 447 B per part.
- Earlier, on `ee11aac`: `make sim-check` exit 2 in 4 of 4 runs (the OTA-reboot step). That's fixed by `b1a213e`.

### 4.3 Milestone view (N6)
| Task | State | Needs |
|---|---|---|
| F1, F3a code, F1b, F2, F2a | done | – |
| F2b items 1–2 (§1 fixture, §1b lost-status blocker) | **done, approved** | – |
| **F2b items 3–6** (§2 `peers` parts, §3 `rx.to`, §4 `sent` at the wire, README) | **next; item 3 has an unreviewed WIP** | – |
| F3a §4.2 + F3b hardware | not started | F2b approved + **the user's go** + boards A/B |
| Release, `FW READY` | not started | F3b passed |

## 5. Next step (as soon as the user says to continue)

### 5.1 Finish F2b items 3–6 (`F2b_review_fixes_and_user_decisions.md` §2, §3, §4)
1. **Item 3, §2, `peers` in numbered parts** (contract §8.1/§8.1a, `2c422da`):
   - `"part":P,"parts":N` on every line, including `1/1`;
   - one snapshot, the same `rid` on every part, `"more"` removed;
   - order: active first, then lost, most recently seen first;
   - every line ≤ 512 B, tested with 0/1/5/16 peers;
   - `smoke_v2.py` reassembles the parts and detects a missing or duplicated part.

   **Start from the WIP in the working tree:** review it as a colleague's draft, finish it, test it, commit it.
2. **Item 4, §3, `rx.to`:** `"*"` for a broadcast, or our own id for a unicast. Field order `evt, from, to, mac, rssi,
   seq, data`. Size test.
3. **Item 5, §4, `sent` ≤ 100 ms at the wire:** wake the link task when a reply is queued (today it waits up to 20 ms
   on its UART read), and budget the write time (about 7 ms at 115200). Test at the bound.
4. **Item 6:** the README for §1b–§4, then post `STATUS … F2b done (laptop)` on the board.
5. **Green before every commit:** `make test`, `make fuzz`, `make sim-check` (**3× in a row** before the final report),
   `make tools-test`, both coverage targets, and both pio builds with 0 warnings. **Commit after each item.**

### 5.2 Architect review of F2b (§8 checklist), then ask the user for the hardware go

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
