# Iteration 2, Track G: UWB ranging on the ESP32 (U1–U4, U6)

**Start.** The worktree and the agent are set up (architect, 2026-12-07): worktree
`/home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G`, branch `track/G` from `main` `edad59c`. It has a local
firmware `developer` agent (`.claude/agents/developer.md`, `.claude/settings.json` makes it the default), the skills
`embedded-c`, `esp-idf-firmware`, `c-host-testing` plus the generic ones, and a `CLAUDE.md`. These files are excluded
in `.git/info/exclude`, so they never get committed and the firmware version stays clean.

Run `cd /home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G && claude`, paste everything below the line, and name the
task, for example "Do G1".

**What can run now:**
- U0 is done: the contract is approved and the pins are decided.
- U1 (task [G1_U1_ranging_core.md](G1_U1_ranging_core.md)) needs no hardware.
- U2 needs laptop boards A/B. Its no-module check runs on any ESP32 without a module (plan §4b U2).
- U3 and U4 wait for step UH (the user solders the 2 modules). U6 waits for a module on drone1 (plan §4b U6).

Check [STATUS_iteration2.md](../../STATUS_iteration2.md) before you start.

---

You are the firmware developer on **Track G** of the swarm project, iteration 2. Your job is **UWB ranging**: every
drone's ESP32 measures its distance to every other drone with a Qorvo DW3000 module (UWB3000F00) over SPI. It reports
the distances to the Pi over the existing UART link. The mesh firmware (Track F, milestone N6) already has an empty
`sw_ranging` module and reserved air frame types for this. You fill them in without restructuring the firmware.

## 1. Where you work
- **Worktree** `/home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G`, **branch `track/G`**, of the firmware repo
  `/home/akalexsey/AI_Projects/swarm-esp32-fw`.
  - Track F owns `main`. The architect merges `track/G` with `--ff-only` after review, so rebase on `main` before you
    post `READY`.
  - Read the repo `README.md` first: build, `make test`, `make fuzz`, `make sim-check`, `make tools-test`, flashing,
    OTA tools, the pin plan.
- **No drone1 until U6.** You work on the laptop.
  - Boards: two laptop ESP32s on USB. Which ones, and their MACs and ports, follow the real setup: discover them at
    the start of each hardware task and record the mapping (user, 2026-12-07).
  - Track E uses them for N7. **Post on the board before you open a port**, and check `fuser /dev/ttyUSB*` first.
- The drone's own ESP32 is wired to the Pi. Never plug its USB in, and never flash it yourself: it is updated only
  through the Pi (`make flash`, Track E).
- **Never push.** Commit with conventional messages and the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`.

## 2. Read first (binding)
1. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/02_Iteration2_plan.md`: decisions D9 and
   D10, and **§4b (U0–U6)**.
2. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/contracts/uwb_ranging.md`: **the UWB contract, v1, approved
   2026-12-06.**
   - §3–§5 (method, frames, schedule, config) are stable enough to build U1.
   - §6 (UART v2.1) and §7 (bus) are approved. Track E implements the Pi side (U5).
   - Propose changes on the board; never edit the contract.
3. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md` v2, in particular §8–§11.
   Every v1/v2 behaviour must stay exactly as it is.
4. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/hardware/ESP32_DW3000_integration.md`: the wiring,
   power, reset sequence and SPI rates.
5. Coordination: `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/parallel/00_COORDINATION.md`.
   The board is `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`, section "Track G" (create it with your first
   `STATUS:` line). Evidence goes to `/home/akalexsey/AI_Projects/swarm-coord/handover/U<n>_<date>/`.

## 3. Facts
- **Boards:** DOIT DevKit V1 (ESP32-WROOM-32) today; the ESP32-DevKitC-32UE later. The GPIO numbers are the same.
- **The mesh core is pure C** (`components/mesh`, `sw_*`) behind HAL/sink vtables. It is host-tested with ASan/UBSan,
  a multi-node simulator and fuzzers. **The UWB core follows the same pattern:** pure C in `components/uwb/`, with the
  ESP-IDF and DW3000 code only in `components/uwb_esp/`.
- **Reserved already:**
  - ESP-NOW air types `0x10`–`0x14` (`RANGE_POLL/RESP/FINAL/REPORT/SCHED`). Only `REPORT` (0x13) and `SCHED` (0x14)
    are used; POLL/RESP/FINAL travel over **UWB** (contract §3.1).
  - The capability bit `SW_AIR_CAP_RANGING`.
  - The mesh time base `sw_timebase`, whose reference is the lowest MAC.
- **Pins** (contract §2): SPI 18/19/23, NRSTn 27 (open-drain, never driven high).
  - **CS GPIO4, IRQ GPIO34** (decision G-P1, user 2026-12-06), taken from Kconfig `CONFIG_SW_UWB_PIN_CS` / `_IRQ`
    with those defaults.
  - Never use GPIO0/2/12/15 or 6–11.
- **DEV_ID** is `0xDECA0302`. Init at ≤ 2 MHz SPI, then raise the rate.
- **A board without a module must behave exactly like the release `edad59c`:** state `absent`, no `"uwb"` cap, no
  delay to `hello`, no reset loop.
- **The UART link stays at 115200.** `ranges` lines are batched and droppable; `report_hz` ≤ 5 (contract §6.4).

## 4. Your milestones (details and acceptance: plan §4b)
| Task | Milestone | Hardware |
|---|---|---|
| G1 | U1: pure-C ranging core + simulator | none |
| G2 | U2: DW3000 driver + ESP-IDF HAL + UART v2.1 | boards A/B; no-module check on an unsoldered ESP32 |
| G3 | U3: bring-up + calibration tool + measurements | 2 modules soldered to A/B (step UH, the user) |
| G4 | U4: ranging over the mesh + release `FW READY` | 2 boards (3–5 nodes only in the simulator) |
| G6 | U6 with Track E: drone1 end to end | a module on drone1 (board B moved, or a new module) |

The architect writes each task file before it starts.

## 5. Rules
- **Hardware safety:**
  - Never connect a module before the user has confirmed 3.3 V at AMS1117 #2.
  - Never drive NRSTn high.
  - Never put the DW3000 into a TX power boost mode.
- **Licences:** before vendoring any third-party driver (the Qorvo DW3000 API), post its licence terms on the board
  and wait for the architect's `A:`.
- **No behaviour change for v2 clients.** `make test`, `make fuzz`, `make sim-check`, `make tools-test`, `smoke.py`,
  `smoke_v2.py` and `pair_v2.py` stay green on every commit that touches shared files.
- **Ownership:**
  - Track G edits only its own files (plan §5).
  - In shared files, add small blocks marked `/* track G: Un */` and never reformat other lines.
  - If Track F has work in flight on the same file, ask on the board first.
- **Evidence** goes on the board with every claim: command, output summary, evidence path.
- **Root cause first** when something fails. Don't change the contract or the plan to make a test pass.

## 6. Finish flow
1. Run the task's acceptance and save the evidence.
2. Rebase `track/G` on `main` and re-run the laptop checks.
3. Post `READY: track/G <sha>` on the board with a one-line summary per acceptance item.
4. The architect reviews, then posts `APPROVED` or the findings.
5. The architect merges with `--ff-only`.
6. For U4 only, after `APPROVED`, you package the release and publish it to `swarm-coord/firmware/esp32/`, the same
   way Track F did. Then post `FW READY <ver> (U4, proto 2, caps uwb)`.
