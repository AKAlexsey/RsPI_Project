# swarm-pi iteration 2: plan (binding)

Approved by the user on 2026-12-04. This file is binding for iteration 2, the way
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
| D9 | **UWB will go on the ESP32.** The mesh firmware is designed for it now (§4, N6). The module model is pending, from the user |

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
  - `SYSID_THISMAV` per drone (equal to `fc_sysid`);
  - Matek 3901-L0X: the UART protocol MSP, the flow type, the rangefinder type;
  - the indoor position source (optical flow + rangefinder, EKF3 sources);
  - the geofence altitude 1.5 m;
  - the `GUIDED` speed limits;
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

## 5. Tracks and ownership (iteration 2; replaces §4 of `parallel/00_COORDINATION.md` for new work)

Iteration 2 tracks are named **D, E, F** so they're never confused with the iteration 1 tracks A, B, C. A and B only
finish their iteration 1 items (§3), then stop. New worktrees and branches: `swarm-wt-D` / `track/D` and
`swarm-wt-E` / `track/E`. Each track file has the command that creates them.

| Track | Milestones | Worktree / branch | Owns |
|---|---|---|---|
| D: FC | N2, N3, N5, N9, N10 | `swarm-wt-D` / `track/D` | `roles/{fc_params,fc_control,mavlink_router,fc_usb,services}/`, `playbooks/services.yml`, `app/swarm/fc/` (package; replaces `fc.py`), `app/swarm/fcparams/`, `app/swarm/mavlink_link.py`, `app/programs/`, `app/scripts/fc_*.py`, `app/scripts/gripper_test.py`, `inventory/group_vars/drones/fc_params.yml`, their tests |
| E: ToF, comm, API | E0, N4, N8, N7 | `swarm-wt-E` / `track/E` | `app/swarm/{bus,runtime}.py`, `app/swarm/tof/` (replaces `tof.py`), `app/swarm/comm/` (replaces `comm.py`), `app/swarm/api/`, `app/swarm/esp32/`, `app/scripts/{tof_*,i2c_scan,esp32_*}.py`, `roles/{i2c,esp32,wifi_guard,verify}/`, `playbooks/{verify,esp32_flash}.yml`, their tests |
| F: ESP32 firmware | N6 | `/home/akalexsey/AI_Projects/swarm-esp32-fw` / `main` | everything in that repo |
| architect | N1, reviews, merges, N11 docs | main tree / `automate-setup` | `docs/**`, `README.md`, `CLAUDE.md`, the contracts |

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
- E ↔ F: UART v2.

A change to a contract goes through the architect (a proposal on the board), never by editing the contract directly.

## 6. Order and parallelism

```
now        (iteration 1) B: M7 stage 2 (B4) ─► stage 3 (user)    A: A6 (after B4's drone runs)    architect: N1 contracts
after N1   D: N2 ─► N3 ─► N5 ─► N9 ─► N10              E: E0 ─► N4 ─► N8 ─► N7             F: N6 ─► FW READY
end        N11 (all)
```

- drone1 is shared through the lock.
- C needs no drone (laptop USB) until `FW READY`.
- E's N7 waits for `FW READY`.
- D's N3 command part waits for E0.

## 7. Hardware from the user

| Item | Needed for | Notes |
|---|---|---|
| Matek 3901-L0X on an FC UART | N2 flow set, N5/N10 flights | Tell Track D which UART (SERIALx) |
| GPS on the FC | not needed indoors | Install whenever convenient |
| Second ESP32 on the laptop's USB | N6, N7 (mesh peer) | Same model as the drone's, or any ESP32 |
| Final drone power wiring | N5/N10 indoor flights | STATUS lists it as on hold |
| Propeller guards (recommended indoors) | N5/N10 flights | |
| ToF sensor 6 (mux channel 5) | optional | Missing or miswired today |

## 8. Later stages (not iteration 2)
UWB ranging (on the ESP32), device simulation for the swarm logic, follower logic and automatic takeover, a mesh-wide
stop/land, the outdoor profile (GPS, 2.8 m/s, 5 m), automatic arming, the golden SD image (last).
