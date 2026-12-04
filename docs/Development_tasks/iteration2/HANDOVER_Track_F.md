# Handover: Track F (ESP32 ESP-NOW mesh firmware, milestone N6)

**Resume update, 2026-12-04:** the user authorized implementation and confirmed N1 is complete. The on-disk state
is ahead of the historical snapshot below: F1b items 2–6 were committed as `b31a2b6`, `866b3fa`, `b251ef5`,
`724bbd1`; item 7 has an uncommitted draft in `sw_mesh.h`/`sw_mesh.c`. A developer is completing F1b and an
independent reviewer is checking the inherited commits. The main repository's contract is now explicitly approved
and includes answers to Q1–Q4 (§8.2a/§8.3); the user-linked `swarm-wt-A` contract is an older v1 copy.
F1b is now complete and approved at **`f9e85d8`**: all five review findings fixed; independent unit tests
2,195,874 checks / 0 failures and fuzz 8,442,379 / 0; mesh coverage 99.74–100%, sim-check 14 PASS, tool tests pass.
Both firmware builds passed with zero warnings (release RAM/flash 57,524/633,283 B; meshtest 75,172/640,883 B).
F2 is in progress: a pure-C UART/mesh adapter with static queues, strict opaque JSON validation, one UART writer,
OTA pause barrier and host simulation. A second developer owns only `tools/smoke_v2.py` and its tool tests.
One spare ESP32 is connected to the laptop at `/dev/ttyUSB0` (CH340, by-id `usb-1a86_USB_Serial-if00-port0`).
The drone is reserved by another agent: no Track F drone access. Single-board UART/OTA checks can proceed after
implementation review; two-board radio acceptance and `FW READY` still require a second spare board. The concrete
hardware and release gates are in [F3b_N6_hardware_release.md](F3b_N6_hardware_release.md).

**Resume update, 2026-12-04 at 19:58 (Claude architect):**
- **F2 restarted** with one developer that owns all of F2, including `tools/smoke_v2.py`. It continues from the
  uncommitted draft on `f9e85d8`. Laptop only. Don't start a second F2 developer.
- **Contract check:** the contract is approved (`c002152`, `f4d9469`), and §8.2a/§8.3 answer Q1–Q4 the same way as
  the firmware choices. Gaps raised with the user:
  - (a) `peers` as one line exceeds 512 B above about 5 peers. Firmware choice: several `peers` lines with
    `"more":true`, pending the user's decision;
  - (b) `rx` has no unicast/broadcast indicator;
  - (c) `state_hz` 10 with 180 B `data` exceeds 115200 for 4 peers, so `uart_drops` is expected.
- The UWB IRQ pin is aligned to GPIO34 (registry) in the firmware README by F2.
- **Two spare boards attached (20:00):** A = `ttyUSB0` (MAC `8C:94:DF:8F:36:08`), B = `ttyUSB1` (MAC
  `8C:94:DF:8F:48:24`). Use the by-path names in [F3b §0](F3b_N6_hardware_release.md), not by-id (shared CH340 id).

Written by the architect on **2026-12-04 at 15:55 CET**, when the user asked to suspend. A new LLM session, as
architect or developer, can pick up Track F from this file alone. All the context is linked here.

> **Check first that the snapshot below is still current.** A developer agent was running F1b when this file was
> written. The user was asked to stop it, but it may have committed more first. Run
> `git -C /home/akalexsey/AI_Projects/swarm-esp32-fw log --oneline a92b660..HEAD` and
> `git -C /home/akalexsey/AI_Projects/swarm-esp32-fw status --short`, and compare them with §4.

---

## 1. What the project is (30 seconds)
- **swarm-pi** provisions a Raspberry Pi Zero 2W companion computer on each of 5 drones with Ansible.
- Each drone also has an **ESP32**, wired to the Pi's UART. It is the ESP-NOW mesh gateway between the drones.
- **Track F** owns the ESP32 firmware. It's a separate C repo (ESP-IDF 5.5.3 via PlatformIO). Iteration 2's goal for
  Track F is **N6**: ESP-NOW mesh firmware that speaks **UART protocol v2** to the Pi and is ready for UWB later.
- Track E (Pi side, `swarm-comm`, milestone N7) waits for Track F's `FW READY`.

## 2. Where everything is

### 2.1 Repos and folders
| What | Path | Notes |
|---|---|---|
| Main project (Ansible, docs, Pi code) | `/home/akalexsey/AI_Projects/Swarm_Intelligence` | branch `automate-setup`. The architect works here (docs only) |
| **Firmware repo (Track F)** | `/home/akalexsey/AI_Projects/swarm-esp32-fw` | its own git, branch `main`. Track F commits here directly; there's no merge step. It has **no `.claude/` folder** |
| Coordination folder | `/home/akalexsey/AI_Projects/swarm-coord/` | `BOARD.md` (the only channel between tracks), `drone1.lock`, `firmware/esp32/` (the release drop), `handover/` (WIP patches) |
| Other worktrees (not Track F) | `swarm-wt-A`, `swarm-wt-B` (iteration 1), `swarm-wt-D`/`-E` (iteration 2) | don't touch them |

### 2.2 Agentic configuration of the project
| File | What it holds |
|---|---|
| `Swarm_Intelligence/CLAUDE.md` | Project rules: idempotency, evidence on real hardware, never lose SSH, propellers off, commit per task, never push. The team is **architect** (Opus) and **developer** (Sonnet) |
| `Swarm_Intelligence/.claude/agents/architect.md` | Architect role: plan, delegate, review (blocker / should-fix / nit), document. **Edits only `docs/**`, `README.md`, `CLAUDE.md` and the spec.** Bash is for read-only inspection |
| `Swarm_Intelligence/.claude/agents/developer.md` | Developer role: implements and verifies. It's written for Ansible. For firmware work, the prompt tells it to ignore the Ansible parts (see §6) |
| `Swarm_Intelligence/.claude/settings.json` | Permissions: `make`, git status/diff/log/add/commit allowed; **`git push` and `ssh` ask**. The default agent is `architect` |
| `Swarm_Intelligence/.claude/skills/` | `ansible-ops`, `git-workflow-and-versioning`, `gpio-config`, `python-packaging`, `python-testing`, `requesting-code-review`, `systematic-debugging`, `verification-before-completion`, `wdio-testing`. For Track F the useful ones are: `requesting-code-review` and `verification-before-completion` (architect); `systematic-debugging`, `python-testing` (the tools) and `git-workflow-and-versioning` (developer); and `gpio-config` (pin plan) |

### 2.3 Binding documents (read in this order)
1. `Swarm_Intelligence/docs/Development_tasks/02_Iteration2_plan.md`: the iteration 2 plan (**binding**). The goal,
   decisions D1–D9 (D8: what's out of scope; D9: UWB later, on the ESP32), and milestone **N6** in §4.
2. `Swarm_Intelligence/docs/Development_tasks/iteration2/Track_F_ESP32_mesh.md`: the full N6 scope and the split into
   F1/F2/F3.
3. `Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md`: **the Pi ↔ ESP32 contract, v1 + v2.** It's the only
   interface to the Pi.
   - v1 is §1–§7, and v2 (mesh) is §8–§11. §10 is the firmware-internal rules that bind Track F.
   - The user said on 2026-12-04 that the specification is ready. The header line still says "v2 draft for the
     user's approval" (see §7).
4. `Swarm_Intelligence/docs/architecture/PORTS_AND_IDS.md`: the registry. Its §5 lists the ESP32 pins reserved for
   UWB.
5. `Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md`: the iteration 1 spec. For Track F only §1.3.2
   (the ESP32 link) and **Appendix A** (RF: a fixed channel at a band edge, reduced TX power) matter.
6. `Swarm_Intelligence/docs/Development_tasks/parallel/00_COORDINATION.md`: the board rules, the drone lock, the merge
   flow.
7. The Track F task files, all in `Swarm_Intelligence/docs/Development_tasks/iteration2/`:
   - `F1_N6_mesh_core.md`: F1, the mesh core. **Ignore its §9 table**, which compared against an old draft.
   - `F3a_N6_radio_glue.md`: F3a, the radio glue, the test build and the hardware test plan.
   - `F1b_F2_uart_v2.md`: **F1b and F2. Your next work.**
8. The firmware's own `swarm-esp32-fw/README.md`: build and test, layout, the air protocol, mesh behaviour and
   defaults, the pin plan, the hardware procedure, and the two-board radio test sequence.
9. The live status: `Swarm_Intelligence/docs/STATUS_iteration2.md` and the `## Track F` and `## Architect` sections of
   `swarm-coord/BOARD.md`.

## 3. Standing instructions from the user (this session)
- **Don't develop or edit the N1 contracts** (`docs/contracts/*`). Another agent owns them.
  - Track F only reads the contract and implements it.
  - A gap goes on the board as a `Q:`, and the firmware continues with a stated, reversible choice.
- Before the user called the contract ready, only contract-independent work was allowed. Now (2026-12-04) the contract
  is ready, and F1b and F2 are unblocked.
- **Suspended at 15:55 on 2026-12-04:** finish nothing further and **don't start F2** until the user says to continue.
- Ask the user when something is unclear. Keep answers concise. End each answer with the single next action.
- The account hits usage limits. One run of F1 stopped half-way. **Commit after every step** so an interruption loses
  little.

## 4. State at 15:55 on 2026-12-04

### 4.1 Firmware commits (`swarm-esp32-fw` `main`, none pushed)
| Commit | Task | What | Review |
|---|---|---|---|
| `a92b660` | iteration 1 (Track C) | v1 firmware: JSON lines, UART OTA, rollback. Published as `FW READY a92b660` | done |
| `332549b` | F1 | pure-C mesh core: air codec, peer table, engine, time base, ranging stub | **approved** (laptop step) |
| `1df354a` | F1 | tests: codec, peers, engine, multi-node simulator, fuzzing, coverage | approved |
| `d961a81` | F1 | `src` REQUIRES mesh | approved |
| `3cc4511` | F1 | README: air protocol, mesh defaults, pin plan | approved |
| `c3e5b1d` | F3a | F1 review fixes: `dup_id` reported once per (MAC, id); a comment fix | **approved** (laptop step) |
| `c5c544d` | F3a | `components/mesh_esp/`: the ESP-IDF radio glue (Wi-Fi STA, country, channel, TX power, ESP-NOW, rx/cmd queues, mesh task) | approved |
| `a6d7faf` | F3a | test-only `env:esp32dev_meshtest`, `tools/meshtest.py`; `package.py` refuses meshtest images | approved |
| `148a650` | **F1b** | item 1: contract §8.1 defaults and ranges, TX power in dBm, timeout/announce cross-check | **not reviewed** |

**Uncommitted F1b work-in-progress** (item 2: the sender id in every frame header, air version 2):
- files: `components/mesh/include/sw_air.h`, `include/sw_mesh.h`, `sw_air.c`, `sw_mesh.c`, `test/test_mesh_air.c`,
  `test/test_mesh_fuzz.c` (about 200 lines changed);
- a snapshot is saved as
  `/home/akalexsey/AI_Projects/swarm-coord/handover/F1b_wip_20261204_1555_on_148a650.patch`. Apply it with
  `git apply` on `148a650` if the working tree was lost;
- it's **unverified**. Treat it as a colleague's draft: review it, run the tests, then finish or redo it.

### 4.2 Verified numbers (at `a6d7faf`, re-run by the architect)
- `make test`: 2,042,790 checks, 0 failures.
- `make fuzz`: 1e6 + 1e6 + 1e5 iterations in about 2.5 s, 0 failures.
- `make sim-check`: 14 PASS, 0 FAIL. That's the v1 conformance against the host simulator.
- Mesh line coverage: 99.6–100 %.
- `pio run -e esp32dev`: 0 warnings, RAM 52,932 B, flash 631,539 B. Wi-Fi accounts for the growth from F1's
  194 KB.
- `-e esp32dev_meshtest`: 0 warnings.
- `components/link`, `ota` and `identity` are **unchanged** since `a92b660`.

### 4.3 Milestone view (N6 = F1 → F3a → F1b → F2 → F3b)
| Task | State | Needs |
|---|---|---|
| F1 mesh core | done, approved | – |
| F3a radio glue + test build | code done, approved; **hardware part (§4.2 of F3a) pending** | 2 ESP32 boards on the laptop |
| **F1b** engine ↔ contract | **in progress: item 1 of 9 committed, item 2 WIP** | – |
| F2 UART v2 | not started (the task is written) | F1b |
| F3b two-board test through UART v2, OTA regression, release, `FW READY` | not started | F2 + 2 boards |

Estimate of what's left:
- F1b: about 30–45 min of agent time;
- F2: about 1–1.5 h;
- hardware (F3a + F3b): about 1 h with the boards;
- release: short.

## 5. Next steps, in order (only after the user says to continue)
1. **Re-check the state** (the box at the top).
2. **Finish F1b** (`F1b_F2_uart_v2.md`, the "F1b" section, items 2–9). Start a developer with the prompt in §6 and the
   resume note (WIP, patch path).
3. **Architect reviews F1b**, with the §8 checklist. Then post `APPROVED` on the board and update
   `STATUS_iteration2.md`.
4. **F2**: same file, the "F2" section, one developer run.
5. **Architect reviews F2.**
6. **Hardware**, when the user has attached two boards and named their ports (neither may be wired to a Pi):
   - the F3a §4.2 sequence. It's in the firmware README under "Two-board radio test (F3a, spec 4.2)", and the F3a
     report gave it as a script;
   - then F3b: the same mesh checks through UART v2 instead of the `dbg_*` build, plus the OTA regression;
   - put the release image back on both boards at the end.
7. **Release (F3b):** run `make package`, which refuses dirty, stale and meshtest builds, and copy
   `firmware.bin`, `firmware-merged.bin`, `VERSION` and `SHA256SUMS` into `swarm-coord/firmware/esp32/`. Then post
   `FW READY <version> (N6, proto 2)` on the board with a three-line evidence summary. Track E then flashes drone1
   through the Pi.

## 6. How to start the agents

### 6.1 Architect (coordinates, reviews, writes docs)
```bash
cd /home/akalexsey/AI_Projects/Swarm_Intelligence && claude --agent architect
```
Paste: "Read `docs/Development_tasks/iteration2/HANDOVER_Track_F.md` and continue Track F from §5." The architect
delegates to the `developer` subagent (Agent tool, `subagent_type: developer`, in the background) and never edits
firmware code itself.

### 6.2 Developer prompt template (what worked this session)
The developer agent is Ansible-oriented, so each firmware prompt starts with this paragraph:

> You are the firmware developer on Track F of the swarm project (iteration 2). This task is ESP32 firmware in C,
> NOT Ansible: ignore the Ansible-specific parts of your standing instructions (roles, make setup, drone1 runs). The
> general rules still apply: verify before you claim done, use systematic debugging, make atomic commits, never push.

Then give:
- the task file path and the section to do ("ONLY F1b" / "ONLY F2");
- the binding inputs, in reading order;
- the repo path and the HEAD;
- the constraints in §7 of this file;
- "commit each step as soon as its checks pass";
- the board line to post;
- the exact report contents.

For a resume, add the WIP note: "Work on disk is a colleague's draft: review it, don't throw it away without a
reason".

Alternative: open a plain `claude` in `swarm-esp32-fw` (there's no agents folder there) and paste the same prompt.

## 7. Rules for Track F (from the task files; all still apply)
- **Laptop only** until the hardware step.
  - Never open a serial port without the user naming the ports and confirming the boards aren't wired to a Pi.
  - **Never touch the drone's ESP32.** It's updated only through the Pi (`make flash`, Track E).
  - Track F never needs drone1 or `drone1.lock`.
- `components/link/`, `components/ota/` and `components/identity/` keep their v1 behaviour. Every v1 command must
  answer exactly as before. `make sim-check` and, on hardware, `tools/smoke.py` prove it.
- `components/mesh/` is pure C11 with no ESP-IDF calls, behind HAL and sink vtables, with static buffers, built
  under `-Werror` with ASan/UBSan. The ESP-IDF code goes only in `components/mesh_esp/` and `src/`.
- Before any commit, these stay green:
  - `make test`, `make fuzz`, `make sim-check`, `make -C test coverage` (mesh ≥ 90 %) and the tools tests (the
    `tools-test` target);
  - `pio run -e esp32dev` and `-e esp32dev_meshtest`, both with 0 warnings.
  If `sdkconfig.defaults` changes, delete `sdkconfig.esp32dev` and the meshtest one before building.
- Commits: conventional and atomic, with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>` (as
  used so far). **Never push.**
- Never publish to `swarm-coord/firmware/esp32/` before the F3b release. Never flash a meshtest image to a drone.
- Board: write only in the `## Track F` section, and re-read it right before editing, because other agents write to
  the same file. The architect writes `APPROVED` and `LOG` lines in `## Architect`.

## 8. Review checklist for the architect (F1b, F2)
- **Contract conformance**, field by field against §3, §4, §8.1, §8.2, §8.3, §9 and §10: the names, ranges, defaults,
  reasons and timing (§6).
- **v1 unchanged:** `git diff --stat a92b660..HEAD -- components/link components/ota components/identity` (F2 will
  change `link`; check that every v1 test still passes unchanged), plus `make sim-check`.
- **Safety:**
  - received radio data is re-validated as one JSON object before it reaches the UART (F2 item 3);
  - every line is 512 bytes or less, with a test per event;
  - `rx` and `sent` are never dropped;
  - the mesh pauses during an OTA.
- **Robustness:** the fuzz covers the v2 commands and random air frames, and coverage stays ≥ 90 %.
- **Evidence:** re-run `make test` and `make fuzz` yourself. Don't approve on the report alone.
- **Hardware:** never approve N6 without the two-board run, the OTA regression with the radio on, and evidence from
  both.

## 9. Open questions and known risks
1. **Contract gaps**, posted on the board for the contract's owner (`## Architect`, 2026-12-04). The firmware goes
   ahead with the choice in brackets, and each is reversible:
   - Q1: the mesh during an OTA [paused];
   - Q2: `peer_timeout_ms` < 2 × `announce_ms` [`bad_arg` with `field: "peer_timeout_ms"`];
   - Q3: `dup_id` against a lost peer [a board swap replaces the entry];
   - Q4: the `peer_state` gate uses the receiver's own `state_hz`.
2. **The contract header still says "draft".** The contract's owner should flip it. Track F doesn't edit it.
3. **The UWB IRQ pin.** The registry (`PORTS_AND_IDS.md` §5) and contract §10 say **GPIO34**. The firmware README
   (F1) says **GPIO35**. Both work (input-only, external pull). Recommendation: align the firmware README to GPIO34
   in F2 or F3b, unless the user decides otherwise.
4. **TX power quantisation:** 8 dBm reads back as 7 dBm. F2 reports the read-back value (F2 item 11).
5. **Hardware-only risks** (from F3a):
   - whether UART0 stays silent with the radio on;
   - OTA speed with the larger image (compare ms per frame);
   - a brownout on laptop USB power at Wi-Fi TX peaks;
   - IRAM margin while writing flash during an OTA;
   - the resync after a peer resets faster than `peer_timeout_ms`.
6. **Hardware needed from the user:** two spare ESP32 boards on the laptop's USB (a DOIT DevKit V1 or any
   ESP32-WROOM; no WROVER, because UART2 is on GPIO16/17). None was attached on 2026-12-04.

## 10. Status pages to keep current
- `Swarm_Intelligence/docs/STATUS_iteration2.md`: the N6 row.
- `swarm-coord/BOARD.md`: the `## Track F` section (developer) and `## Architect` (approvals, logs).
- This file: update §4 when you suspend again.
