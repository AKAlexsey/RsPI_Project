# swarm-pi iteration 2: status

Last updated: **2026-12-04** (plan approved; Track D started N2a ahead of N1, user request). Branch `automate-setup`. Iteration 1 handover: [STATUS.md](STATUS.md).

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
| M7 stage 2 on drone1 + spec §1.3.9 identity (task B4) | B | **Running** |
| M7 stage 3: `enforce` test (user at the drone, propellers off) | B + user | After B4 |
| A6: mavlink-router restart backoff + start on FC plug-in | A | Queued (after B4's drone runs) |
| Docs update after M7 (spec §8, README, architecture, configuration, port and id registry) | architect | After M7 |

## Milestones

| # | Milestone | Track | Depends on | Status |
|---|---|---|---|---|
| N1 | Data contracts: bus v1, ESP32 UART v2, port/id registry | architect | – | **Done** (user approved 2026-12-04): [swarm_bus.md](contracts/swarm_bus.md), [esp32_uart_protocol.md](contracts/esp32_uart_protocol.md) §8–§11, [PORTS_AND_IDS.md](architecture/PORTS_AND_IDS.md) |
| E0 | Bus command channel (request/reply helper) | E | N1 | **Done, merged** (2026-12-04): `291ef4a` on `automate-setup` (rebased `2029b08`, code identical). `swarm.bus` `CommandServer`/`CommandClient`, typed errors, `<ns>.service` health, `bus_cmd.py`. Deploy pair changed=2/0, verify 94 PASS 0 FAIL, `kill -9` of `swarm-tof` → restarted, ping OK. Task: [E0_bus_command_channel.md](Development_tasks/iteration2/E0_bus_command_channel.md). **N3 is unblocked** |
| N2 | ArduPilot parameter management (`fc-params` + role) | D | N1, Matek install | **N2a DONE on drone1 (2026-12-04 21:15)**, architect-approved on hardware evidence; **merged into `automate-setup` `10e6aef` (21:35, with track/B)**. FC now `FENCE_ALT_MAX` 1.5, `WP_SPD` 0.5 (ArduCopter 4.7.3). N2b waits for the fence semantics, the gripper output and the Matek |
| N3 | `swarm-fc` real service + safety layer + control mode (`swarm-control`) | D | N1, N2, E0 | **D3 STOPPED 2026-12-05 10:01** (user; to be delegated). Laptop phase, uncommitted WIP in `swarm-wt-D` (snapshot `swarm-coord/handover/D3_wip_20261205_1001/`). Resume: [HANDOVER_Track_D.md](Development_tasks/iteration2/HANDOVER_Track_D.md) §12 |
| N4 | `swarm-tof` real service (frames, sectors, health) | E | N1, E0 | **Done, merged** (2026-12-05): `9bed170`. Runtime config `/etc/swarm/tof.yaml` (role `tof`, pose per sensor, contract §5.1). drone1: setup pair changed=5/0, verify 108 PASS 0 FAIL, `kill -9` → restarted, `bottom` enabled → `missing`, no crash. Rates per sensor (5 sensors, 4×4@15): 9.9 Hz at 400 kHz, 15.1 Hz at 1 MHz (i2c stays 400 kHz for now). **Deferred (user):** hand, flat-wall and zone-order calibration until the sensors are mounted. [N4 plan](Development_tasks/iteration2/N4_tof_service.md) |
| N5 | Collision avoidance (`OBSTACLE_DISTANCE`) | D | N2, N3, N4 | Not started |
| N6 | ESP32 ESP-NOW mesh firmware, UWB-ready | F | N1 | **SUSPENDED 2026-12-05 ~10:30** (user, after F2b items 1–2). Done and approved: F1, F3a code, F1b, F2, F2a, F2b items 1–2 (`b1a213e` sim-check fixture, `4c03767` lost send status no longer silences a node); sim-check 3/3 green. Next: F2b items 3–6 (`peers` parts — unreviewed WIP in the tree, `rx.to`, `sent` at the wire, README), then hardware (boards A/B) after the user's go. Resume: [HANDOVER_Track_F.md](Development_tasks/iteration2/HANDOVER_Track_F.md); backup `swarm-coord/handover/F_20261205_suspend_after_F2b_1b/` |
| N7 | `swarm-comm` real service (UART v2) | E | N1, N6 `FW READY` | Not started |
| N8 | API library `swarm.api` (`fc`, `tof`, `esp32`) | E | N1 (+ N3, N4, N7) | **N8a done, merged** (2026-12-05): `f01f323`. `Drone()` with `fc` (typed reads, `control()` lease) and `tof` (obstacles, health, frames, body-frame points); `api_read.py`; `tests/fake_services.FakeFc` (contract §4.2, reusable by Track D). drone1: deploy pair 2/0, live tof reads, `kill -9 swarm-tof` → stale → recovered. **N8b done, merged** (2026-12-05, laptop): `066c92e`, `drone.esp32` (link, peers with state v1, send/broadcast/wait_tx, callbacks), `FakeEsp32`; 1184 tests. **Open:** fc reads vs the real `swarm-fc` (after D3), fc writes on drone1 (after D4), `drone.esp32` on hardware (with N7). [N8a plan](Development_tasks/iteration2/N8a_api_core_fc_tof.md) |
| N9 | Servo/gripper through the API | D | N2, N3, N8 | Not started |
| N10 | First velocity program (indoor: 0.5 m/s, 1.5 m) | D | N3, N5, N8 | Not started |
| N11 | Integration, verify, docs | all | all | Not started |

## Tracks

| Track | Context file (paste into a new agent) | Worktree / branch | Queue |
|---|---|---|---|
| D: FC | [Track_D_FC.md](Development_tasks/iteration2/Track_D_FC.md) | `swarm-wt-D` / `track/D` (created at start) | N2 → N3 → N5 → N9 → N10 |
| E: ToF, comm, API | [Track_E_ToF_Comm_API.md](Development_tasks/iteration2/Track_E_ToF_Comm_API.md) | `swarm-wt-E` / `track/E` (created at start) | E0 → N4 → N8 → N7 |
| F: ESP32 firmware | [Track_F_ESP32_mesh.md](Development_tasks/iteration2/Track_F_ESP32_mesh.md) | `swarm-esp32-fw` / `main` | N6 = F1 → F2 → F3 |
| A, B (iteration 1) | `parallel/` prompts | `swarm-wt-A`, `swarm-wt-B` | B: M7 (B4, stage 3); A: A6. Then retired |
| architect | (this session) | main tree / `automate-setup` | N1 → reviews, merges → N11 docs |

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
- **D9:** UWB goes on the ESP32 later; the module model is pending.

## Hardware checklist (user)

| Item | For | Status |
|---|---|---|
| Matek 3901-L0X on an FC UART (tell Track D which SERIALx) | N2b, N5, N10 | Later, possibly in stages (user 2026-12-04). N2 ships a disabled placeholder set for it |
| Second ESP32 on the laptop's USB (mesh peer) | N6, N7 | **Available** (user 2026-12-04): Track F's two laptop boards (by-path ports); N7 shares them with Track F through the board |
| Final drone power wiring | indoor flights (N5, N10) | On hold (iteration 1 STATUS) |
| Propeller guards (recommended indoors) | indoor flights | Open |
| GPS on the FC | not needed indoors | Optional |
| ToF sensor 6 (mux channel 5) | optional | Missing |

## Open questions
- UWB module model (D9). Not blocking until the UWB stage.
- Gripper servo output on the FC (N2b, N9). Open.
- Altitude fence (user 2026-12-04: enforce it, keep the altitude, 50 cm, smooth start below the minimum): what the 50 cm is (ceiling or floor) and how it works without a rangefinder. Under discussion with the architect.

## How to start a track agent
1. Check the milestone is unblocked in the table above. The architect also posts it on the board.
2. `cd <worktree> && claude --agent developer` (Track F: plain `claude` in `swarm-esp32-fw`).
3. Paste everything below the `---` line of the track's context file, then name the milestone to do, for example "Do E0".
4. When the agent posts `READY`, tell the architect. It reviews, merges and updates this page.
