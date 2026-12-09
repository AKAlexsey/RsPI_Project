# swarm-pi iteration 2: plan (binding)

Approved by the user on 2026-12-04. **Amended 2026-12-06:** UWB ranging, Track G (D10, §4b), was requested by the user;
the contract (v1) and the pins were approved the same day (U0 done); 2 UWB modules exist. This file is binding for iteration 2, the way
[01_Ansible_automation.md](01_Ansible_automation.md) is binding for iteration 1. The iteration 1 spec stays valid:
roles, conventions, idempotency, `verify`, safety, and the decisions in its §1.3, including §1.3.9 (the onboard-computer
MAVLink identity).

Live status: [STATUS_iteration2.md](../STATUS_iteration2.md). Per-track context for the agents (tracks D, E, F):
[iteration2/](iteration2/).

---

## 1. Goal

**Integrate all the systems and build the basic functions.** Swarm behaviour comes in later stages.

1. **A basic API to every system.** The services own the hardware. A client library (`swarm.api`) wraps them in
   objects you can read and write, in the namespaces `drone.fc`, `drone.esp32` and `drone.tof`. It is the base for
   later high-level programs.
2. **A first program** that controls **speed, direction and altitude** through velocity targets in `GUIDED`.
3. Along the way, each part gets a working test on drone1:
   - ArduPilot parameter management;
   - collision avoidance (keeping a distance to obstacles);
   - data exchange over the ESP-NOW mesh;
   - communication with the FC;
   - the servo (gripper via the FC).

## 2. Decisions (user, 2026-12-04)

| # | Decision |
|---|---|
| D1 | **Control authority is configurable per drone.** `pilot` (default): you arm and switch to `GUIDED` on the transmitter, and switching out of `GUIDED` takes control back at once. `follower`: the program may switch to `GUIDED` by itself. The default comes from the inventory at setup; on an installed Pi it can be changed through a config file or command; and one laptop command changes the whole fleet. **No automatic arming in iteration 2.** |
| D2 | **API shape:** a client library over the services, with the namespaces `fc`, `esp32` and `tof` |
| D3 | **Parameter management:** an on-demand tool plus an Ansible role. It is not part of `swarm-fc`. It uses MAVLink component 194 |
| D4 | **Flow/lidar:** Matek 3901-L0X wired to an FC UART. ArduPilot fuses it; the Pi reads only the results over MAVLink. Its practical ceiling is about 2 m, which is accepted indoors |
| D5 | **Limits are configurable.** Indoor defaults: **0.5 m/s** horizontal speed and **1.5 m** altitude. The outdoor values for later are 2.8 m/s (10 km/h) and 5 m. They are enforced twice: the Pi clamps every command, and the FC parameters (geofence, guided speed) enforce them too |
| D6 | **Test site:** indoors, in the user's flat, with little movement |
| D7 | **The servo (gripper via the FC) is in iteration 2** |
| D8 | **Out of iteration 2:** UWB, device simulation for the swarm logic, follower logic, automatic takeover, a mesh-wide stop/land, the outdoor profile, the golden SD image (the very last stage). Follower takeover is manual: an ELRS model-match ID per drone, plus the goggles channel. FC failsafes stay failsafes, never a control path |
| D9 | **UWB will go on the ESP32.** The mesh firmware is designed for it now (§4, N6). The module is the **UWB3000F00 (Qorvo DW3000)** on SPI (user, 2026-12-06). Pins: [ESP32_DW3000_integration.md](../hardware/ESP32_DW3000_integration.md) |
| D10 | **UWB ranging joins iteration 2 as Track G** (user, 2026-12-06). This **amends D8:** drone-to-drone distances are measured and published, as information only. Positioning, anchors and any control use of UWB stay out. The work that needs no hardware starts now. Each hardware milestone waits until its modules are soldered (§4b) |

## 3. Prerequisites (finish iteration 1 first; iteration 1 tracks A and B)

| Item | Owner | State on 2026-12-04 |
|---|---|---|
| M7 stage 2 (`off`/`monitor` on drone1) + the §1.3.9 identity (task B4) | Track B | Running |
| M7 stage 3 (`enforce` test, with the user at the drone, propellers off) | Track B + user | After B4 |
| A6: mavlink-router restart backoff + start on FC plug-in (should-fix from the A2 review) | Track A | Queued after B4's drone runs |
| Docs update after M7 (spec §8, README, architecture, configuration, the **port and id registry**) | architect | After M7 |

Iteration 2 tracks start their milestone work only after **N1 is approved**. A track may read and prepare earlier.

## 4. Milestones

Every milestone follows the iteration 1 rules:
- it is verified on drone1 with command output;
- Ansible runs twice, and the second run shows `changed=0`;
- every role has a `verify.yml`;
- `make lint` and `make test` are clean.

Anything that can **arm the FC or move a servo or motor** needs the **propellers removed**, confirmed by the user before each test.

| # | Milestone | Track | Depends on |
|---|---|---|---|
| N1 | Data contracts: the bus contract v1 and ESP32 UART protocol v2 | architect | – |
| N2 | ArduPilot parameter management | D | N1; the Matek install for the flow set |
| N3 | `swarm-fc` real service: telemetry, command channel, safety layer, control mode | D | N1, N2, E0 |
| N4 | `swarm-tof` real service | E | N1, E0 |
| N5 | Collision avoidance: `OBSTACLE_DISTANCE` from the ToF sectors | D | N2, N3, N4 |
| N6 | ESP32 ESP-NOW mesh firmware, UWB-ready | F | N1 |
| N7 | `swarm-comm` real service (UART v2) | E | N1, N6 (`FW READY`) |
| N8 | API library `swarm.api` (`drone.fc`, `drone.esp32`, `drone.tof`) | E | N1; it grows with N3, N4 and N7 |
| N9 | Servo/gripper through the API | D | N2, N3, N8 (fc namespace) |
| N10 | First velocity program (speed, direction, altitude) | D | N3, N5, N8 |
| N11 | Integration, verification, documentation | all | everything |
| N12 | ESP32-DevKitC with external antenna on drone1 + flashing through the ROM bootloader | E (E3) + F (F4) + user | N6, N7 |
| U0–U6 | UWB ranging (§4b) | G (+ E for U5, architect for U0) | N6; hardware per milestone |

E0 is a small first task of Track E: the bus command channel code (§4.1).

### N1: data contracts (architect)

1. **`docs/contracts/swarm_bus.md` (v1):**
   - the topics and JSON payloads of every namespace:
     - `fc.*`: state, attitude, position/velocity, lidar altitude, flow, battery, mode, armed, control status;
     - `tof.*`: frames, obstacles per sector, health;
     - `esp32.*`: peers, received messages, link status;
   - the **command channel:** request/reply, with ack/error and timeouts;
   - per-service command sets:
     - `fc`: velocity, altitude, hold, mode in `follower` only, gripper;
     - `esp32`: send, broadcast;
   - units and frames (body-frame velocity for indoor use);
   - staleness rules;
   - versioning.
2. **`docs/contracts/esp32_uart_protocol.md` v2:**
   - mesh messaging (`send`/`rx`), the peer list, link status, the state broadcast;
   - **the link speed.** 115200 baud (about 11 KB/s) is tight for 5 drones × 10 Hz state. The choice is a higher
     baud (460800 already works for OTA) or a compact payload;
   - UWB message types reserved (`range`).
3. **The port and id registry** (network ports, `/run/swarm` sockets, MAVLink component ids 191–194, how to
   allocate new ones), in `docs/architecture/`.

**Acceptance:** the user approves both contracts. Tracks D, E and F confirm on the board that they can build against them.

### E0: bus command channel (Track E, first task)
`swarm.bus` gets the request/reply helper from the contract (server and client, timeouts, error replies), with unit tests.
Track D's N3 command part uses it.

### N2: ArduPilot parameter management (Track D)
- **A tool on the Pi** (`fc-params`, venv Python, through `mavlink-router`, MAVLink component 194):
  - `dump` (backup file), `diff <wanted>`, `apply <wanted>` (writes, then reads every value back), `get`, `set`;
  - **writes only while disarmed;**
  - a backup is taken before every apply;
  - parameters that need an FC reboot are reported. The FC is rebooted only on an explicit flag, while disarmed, with the propellers off.
- **An Ansible role** (`fc_params`):
  - the wanted values come from the inventory (group sets plus per-drone values);
  - `make check` shows the diff and changes nothing;
  - `make setup` applies them;
  - the second run shows `changed=0`;
  - the backups are fetched to the laptop (gitignored).
- **First parameter sets.** Their names and values must be checked against this FC's own dump before use:
  - `MAV_SYSID` per drone (equal to `fc_sysid`; called `SYSID_THISMAV` before ArduCopter 4.7);
  - Matek 3901-L0X: the UART protocol MSP, the flow type, the rangefinder type;
  - the indoor position source (optical flow + rangefinder, EKF3 sources);
  - the geofence altitude 1.5 m;
  - the `GUIDED` speed limits (`WP_SPD` in m/s; `WPNAV_SPEED` in cm/s before ArduCopter 4.7);
  - proximity from MAVLink (`PRX1_TYPE=2`) and `AVOID_*`;
  - the gripper (`GRIP_*`, `SERVOx_FUNCTION=28`).
- **Acceptance:**
  - dump/backup on drone1;
  - diff → apply → read-back → a second run with no changes;
  - an apply while armed is refused (tested with a fake; on the real FC only with the propellers off, with the user);
  - `make verify` reports drift.

### N3: `swarm-fc` real service (Track D)
- **Telemetry onto the bus** (per N1):
  - message rates are requested at startup with `SET_MESSAGE_INTERVAL` (configurable);
  - every value has a timestamp, and stale data is flagged.
- **The command channel** (E0) with a **safety layer** inside the service:
  - commands are accepted only while the FC is in `GUIDED`;
  - **one controlling client at a time** (a lease);
  - every setpoint is clamped to the limits (D5);
  - a setpoint timeout makes the drone hold;
  - **arming is never done.**
- **Control mode and limits configuration** (D1, D5):
  - inventory defaults (`fc_control_mode: pilot`, `fc_max_speed_mps: 0.5`, `fc_max_alt_m: 1.5`, …);
  - rendered to `/etc/swarm/fc.env`;
  - a CLI on the Pi, `swarm-control pilot|follower|status` (the same pattern as `wifi-guard`; the next Ansible run puts back the inventory value);
  - a fleet-wide Makefile option, `make services CONTROL=pilot|follower` (no `HOST` = every drone).
- MAVLink component 191 (spec §1.3.9).
- **Acceptance:**
  - unit tests with a fake FC;
  - on drone1 (FC disarmed): telemetry on the bus at the configured rates;
  - commands refused outside `GUIDED`;
  - the clamp and the timeout proven with the fake FC;
  - `swarm-control` switches the mode without a reinstall;
  - two idempotent setup runs;
  - `make verify` with 0 FAIL.

### N4: `swarm-tof` real service (Track E)
- Owns `/dev/i2c-1`. Reads the sensors listed in the inventory: a mux channel and a mounting yaw per sensor.
  Today that's 5 sensors on channels 0–4; channel 5 is missing.
- Publishes frames, **obstacles per sector** (yaw, width, minimum distance, valid) and per-sensor health.
- Targets a stable rate. The goal is 10–15 Hz per sensor: measure 400 kHz against 1 MHz I2C, and 4×4 against 8×8.
- The VL53L5CX init must run in the main thread (a known segfault otherwise).
- **Acceptance:**
  - measured rates and distances on drone1;
  - a hand in front of a sensor changes its sector;
  - a sensor unplugged gives health "missing" and no crash;
  - `kill -9` → restarted;
  - `make verify` with 0 FAIL.

### N5: collision avoidance (Track D)
- `swarm-fc` converts `tof.obstacles` into `OBSTACLE_DISTANCE`, at about 10 Hz (MAVLink component 191).
- The FC's proximity and avoidance parameters come from N2.
- **Acceptance:**
  - bench, FC disarmed: an obstacle in front of a sensor shows in the FC's proximity data (read back over MAVLink);
  - no ToF data → the FC sees the proximity data as stale;
  - indoor flight with the user: the drone stops before an obstacle in Loiter/GUIDED.

### N6: ESP32 mesh firmware (Track F)
- **ESP-NOW:**
  - peer discovery (MAC + drone id);
  - a state broadcast from the data the Pi sends;
  - messages to one peer or to all;
  - a fixed channel (1 or 13, configurable);
  - reduced TX power (spec Appendix A).
- **UART protocol v2** (N1).
- **UWB-ready:**
  - a ranging module that is empty for now;
  - mesh message types and a time base reserved for scheduled ranging;
  - SPI, IRQ, RST pins and UART2 kept free (no strapping pins).
- Updates still go through the Pi (`uart_ota`).
- **Acceptance (C):**
  - two ESP32s exchange messages and see each other as peers. The second board is on the laptop's USB; a second drone isn't needed;
  - host tests and fuzz tests pass;
  - `FW READY` is published to `swarm-coord/firmware/esp32/`.

### N7: `swarm-comm` real service (Track E)
- Owns `/dev/serial0`. Speaks UART v2: hello/info, peers, `rx`, status.
- Publishes `esp32.*` on the bus. Serves `send`/`broadcast` through the command channel.
- Broadcasts this drone's **state v1** automatically every 200 ms (bus contract §8.1), so every peer sees `guided`, `armed`, `mode`, `alt_m`, `bat_pct`.
- Stays compatible with `esp32ctl flash`, which stops the service while flashing.
- **Acceptance (on drone1, after `make flash` with the N6 firmware):**
  - a message from the laptop ESP32 appears on the bus;
  - a message sent from the Pi arrives on the laptop ESP32;
  - an ESP32 reset is handled without a service crash.

### N8: API library `swarm.api` (Track E)
- `Drone()` with the namespaces:
  - `drone.fc`: state, attitude, position, velocity, lidar altitude, battery, mode, armed; `set_velocity`, `set_altitude`, `hold`, `gripper.open/close`;
  - `drone.tof`: frames, obstacles, health;
  - `drone.esp32`: peers, `on_message`, `send`, `broadcast`.
- Types come from the contract, with staleness, and sync calls with timeouts.
- **No hardware access:** the API talks only to the services.
- **Acceptance:**
  - unit tests against fake services (fake publishers and command servers);
  - on drone1 with the real services, read examples per namespace;
  - the fc write calls are tested with the FC disarmed. They must be refused outside `GUIDED`.

### N9: servo/gripper (Track D)
- `drone.fc.gripper.open()/close()` → `swarm-fc` → `MAV_CMD_DO_GRIPPER`.
- The gripper parameters come from N2.
- **Acceptance:** a bench test with the **propellers removed**: the gripper opens and closes on command; it is refused while another client holds the control lease.

### N10: first velocity program (Track D)
- A script, `app/programs/velocity_demo.py`, run with `swarm-run`. It uses only `swarm.api`.
- It controls speed, direction and altitude within the limits.
- It waits until **you** switch to `GUIDED` (in `pilot` mode).
- It stops at once (hold) when you switch out of `GUIDED`, on any error, or on Ctrl+C.
- **Acceptance:**
  - bench with the propellers off: commands reach the FC only in `GUIDED`; the clamp at 0.5 m/s and 1.5 m works; stopping the program makes the drone hold;
  - then an indoor hover test with you on the transmitter.

### N11: integration, verification, docs (all + architect)
- Every new role and service has a `verify.yml` row; `make verify` shows 0 FAIL.
- A full `make setup` pair (second run `changed=0`).
- An end-to-end check on drone1:
  - telemetry, ToF and mesh on the bus;
  - the API reads all three namespaces;
  - the velocity program on the bench.
- The architect updates the spec, the configuration reference, the architecture docs and the port registry.

### N12: ESP32-DevKitC with external antenna + bootloader flashing (E, F, user; added 2026-12-08)
Full plan and the two developer prompts: [iteration2/N12_esp32_devkitc_antenna.md](iteration2/N12_esp32_devkitc_antenna.md).
- **Board U** (DevKitC, WROOM-32U/32UE, u.FL 2.4 GHz antenna, IO0 on the header) replaces drone1's DOIT board. The
  firmware is unchanged.
- **E3 (Track E):** the `bootloader` flash method:
  - Pi GPIO24 → IO0 and EN → ROM → `esptool` (spec §4.8);
  - erase-and-recover from the Pi;
  - the id is set on a blank board.
  Phase 1 is laptop only (now). Phase 2 runs on drone1 after the swap.
- **F4 (Track F):**
  - F4a: board U accepted on the laptop (identify, flash the release over USB, smoke/pair);
  - F4b: an RF survey of the external antenna against the PCB antenna, and a proposal for the default
    `tx_power_dbm`/`channel`. This closes Track F's deferred RSSI measurement.
- **User:** H1 (antenna on, board U to the laptop USB; any time), then H2 (swap on drone1 + the IO0 wire; after F4a
  and E3 phase 1, and not during D4 phase 2).
- **Acceptance:**
  - both flash methods work on board U on drone1;
  - a recovery from an erased flash works through the Pi;
  - after a Pi reboot, the ESP32 runs its app;
  - two idempotent setup runs, `verify` 0 FAIL;
  - the F4b table and the default decision are recorded.
  This closes spec §12 M4's "repeat with the bootloader method".

## 4b. UWB ranging milestones (Track G, decision D10)

- **Contract:** [contracts/uwb_ranging.md](../contracts/uwb_ranging.md), v1, **approved 2026-12-06**. It is UART v2.1
  §12 and the bus §8 additions.
- **Hardware:** [ESP32_DW3000_integration.md](../hardware/ESP32_DW3000_integration.md).
- **Hardware limit (user, 2026-12-06): 2 UWB modules.** Hardware tests use two nodes. 3–5-node behaviour (the schedule, join/leave,
  no collisions) is proven **only in the simulator** (U1) until more modules arrive (U7).
- **Track context:** [iteration2/Track_G_UWB.md](iteration2/Track_G_UWB.md).

| # | Milestone | Owner | Needs hardware? | Depends on | |
|---|---|---|---|---|---|
| U0 | UWB contract approved; pin decision G-P1 | architect + user | no | – | **Done 2026-12-06** |
| U1 | Pure-C ranging core: DS-TWR math, schedule, frames, filter, simulator | G | **no** (laptop, host tests) | U0 | |
| U2 | DW3000 driver + ESP-IDF HAL; firmware behaviour with **no module** | G | boards A/B; one ESP32 without a module | U1 | |
| UH | **Solder the 2 modules** to laptop boards A and B | **user** | yes | – (whenever ready; blocks only U3) | |
| U3 | Bring-up and calibration on two soldered laptop boards | G + user | **yes:** A/B with modules | U2, UH | |
| U4 | Two-node ranging over the mesh + UART v2.1 + release (`FW READY`) | G | **yes:** A/B | U3 | |
| U5 | Pi side: `swarm-comm` `ranges` → `esp32.ranges`, `drone.esp32.ranges`, `uwb_config` from the inventory, verify rows | E | laptop first (fakes); drone1 after U4 | N7 merged; U4 for hardware | |
| U6 | End to end: drone1 ↔ laptop board, distances on the bus and in the API | G + E + user | **yes:** a module on drone1 (§U6) | U4, U5 | |
| U7 | Multi-node hardware test (3 or more nodes) | G + user | **yes:** ≥ 3 modules | U4, more modules | later |

### U0: contract and pins (architect, user): DONE 2026-12-06
- The user approves [uwb_ranging.md](../contracts/uwb_ranging.md) and decides **G-P1** (CS/IRQ pins, §2.1). The
  recommendation is option A: CS GPIO4, IRQ GPIO34.
- The architect then:
  - merges §6 into the UART contract (v2.1) and §7 into the bus contract;
  - updates [PORTS_AND_IDS.md](../architecture/PORTS_AND_IDS.md) §5/§6;
  - moves the pinout document from `wip_documents/` to `docs/hardware/`.
- **Acceptance:** the user approves. Tracks G and E confirm on the board that they can build against the contract.
- **Result (user, 2026-12-06):**
  - the contract is approved;
  - G-P1 = option A (CS GPIO4, IRQ GPIO34);
  - information only; 5 Hz; drones only, no anchors; pairwise slots;
  - merged as UART v2.1 §12 and bus §8;
  - the pinout document moved to `docs/hardware/`.

### U1: ranging core, pure C (Track G; no hardware)
Task file: [iteration2/G1_U1_ranging_core.md](iteration2/G1_U1_ranging_core.md).
- New pure-C modules in `components/uwb/`, with no ESP-IDF in them:
  - `sw_twr`: DS-TWR math with 40-bit wrap;
  - `sw_uwb_frame`: the §3.1 codec;
  - `sw_uwb_sched`: the §4 schedule and slot timing;
  - `sw_rfilter`: median and gate;
  - `sw_uwb_engine`: the initiator/responder state machine behind a `sw_uwb_hal_t` vtable (TX at time, RX window,
    timestamps, events).
- `sw_ranging` (in `components/mesh`) becomes the bridge between the mesh and the engine. It handles `RANGE_SCHED`
  and `RANGE_REPORT` and sets the capability bit.
- **Simulator:** the mesh simulator gets a virtual UWB channel with:
  - geometry;
  - per-board clock offsets of ±20 ppm;
  - timestamp noise;
  - loss;
  - time-base error.
- **Acceptance (laptop):**
  - the existing `make test`, `make fuzz` and `make sim-check` stay green;
  - **noise-free** simulation of 5 nodes with known positions: every pair is within ±1 cm of the truth, at ±20 ppm
    offsets;
  - with σ = 10 cm of timestamp noise, the filtered error is ≤ 5 cm RMS;
  - no two nodes ever transmit UWB in the same slot. This must hold with time-base error up to `guard_ms − 0.5`,
    through join, leave, a reference handover, and a lost `RANGE_SCHED`;
  - fuzzers for the UWB frame, `RANGE_SCHED` and `RANGE_REPORT`, each run 10⁶ times with 0 failures;
  - line coverage ≥ 95 % on the new modules;
  - with UWB compiled out, the firmware behaves exactly like `edad59c` (U2 proves this on hardware).

### U2: DW3000 driver and HAL (Track G; boards without a module)
- Driver source:
  - **Prefer Qorvo's DW3000 API** (`dwt_*`), vendored under `components/uwb_esp/dw3000/`, if its licence allows
    redistribution in this repo. The developer checks the licence first and reports it **before vendoring**.
  - Otherwise, a minimal register-level driver covering only what §2/§3 need.
- ESP-IDF HAL: SPI on VSPI, ≤ 2 MHz for init and then fast; the IRQ goes to an ISR and then the UWB task; NRSTn is
  driven open-drain and never high. The pins come from Kconfig (G-P1).
- Boot flow:
  1. reset;
  2. DEV_ID;
  3. if DEV_ID is correct: init (PLL lock, config of §2, antenna delay) and state `ready`;
  4. otherwise state `absent`.
  No retries in a loop, no crash, no delay to `hello`.
- UART v2.1 (contract §6): `uwb_config`, `uwb_status`, the `status.uwb` object and `caps` `"uwb"`.
- **The no-module check** runs on an ESP32 **without** a module:
  - boards A/B, if step UH hasn't happened yet;
  - otherwise drone1's ESP32, through the Pi under the drone lock (`make flash` with the candidate, then back to the
    release image). Never power a soldered module down while the SPI lines are driven: that back-powers the module
    through its pins.
- **Acceptance (no module):**
  - pio builds with 0 warnings;
  - `smoke.py` and `smoke_v2.py` pass unchanged;
  - `pair_v2.py` passes;
  - `status.uwb.state` is `absent` and there is no `"uwb"` in `caps`;
  - boot time to `hello` is within 50 ms of `edad59c`;
  - the OTA and rollback tests pass;
  - a 10-minute soak shows no reset.

### UH: solder the modules (user; whenever ready)
- Solder the 2 modules to laptop boards **A** and **B**, following [the pinout document](../hardware/ESP32_DW3000_integration.md):
  CS GPIO4, IRQ GPIO34, SCK 18, MISO 19, MOSI 23, NRSTn 27, an own AMS1117 #2, 10 µF + 100 nF.
- Measure 3.3 V at AMS1117 #2 **before** connecting the module.
- **Board B is Track E's mesh peer for N7.** Post on the board before you take it, and solder it when N7's hardware
  test isn't running. With the release firmware `edad59c` the module is simply unused, so N7 can continue afterwards.
- UH blocks only U3. U1, U2 and U5's laptop part don't wait for it.
- Done = a photo or note on the board, plus the 3.3 V reading per board.

### U3: bring-up and calibration (Track G + user; A/B with modules, after UH)
- **Checks:**
  - DEV_ID `0xDECA0302` on both boards;
  - the reset sequence works;
  - the IRQ fires on RX and TX done;
  - SPI is raised to the fast rate with no errors over 10⁵ register reads.
- **Calibration** (a tool, `tools/uwb_calibrate.py`): the boards stand at **1.00 m, 3.00 m and 5.00 m** (tape
  measure, line of sight, antennas facing the same way, ≥ 5 mm from metal). The tool fits `ant_delay` per board and
  records it in the board's evidence file.
- **Measurements:**
  - time-base error between the two boards (this decides `guard_ms`);
  - the real slot time (`reply_delay_us`);
  - ESP-NOW loss with UWB on against UWB off;
  - current draw.
- **Acceptance:**
  - after calibration, the bias is ≤ 10 cm and σ ≤ 5 cm at each of the three distances, over 500 ranges each;
  - ESP-NOW loss with UWB on is within 2 percentage points of loss with UWB off;
  - the evidence is in `swarm-coord/handover/U3_<date>/`.

### U4: two-node ranging and release (Track G; A/B)
- The full §4 schedule over the real mesh, `RANGE_REPORT`, and the UART `ranges` line at `report_hz`.
- `meshtest`/`pair` tools are extended with a UWB check.
- **Multi-node with two modules:** a test-only build (`esp32dev_meshtest`, never flashed to a drone) injects 3
  phantom participants into `RANGE_SCHED`, giving 5 participants and 10 slots. A and B must range **only in their
  own slot** and stay silent in the other 9. This proves the slot timing on real clocks.
- **Acceptance:**
  - the two boards range each other continuously for 10 minutes;
  - ≥ 95 % of slots give a valid range;
  - removing a board's power → it leaves the schedule within 3 × `sched_ms`; restoring it → it rejoins;
  - the phantom test: 10 minutes, 0 UWB frames outside A's and B's slot (counted by both boards' RX), and the A–B
    range rate = 1 per cycle;
  - the simulator scenarios S1–S6 (U1) still pass on the release commit: this is the 3–5-node proof;
  - every v2 test passes;
  - OTA works through the Pi path;
  - `FW READY <ver> (U4, proto 2, caps uwb)`.

### U5: Pi side (Track E; after N7 is merged)
- The contract §6/§7 on the Pi side:
  - `swarm-comm` sends `uwb_config` after `hello`, from the inventory (contract §8);
  - it publishes `esp32.ranges` and `esp32.status.uwb`;
  - `drone.esp32.ranges`, `on_range` and `uwb` in the API;
  - `FakeEsp32` is extended;
  - `app/scripts/uwb_ranges.py` prints live ranges;
  - `verify.yml` rows: UWB present, state, and ranging (WARN when `esp32_uwb_require: false`).
- **Acceptance:**
  - the laptop part against fakes (unit tests, lint) can be done before U4;
  - on drone1 with the U4 firmware and **no module**: `uwb.state=absent` → WARN, and nothing else changes; two
    idempotent setup runs; `make verify` 0 FAIL.

### U6: end to end (Tracks G + E, user; a module on drone1)
- **With 2 modules,** the user chooses one way to give drone1 a module:
  - **(a) Board swap, now:** board **B** (module, calibrated in U3) replaces drone1's ESP32. Same wiring, plus EN
    from Pi GPIO23. The mesh treats it as a board swap (UART v2 §8.3), and `make flash` records the new MAC. Laptop
    board A is the peer. Track E's N7 then needs another laptop peer (drone1's old ESP32 can be it).
  - **(b) A new module later:** solder it to drone1's own ESP32 and calibrate it through the Pi.
- In both cases the board's `ant_delay` goes into `host_vars/drone1.yml`.
- `make flash HOST=drone1` with the U4 firmware.
- **Acceptance:**
  - drone1 ↔ laptop board at 1, 3 and 5 m: `swarm-run uwb_ranges.py` and `drone.esp32.ranges` show the distance
    within 10 cm;
  - `make verify` 0 FAIL (UWB PASS);
  - mesh traffic, `peer_state` and N7's checks are unchanged.
- The same procedure is the per-drone install guide for drones 2–5.

### U7: multi-node on hardware (later; needs ≥ 3 modules)
- When more modules arrive (drones 2–5 need them anyway): 3 or more real nodes, 10 minutes, 0 slot collisions, join
  and leave. It replaces the phantom test as the proof.
- **Not a blocker** for iteration 2: U4's phantom test and the simulator cover it until then.

## 5. Tracks and ownership (iteration 2; replaces §4 of `parallel/00_COORDINATION.md` for new work)

Iteration 2 tracks are named **D, E, F** so they're never confused with the iteration 1 tracks A, B, C. A and B only
finish their iteration 1 items (§3), then stop. New worktrees and branches: `swarm-wt-D` / `track/D` and
`swarm-wt-E` / `track/E`. Each track file has the command that creates them.

| Track | Milestones | Worktree / branch | Owns |
|---|---|---|---|
| D: FC | N2, N3, N5, N9, N10 | `swarm-wt-D` / `track/D` | `roles/{fc_params,fc_control,mavlink_router,fc_usb,services}/`, `playbooks/services.yml`, `app/swarm/fc/` (package; replaces `fc.py`), `app/swarm/fcparams/`, `app/swarm/mavlink_link.py`, `app/programs/`, `app/scripts/fc_*.py`, `app/scripts/gripper_test.py`, `inventory/group_vars/drones/fc_params.yml`, their tests |
| E: ToF, comm, API | E0, N4, N8, N7, U5 (UWB Pi side), E3 (N12) | `swarm-wt-E` / `track/E` | `app/swarm/{bus,runtime}.py`, `app/swarm/tof/` (replaces `tof.py`), `app/swarm/comm/` (replaces `comm.py`), `app/swarm/api/`, `app/swarm/esp32/`, `app/scripts/{tof_*,i2c_scan,esp32_*}.py`, `roles/{i2c,esp32,wifi_guard,verify}/`, `playbooks/{verify,esp32_flash}.yml`, their tests |
| F: ESP32 firmware | N6, F4 (N12: board U acceptance, `tools/rf_survey.py`) | `/home/akalexsey/AI_Projects/swarm-esp32-fw` / `main` | everything in that repo, except Track G's files |
| G: UWB ranging | U1–U4, U6 (with E) | `/home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G` / `track/G` (a worktree of the firmware repo) | `components/uwb/`, `components/uwb_esp/`, `components/mesh/sw_ranging.{c,h}`, `test/test_uwb_*.c`, `test/uwb_sim.{c,h}`, `tools/uwb_*.py`, their tests, the README section "UWB ranging". **Shared with F** (small marked blocks `/* track G: Un */`): `components/mesh/sw_air.{c,h}` (only if the air frame itself must change; the SCHED/REPORT payload codecs live in `components/uwb/`, architect 2026-12-07: the UWB core never depends on the mesh, and `sw_air` carries 0x13/0x14 as opaque payloads), `components/link/` (UART v2.1 commands and events), `components/mesh/sw_mesh.{c,h}` and `sw_peers.*` (only what the `sw_ranging` bridge needs: peers with caps, own MAC, time-base reference, broadcast of 0x13/0x14; architect 2026-12-07), `src/main` wiring, `CMakeLists.txt`, `Makefile`, `platformio.ini`, `sdkconfig.defaults`, `test/mesh_sim.*`, `test/Makefile` |
| architect | N1, U0, reviews, merges, N11 docs | main tree / `automate-setup` | `docs/**`, `README.md`, `CLAUDE.md`, the contracts |

**Shared files** (small blocks marked `# track X: Nn`, never reformat other lines):
`site.yml`, `inventory/group_vars/drones/main.yml`, `inventory/host_vars/*.yml`, `Makefile`, `app/requirements.txt`,
`requirements-dev.txt`, and the `common`, `boot_config`, `python_env` and `app_deploy` roles.
`app/swarm/logic.py` stays a stub; nobody edits it.

The rules of [parallel/00_COORDINATION.md](parallel/00_COORDINATION.md) still apply:
- the drone lock, the board, the merge flow (`READY` → review → `APPROVED` → `--ff-only` merge by the architect);
- never push;
- `vault.yml` is never committed.

**Interfaces between tracks** (only through the contracts):
- D ↔ E: the bus contract;
- E ↔ F and E ↔ G: UART v2 (v2.1 adds UWB after U0);
- F ↔ G: the `sw_ranging` interface and the air frame types 0x10–0x1F (UART contract §10, UWB contract §4).

A change to a contract goes through the architect (a proposal on the board), never by editing the contract directly.

## 6. Order and parallelism

```
now        (iteration 1) B: M7 stage 2 (B4) ─► stage 3 (user)    A: A6 (after B4's drone runs)    architect: N1 contracts
after N1   D: N2 ─► N3 ─► N5 ─► N9 ─► N10              E: E0 ─► N4 ─► N8 ─► N7             F: N6 ─► FW READY
now        G: U1 (laptop, no hardware) ─► U2 (boards A/B, no module)        architect: U0 contract + G-P1 (user)
now        D: D4 phase 1   G: G3a   E: E3 phase 1 (N12)   F: F4 part 0 (N12)        (all laptop only, in parallel)
any time   user: H1 (board U to the laptop) ─► F: F4a ─► user: H2 (board U into drone1; not during D4 phase 2) ─► E: E3 phase 2
any time   user: UH (solder 2 modules to A/B)
after UH   G: U3 ─► U4 ─► FW READY        E: U5 (after N7; fakes first) ─► U6 with G and the user        later: U7
end        N11 (all)
```

- drone1 is shared through the lock.
- C needs no drone (laptop USB) until `FW READY`.
- E's N7 waits for `FW READY`.
- D's N3 command part waits for E0.
- **G** needs no drone until U6. For U2–U4 it shares laptop boards A/B with Track E's N7. Whoever uses a board
  posts it on the board first, and never opens a port another track holds (`fuser`). U3 needs both boards for
  several hours, so plan it with the user.
- U0 is done. G's U1 and U2 start now; UH is the user's, whenever ready.

## 7. Hardware from the user

| Item | Needed for | Notes |
|---|---|---|
| Matek 3901-L0X on an FC UART | N2 flow set, N5/N10 flights | Tell Track D which UART (SERIALx) |
| GPS on the FC | not needed indoors | Install whenever convenient |
| Second ESP32 on the laptop's USB | N6, N7 (mesh peer) | Same model as the drone's, or any ESP32 |
| Final drone power wiring | N5/N10 indoor flights | STATUS lists it as on hold |
| Propeller guards (recommended indoors) | N5/N10 flights | |
| ToF sensor 6 (mux channel 5) | optional | Missing or miswired today |
| **2× UWB3000F00 (available) + 2× AMS1117 (3.3 V) + 10 µF/100 nF**, soldered to laptop boards A/B (step UH) | U3, U4 | CS GPIO4, IRQ GPIO34 (G-P1). Measure 3.3 V before attaching the module |
| **Board U: ESP32-DevKitC (WROOM-32U/32UE) + 2.4 GHz antenna** | N12 | **Available** (user, 2026-12-08). H1: to the laptop; H2: into drone1 with Pi GPIO24 → 1 kΩ → IO0. Antenna on before power, always |
| A module for drone1 | U6 | Option (a), board B moved into drone1, needs none; option (b) needs a 3rd module |
| More modules (one per drone, drones 2–5) | U7, later stages | Not needed for iteration 2 |
| Tape measure, plastic stands (≥ 5 mm from metal) | U3 calibration | 1, 3 and 5 m, line of sight |

## 8. Later stages (not iteration 2)
UWB **positioning** (relative positions from the distance matrix, anchors) and any control use of UWB distances (D10), device simulation for the swarm logic, follower logic and automatic takeover, a mesh-wide
stop/land, the outdoor profile (GPS, 2.8 m/s, 5 m), automatic arming, the golden SD image (last).
