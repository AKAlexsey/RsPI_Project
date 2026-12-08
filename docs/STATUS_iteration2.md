# swarm-pi iteration 2: status

Last updated: **2026-12-07 evening** (U2 and U5 merged; work parked). **Start with [HANDOVER_2026-12-07.md](HANDOVER_2026-12-07.md).** Iteration 1 handover: [STATUS.md](STATUS.md).

- Binding plan: [02_Iteration2_plan.md](Development_tasks/02_Iteration2_plan.md). It holds the goal, the decisions
  D1–D9 and every milestone's acceptance.
- Track context for the agents (tracks **D, E, F**): [iteration2/](Development_tasks/iteration2/).
- Live coordination: `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`.

## Goal in one line
Integrate all systems and build the basic functions:
- an API over the services (`drone.fc`, `drone.esp32`, `drone.tof`);
- a first program that controls speed, direction and altitude with velocity, flown indoors;
- tested along the way: parameter management, collision avoidance, the mesh and the gripper.

## Prerequisites (iteration 1 finish, tracks A and B)

| Item | Owner | Status |
|---|---|---|
| M7 stage 2 on drone1 + spec §1.3.9 identity (task B4) | B | **Done, merged** (2026-12-04) |
| M7 stage 3: `enforce` test (user at the drone, propellers off) | B + user | After B4 |
| A6: mavlink-router restart backoff + start on FC plug-in | A | Queued (after B4's drone runs) |
| Docs update after M7 (spec §8, README, architecture, configuration, port and id registry) | architect | After M7 |

## Milestones

| # | Milestone | Track | Depends on | Status |
|---|---|---|---|---|
| N1 | Data contracts: bus v1, ESP32 UART v2, port/id registry | architect | – | **Done** (user approved 2026-12-04): [swarm_bus.md](contracts/swarm_bus.md), [esp32_uart_protocol.md](contracts/esp32_uart_protocol.md) §8–§11, [PORTS_AND_IDS.md](architecture/PORTS_AND_IDS.md) |
| E0 | Bus command channel (request/reply helper) | E | N1 | **Done, merged** (2026-12-04): `291ef4a` on `automate-setup` (rebased `2029b08`, code identical). `swarm.bus` `CommandServer`/`CommandClient`, typed errors, `<ns>.service` health, `bus_cmd.py`. Deploy pair changed=2/0, verify 94 PASS 0 FAIL, `kill -9` of `swarm-tof` → restarted, ping OK. Task: [E0_bus_command_channel.md](Development_tasks/iteration2/E0_bus_command_channel.md). **N3 is unblocked** |
| N2 | ArduPilot parameter management (`fc-params` + role) | D | N1, Matek install | **N2a DONE on drone1 (2026-12-04 21:15)**, architect-approved on hardware evidence; **merged into `automate-setup` `10e6aef` (21:35, with track/B)**. FC now `FENCE_ALT_MAX` 1.5, `WP_SPD` 0.5 (ArduCopter 4.7.3). N2b waits for the fence semantics, the gripper output and the Matek |
| N3 | `swarm-fc` real service + safety layer + control mode (`swarm-control`) | D | N1, N2, E0 | **D3 DONE, merged 2026-12-05** (`e561edb`). Telemetry, built-in bus commands, `fc_control` role and read-only acceptance are complete. Hardware evidence: `swarm-coord/handover/D3_after_N4_20261205/REPORT.txt`; review: `swarm-coord/handover/D3_review_20261205/REVIEW.txt`. **Next: D4** commands and safety layer: [D4_N3_fc_commands.md](Development_tasks/iteration2/D4_N3_fc_commands.md) (2026-12-08). **D4 DONE, merged 2026-12-08** (`8c639f2`, ff into `RON_GEHECNC`, not pushed): lease, `set_velocity`/`set_altitude`/`hold`/`gripper`, safety rules 1–5, setpoint stream, `fc.status.lease`, `fc.service.sent`, `fc_cmd_check.py`. Laptop: lint 0, 2020 passed / 1 skipped, new modules 100 %. drone1: setup pair changed=0, `fc_cmd_check.py` 16/16 PASS, `kill -9` → restart ~2 s, verify 118 PASS 0 FAIL, 0 setpoints / 0 gripper sent. Evidence `swarm-coord/handover/D4_20261208/`. GUIDED path proven with the fake FC only (first real test: N10). **D5** (`swarm-control`, `make services CONTROL=`): [task](Development_tasks/iteration2/D5_N3_control_mode.md); phase 1 (laptop) approved 2026-12-08 on `track/D` `dcda634` (2087 passed / 1 skipped, lint 0, new modules 100 %); phase 2 on drone1 (user `sudo` steps) next, before H2 The GUIDED path is proven only with the fake FC until the Matek gives a position (N10). Then D5 |
| N4 | `swarm-tof` real service (frames, sectors, health) | E | N1, E0 | **Done, merged** (2026-12-05): `9bed170`. Runtime config `/etc/swarm/tof.yaml` (role `tof`, pose per sensor, contract §5.1). drone1: setup pair changed=5/0, verify 108 PASS 0 FAIL, `kill -9` → restarted, `bottom` enabled → `missing`, no crash. Rates per sensor (5 sensors, 4×4@15): 9.9 Hz at 400 kHz, 15.1 Hz at 1 MHz (i2c stays 400 kHz for now). **Deferred (user):** hand, flat-wall and zone-order calibration until the sensors are mounted. [N4 plan](Development_tasks/iteration2/N4_tof_service.md) |
| N5 | Collision avoidance (`OBSTACLE_DISTANCE`) | D | N2, N3, N4 | Not started |
| N6 | ESP32 ESP-NOW mesh firmware, UWB-ready | F | N1 | **DONE 2026-12-05: `FW READY edad59c` (N6, proto 2)** in `swarm-coord/firmware/esp32/` (firmware.bin sha256 `6f4e0b71…1b56`, identical to the image tested on boards A/B). Evidence `swarm-coord/handover/F3b_20261205/`, `F3c_20261205/`. Board A handed to Track E for N7. Contract TX-power note done (`2e3de44`); RSSI/TX-power measurement deferred to the new ESP32-WROOM-32U boards (external antennas), next iteration |
| N7 | `swarm-comm` real service (UART v2) | E | N1, N6 `FW READY` | **Done, merged** (2026-12-06): `3bddee9`. drone1 ESP32 on `edad59c`; namespace `esp32`; mesh both ways with laptop board B (`LAPTOP_A`); state v1 broadcast at about 5 Hz with real fc data; `drone.esp32` read on hardware (N8b hardware check done); EN reset and `kill -9` survived; setup pair 2/0; verify 118 PASS 0 WARN 0 FAIL. Should-fix open: new package dirs + `__pycache__` change dir mtimes (app_deploy `--omit-dir-times`). [N7 plan](Development_tasks/iteration2/N7_swarm_comm.md) |
| N8 | API library `swarm.api` (`fc`, `tof`, `esp32`) | E | N1 (+ N3, N4, N7) | **N8a done, merged** (2026-12-05): `f01f323`. `Drone()` with `fc` (typed reads, `control()` lease) and `tof` (obstacles, health, frames, body-frame points); `api_read.py`; `tests/fake_services.FakeFc` (contract §4.2, reusable by Track D). drone1: deploy pair 2/0, live ToF reads, `kill -9 swarm-tof` → stale → recovered. **N8b done, merged** (2026-12-05, laptop): `066c92e`, `drone.esp32` (link, peers with state v1, send/broadcast/wait_tx, callbacks), `FakeEsp32`; 1184 tests. **Open:** fc writes on drone1 after D4, `drone.esp32` hardware acceptance with N7. [N8a plan](Development_tasks/iteration2/N8a_api_core_fc_tof.md) |
| N9 | Servo/gripper through the API | D | N2, N3, N8 | Not started |
| N10 | First velocity program (indoor: 0.5 m/s, 1.5 m) | D | N3, N5, N8 | Not started |
| N12 | ESP32-DevKitC + external antenna on drone1, bootloader flashing | E (E3), F (F4), user (H1, H2) | N6, N7 | **Planned 2026-12-08:** [N12_esp32_devkitc_antenna.md](Development_tasks/iteration2/N12_esp32_devkitc_antenna.md). E3 phase 1 and F4 part 0 can start now (laptop). **H1 done 2026-12-08:** U1 on `usb-0:2`, U2 on `usb-0:3` (board A to plug in before F4b). **F4a PASS 2026-12-08** (one documented finding): U1 = `90:15:06:94:C4:BC` (usb-0:2), U2 = `90:15:06:94:C0:C4` (usb-0:3), ESP32-D0WD-V3, 4 MB, release `edad59c`, smoke 69/0 each, pair_v2 U1↔U2 326/0. Finding: TX-power readback mapping differs from the DOIT boards (2→2, 20→19), so the contract's example table and smoke_v2's table are board-specific (the user decides the wording; the smoke_v2 tolerance goes to Track G, G3a). Evidence `swarm-coord/handover/F4_20261208/`; smoke_v2 board-tolerant `f313575` (U1/U2 347/0). **PARKED 2026-12-08 13:10** (user): next E3 phase 1 (not started) → H2 → E3 phase 2 → F4b; backup `swarm-coord/handover/F_20261208_park/` |
| N11 | Integration, verify, docs | all | all | **Docs done** (2026-12-07); end-to-end check waits for mounted sensors, D4 and U6 |
| U0 | UWB contract + pin decision G-P1 | architect + user | – | **Done** (user, 2026-12-06): [uwb_ranging.md](contracts/uwb_ranging.md) v1 approved, merged as UART v2.1 §12 and bus §8. G-P1: CS GPIO4, IRQ GPIO34. Drones only, pairwise slots, 5 Hz, information only |
| U1 | UWB ranging core, pure C + simulator (the only 3–5-node proof for now) | G | U0 | **APPROVED 2026-12-07** on `track/G` `d77f891`, merged into firmware `main`. S1–S6 pass (S1 max 5.2 mm, S2/S5 RMS 33 mm, S3/S4 0 collisions); coverage ≥ 99 %; pio 0 warnings. [G1_U1_ranging_core.md](Development_tasks/iteration2/G1_U1_ranging_core.md) §9 |
| U2 | DW3000 driver + HAL; boards without a module behave like `edad59c` | G | U1 | **APPROVED 2026-12-07** on `track/G` `292b134` (boards A/B and drone1, no module; drone1 restored to `edad59c`). Merged into firmware `main` 2026-12-07 (user OK), not pushed. [Results](Development_tasks/iteration2/G2_U2_dw3000_driver.md) §8–§12 |
| UH | Solder the 2 modules to laptop boards A/B | **user** | – | Whenever ready; blocks only U3. Board B is N7's peer: post before taking it |
| U3 | Bring-up + calibration (1/3/5 m) | G + user | U2, UH | **G3a (preparation) ready to start, laptop only**: [G3_U3_bringup_calibration.md](Development_tasks/iteration2/G3_U3_bringup_calibration.md). G3b waits for UH |
| U4 | Two-node ranging + phantom-slot test, UART v2.1, `FW READY` | G | U3 | Waiting for UH |
| U5 | Pi side: `esp32.ranges`, `drone.esp32.ranges`, `uwb_config`, verify | E | U0, N7 (U4 for hardware) | **Done** (merged `7fe35c1`, 2026-12-07): fakes + drone1 back-compat with `edad59c` (setup 2nd run changed=0, verify 0 FAIL / 3 UWB WARN). Real ranges are checked in U6 |
| U6 | End to end on drone1 | G + E + user | U4, U5, a module on drone1 | Waiting: board swap (B → drone1) or a 3rd module, user's choice at U6 |
| U7 | Multi-node on hardware (≥ 3 nodes) | G + user | U4, ≥ 3 modules | Later; not an iteration 2 blocker |

## Tracks

| Track | Context file (paste into a new agent) | Worktree / branch | Queue |
|---|---|---|---|
| D: FC | [Track_D_FC.md](Development_tasks/iteration2/Track_D_FC.md) | `swarm-wt-D` / `track/D` (created at start) | N2 → N3 → N5 → N9 → N10 |
| E: ToF, comm, API | [Track_E_ToF_Comm_API.md](Development_tasks/iteration2/Track_E_ToF_Comm_API.md) | `swarm-wt-E` / `track/E` (created at start) | E0 → N4 → N8 → N7 → U5 |
| F: ESP32 firmware | [Track_F_ESP32_mesh.md](Development_tasks/iteration2/Track_F_ESP32_mesh.md) | `swarm-esp32-fw` / `main` | N6 = F1 → F2 → F3 |
| G: UWB ranging | [Track_G_UWB.md](Development_tasks/iteration2/Track_G_UWB.md) | `swarm-esp32-fw-wt-G` / `track/G` (created 2026-12-07, local firmware `developer` agent) | U1 → U2 → U3 → U4 → U6 |
| A, B (iteration 1) | `parallel/` prompts | `swarm-wt-A`, `swarm-wt-B` | B: M7 (B4, stage 3); A: A6. Then retired |
| architect | (this session) | main tree / `RON_GEHECNC` (working branch since 2026-12-08, user) | N1 → reviews, merges → N11 docs |

drone1 is shared through the lock. Track F needs no drone until `FW READY`.

## Decisions (summary; full text in the plan §2)
- **D1:** control mode `pilot` (default; you arm and switch to `GUIDED`, and switching out takes control back) or
  `follower` (the program may switch to `GUIDED`). Inventory default; changeable on the Pi; fleet-wide with one
  command. No automatic arming.
- **D2:** API = client library over the services, namespaces `fc`, `esp32`, `tof`.
- **D3:** parameter management = an on-demand tool plus an Ansible role, MAVLink component 194.
- **D4:** Matek 3901-L0X on the FC; the Pi reads only the results.
- **D5:** limits configurable; indoor defaults 0.5 m/s and 1.5 m, enforced on the Pi and by FC parameters.
- **D6:** test site indoors (the flat).
- **D7:** the servo is in iteration 2.
- **D8:** out of scope: UWB, device simulation, follower logic, automatic takeover, mesh stop/land, the outdoor
  profile, the golden image (last stage). Follower takeover is manual (ELRS model match plus the goggles channel).
- **D9:** UWB goes on the ESP32: UWB3000F00 (DW3000) on SPI.
- **D10 (2026-12-06):** UWB ranging joins iteration 2 as Track G (amends D8). Distances are information only; no
  positioning and no control use.

## Hardware checklist (user)

| Item | For | Status |
|---|---|---|
| Matek 3901-L0X on an FC UART (tell Track D which SERIALx) | N2b, N5, N10 | Later, possibly in stages (user 2026-12-04). N2 ships a disabled placeholder set for it |
| Second ESP32 on the laptop's USB (mesh peer) | N6, N7 | **Available** (user 2026-12-04): Track F's two laptop boards (by-path ports); N7 shares them with Track F through the board |
| Final drone power wiring | indoor flights (N5, N10) | On hold (iteration 1 STATUS) |
| Propeller guards (recommended indoors) | indoor flights | Open |
| GPS on the FC | not needed indoors | Optional |
| ToF sensor 6 (mux channel 5) | optional | Missing |
| 2× UWB3000F00 + AMS1117 #2 on laptop boards A/B (step UH) | U3, U4 | **2 modules available**, not soldered. CS GPIO4, IRQ GPIO34 |
| A module on drone1 | U6 | Board B moved into drone1, or a 3rd module (user's choice) |
| More modules (drones 2–5) | U7 / later | Not needed for iteration 2 |
| 3× board U (U1–U3): ESP32-DevKitC (WROOM-32U/32UE) + 2.4 GHz antenna | N12 | Available (user, 2026-12-08). H1: antennas on, U1 + U2 to the laptop USB (with board A). H2: U1 into drone1 + Pi GPIO24 → 1 kΩ → IO0. U3 spare (second Pi or UWB) |

## Open questions
- Gripper servo output on the FC (N2b, N9). Open.
- Altitude fence. **Decided 2026-12-08 (user):** the rangefinder is fitted before a drone is installed. If it is missing, the drone **must refuse to fly with a clear alert**. Described only; implemented with N2b when the rangefinder is installed. What the 50 cm is (ceiling or floor) stays open until then.
- Gripper on the FC or on the Pi (user's question 2026-12-08): the architect recommends the FC (decision D7). Waiting for the user.
- Push of the firmware repo with the vendored Qorvo driver: depends on whether the GitHub repo is public. Waiting for the user.

## How to start a track agent
1. Check the milestone is unblocked in the table above. The architect also posts it on the board.
2. `cd <worktree> && claude --agent developer` (Track F: plain `claude` in `swarm-esp32-fw`; Track G: plain `claude` in its worktree, which starts the local firmware `developer` agent).
3. Paste everything below the `---` line of the track's context file, then name the milestone to do, for example "Do E0".
4. When the agent posts `READY`, tell the architect. It reviews, merges and updates this page.
