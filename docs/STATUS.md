# swarm-pi: progress and handover

Last updated: **2026-12-03 evening** (end of day). Branch `automate-setup`, nothing pushed.

The binding spec is [01_Ansible_automation.md](Development_tasks/01_Ansible_automation.md).
This file records where we stopped and how to resume. Architecture: [architecture/README.md](architecture/README.md);
diagnostics on the Pi: [architecture/DIAGNOSTICS.md](architecture/DIAGNOSTICS.md); settings: [CONFIGURATION.md](CONFIGURATION.md).

## Where we stopped

- **drone1 was re-imaged today** (Pi OS Lite 64-bit, Debian 13.8, kernel 6.18.65) and provisioned from scratch with
  Ansible. That was the first clean-install test of the whole playbook. It works:
  - `make setup` twice, second run `changed=0`;
  - `make verify` 86 PASS / 1 WARN / 0 FAIL;
  - the sudo password now comes from the encrypted vault, no manual sudoers.
- **The FC freeze is fixed.** With the Pi OS default USB driver `dwc_otg` (FIQ), opening the ArduPilot FC's port froze
  the Pi 4 of 4 times. With the `dwc2` driver (task A5), the read-only probe works: ArduPilot quad, disarmed,
  `SERIAL0_PROTOCOL` = 2.
- **The avahi rename is fixed** (task A4): after reboots the Pi stays `drone1.local`. 5 + 3 test reboots, all fine.
- **Next step: A2 = M5 part 2 (`mavlink_router`).** Prompt: [A2_M5_fc_mavlink.md](Development_tasks/parallel/A2_M5_fc_mavlink.md).
  The architect starts it as a developer task once the user says "go A2".
- drone1's physical state at the end of the day: FC on USB (`/dev/fc`), battery connected, **propellers off**.
  ESP32 wired to the Pi (UART), runs `a92b660`, id `DRONE_1`. 5 ToF sensors on mux channels 0–4.
  **Disconnect the battery overnight.**

## Milestones (spec §12)

| # | Status | Notes |
|---|---|---|
| M1 skeleton, `common`, `boot_config`, vault | **Done** | Vault path tested on the re-imaged drone 2026-12-03 |
| M2 `uart_esp32` + `i2c` + reboot | **Done** | One automatic reboot. `/dev/serial0`→`ttyAMA0`, no getty, `/dev/i2c-1`, `0x70` PASS |
| M3 `python_env`, `app_deploy`, helpers, scripts | **Done** | ToF through the mux verified 2026-12-02. The ESP32 link was proven in M4 |
| M3b-1 `common`: Wi-Fi link heartbeat (`swarm-linkmon`) | **Done** (`19acf9e`) | Since A4 the line ends with `mdns=<name>` |
| A4 `common`: stable mDNS name | **Done** (`be13fbe`, `cd8a6e1`) | avahi `use-ipv6=no` + heartbeat self-heal. 5 reboots → `drone1.local`; a forced rename healed in 19 s |
| M4 `esp32` + `esp32ctl` (uart_ota) | **Done** (`28f091b`, `dca80e0`) | Flash through the Pi, corrupted image rejected, rollback, skip on unchanged sha. Firmware `a92b660` (Track C) |
| M6 `services` | **Done** (`eb6f05a`..`cf14899`) | Stub services, restart on kill, `swarm.target` |
| M8 `verify` summary | **Done** (`5dbfffc`, `82d5eb6`) | One table per drone, FAIL fails the play, registry `verify_roles` |
| M5 part 1 `fc_usb` (A5) | **Done** (`6115eda`) | `fc_usb_host_driver: dwc2` (host mode), `/dev/fc` rule for `1209:5741`, ModemManager off. Reversible (dwc_otg ↔ dwc2). Probe OK 2026-12-03 20:44 |
| **M5 part 2 `mavlink_router` (A2)** | **Next** | Source build on the Pi (10–20 min), UDP endpoints, replug test (user), 30-min soak |
| M3b-2 `common`: watchdog knob | **Deferred** (README Nice to have) | Code on branch `parked/m3b-2-watchdog`, not tested on the drone |
| M7 `wifi_guard` | **Deferred** (README Nice to have) | Needs M5 part 2 |

## What's left from the initial plan

**Iteration 1 (spec §12):**
1. **M5 part 2, `mavlink_router` (A2):** the only milestone still open. After it, M5 acceptance is complete
   (`swarm-run fc_heartbeat.py` gets HEARTBEAT through UDP 14553).
2. **Rollout to drones 2–5:** per drone:
   - a Pi Imager card (hostname `droneN`, user, SSH key, Wi-Fi);
   - `inventory/hosts.yml` + `host_vars/droneN.yml` (`drone_id: DRONE_N`);
   - the ESP32 flashed once over USB (`docs/INSTALL.md` §1), then `make setup HOST=droneN` twice + `make verify`;
   - FC: ArduPilot + `SERIAL0_PROTOCOL` 2;
   - `drone2` is commented out in the inventory until its Pi exists.
3. **Deferred by decision** (README "Nice to have"): M7 Wi-Fi flight guard, M3b-2 watchdog knob.
4. **Waiting for hardware:** the ESP32 `bootloader` flash method (DevKitC V4 / WROOM-32U boards).
5. **Optional in the spec, not started:** `servo_bench_pwm` (§4.12). The servo is on hold (user decision).

**Hardware/bench items (not Ansible):**
- ToF sensor 6 (mux channel 5) doesn't answer: missing, miswired or unpowered. Skipped for now.
- 5 sensors share the 400 kHz bus at 9.6 Hz each (target 15 Hz). Options: `i2c_baudrate: 1000000`, 4×4 mode,
  or a lower rate.
- ToF channels 0/1 read 0–7 mm on half the grid (lens film?).
- Gripper: needs an FC output set as gripper (`SERVOx_FUNCTION=28`, `GRIP_ENABLE=1`), then `gripper_test.py`.
  Propellers off.
- FC setup in Mission Planner (accel, compass, radio, failsafes, battery monitor) is needed to fly, not to develop.
- Final power wiring of the drone. Spec §1.1/§1.2/Appendix A power changes are on hold until it's decided.

**Out of scope for iteration 1** (spec §13): UWB, swarm behaviour logic, obstacle avoidance (`OBSTACLE_DISTANCE`),
ESP-NOW mesh firmware, ArduPilot parameter management, golden SD image.

**Iteration 2: agreed so far (2026-12-04, the plan document follows after A2 and M7):**

| Item | Parallel? | Agreed shape |
|---|---|---|
| **ArduPilot parameter management** | yes | **Agreed by the user 2026-12-04.** An on-demand tool on the Pi (`dump`, `diff`, `apply`, `get`/`set`) plus an Ansible role. The wanted values live in `group_vars`/`host_vars`. Writes only while disarmed, always after a backup. First values: a unique `SYSID_THISMAV` per drone, the `PRX1_TYPE`/`AVOID_*` avoidance set, the gripper set. Not part of `swarm-fc`. MAVLink component id 194 (spec §1.3.9) |
| ESP-NOW mesh firmware (Track C, C/C++) | yes | Designed with UWB in mind: an empty ranging module, mesh message types and a time base reserved for it, UART protocol v2 |
| Swarm behaviour logic | yes | **Goal (user, 2026-12-04):** (1) a basic API to interact with all systems: objects over the services, read and write; (2) a first program that controls speed, direction and altitude with velocity targets. Contract-first: agree the bus topics/payloads, build each part against fakes with green unit tests, then integrate (SITL on the laptop, then drone1). Hardware: optical flow + lidar and GPS (user installs) |
| `swarm-fc` runtime link | – | Telemetry in (attitude, GPS, battery, ESC RPM if the ESCs report it), `OBSTACLE_DISTANCE` and commands out |
| UWB | last | Needs the user's soldering. Planned on the ESP32. Module model: the user decides (pending) |
| Golden SD image | – | **Postponed to the very last stage** (user, 2026-12-04): Ansible works well for development |

Decided for the velocity program (part 2), user 2026-12-04:
- **Control authority:** by default the pilot arms and switches to `GUIDED` on the transmitter, and can take control
  back at any time (hand over / take over). It must be **configurable** per drone, because follower drones will switch
  to `GUIDED` automatically to follow a leader. Default from the inventory at setup; changeable on an installed Pi
  through a setting (env/config file), and fleet-wide from the laptop with one command.
- **API:** a client library over the services, split into namespaces: `fc`, `esp32`, `tof`.
- **Flow/lidar:** Matek 3901-L0X, wired to the FC (ArduPilot fuses it). The Pi only reads its results over MAVLink.
- **Limits, all configurable:** indoor defaults **0.5 m/s** and **1.5 m** (user 2026-12-04). The outdoor values for later:
  10 km/h (2.8 m/s) and 5 m.
- **Test site: indoors** (the user's flat), first flights with little movement. What gets tested: data exchange over the
  mesh, collision avoidance (keep distance to obstacles), communication with the FC, the servo (gripper via the FC).
  Indoors = optical flow + lidar only (about 2 m ceiling), accepted for now.
- **Simulation** (swarm logic with software-simulated devices): **later stage**, not iteration 2 (user 2026-12-04).
  Unit tests still use fakes.
- **Servo (gripper via the FC): in iteration 2** (user 2026-12-04).
- **Out of scope for iteration 2:** follower logic, automatic takeover, a swarm-wide stop/land over the mesh. Follower
  takeover is manual: ELRS model match (a different receiver ID per drone) plus the goggles channel. The FC failsafes
  stay failsafes only, not a control path.

## How to resume tomorrow

1. Power drone1 (battery or bench supply). Propellers off. Check: `make ping HOST=drone1`, then
   `ssh akalexsey@drone1.local 'ls -l /dev/fc; uptime; journalctl -t swarm-linkmon -n1 -o cat'`
   (expect `/dev/fc -> ttyACM0` and `mdns=drone1.local`).
2. Read the board: `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md` (the end of the file has the latest entries).
3. Tell the architect "go A2". It starts the A2 prompt as a developer task in `swarm-wt-A` (track/A).
   During A2 the user is needed once: unplug the FC USB for 10 s and plug it back in (replug test).
4. After A2: architect review, merge with `git merge --ff-only track/A`, update this file. Then decide on rollout or M7.

Rules, tracks, drone lock, file ownership: [00_COORDINATION.md](Development_tasks/parallel/00_COORDINATION.md).
Worktrees: `swarm-wt-A` (`track/A`, = `automate-setup` after A5), `swarm-wt-B` (`track/B`, idle). Firmware repo:
`/home/akalexsey/AI_Projects/swarm-esp32-fw`. Firmware builds: `swarm-coord/firmware/esp32/`.

## Drone1 facts

- **Use `drone1.local`, never an IP.** The address changes between boots (.169, .145, .146, .147 so far). The laptop's
  `known_hosts` still has the old image's key for the bare IP (`Host key verification failed` by IP); remove it with
  `ssh-keygen -R 192.168.2.147` if needed.
- **Sudo needs the password since the re-image.** Ansible reads it from `inventory/group_vars/drones/vault.yml`
  (encrypted, key `~/.config/swarm-pi/vault-pass`; back that key up). Manual `sudo` asks for it. Without sudo:
  `journalctl -t swarm-linkmon -n1 -o cat` shows throttling, Wi-Fi and the mDNS name every minute.
- The hardware watchdog is on by default (Pi OS, 1 min): a real freeze reboots the Pi within about 1 min.
- USB host driver: `dwc2` (A5). Check: `ls /sys/bus/platform/drivers/dwc2/` lists `3f980000.usb`.
- FC: GEPRC Taker H743, ArduPilot, USB `1209:5741`, serial `ArduPilot_GEPRC_TAKER_H743_31004C001351333335333233`.
- ESP32: DOIT DevKit V1, MAC `8C:94:DF:60:CD:A4`, fw `a92b660`, id `DRONE_1`. Wiring: VIN ← 5 V, GND,
  TX0 → GPIO15, RX0 ← GPIO14, EN ← 1 kΩ ← GPIO23. Its USB stays unplugged while it's wired to the Pi.
- Pi power: USB power-only cable from the power distribution board (4.9 V). The PDB's AMS1117 3.3 V output is faulty
  (3.9 V under load): don't use it.

## Known issues

- **Laptop loses drone1 roughly hourly** (router Wi-Fi group-key renewal; NetworkManager logs an IP conflict at xx:18).
  The Pi stays up. The Speedport setting can't be changed; accepted. On an outage, post `OUTAGE` on the board; the user
  restarts the drone. Details: [Extend_drone_connection_length.md](Extend_drone_connection_length.md).
- Each `make setup` takes about 8–9 minutes on the Zero 2W; a reboot inside a play adds 1–2 minutes.
- In `make check`, verify shows FAIL for settings not yet applied (for example avahi on a fresh drone). Check mode
  never fails the play.
- The `dwc_otg` module still prints its init lines at boot under `dwc2`; it's built in, and nothing is bound to it.

## Local-only files (gitignored, user decision 2026-12-03)

- `inventory/group_vars/drones/vault.yml`: the encrypted sudo password, **never committed**. Each control laptop creates
  its own with `make vault-init`; a worktree needs a copy. Lost? Run `make vault-init` again with the Pi's password.
- `firmware/esp32/` artifacts (`firmware.bin`, `firmware-merged.bin`, `VERSION`, `SHA256SUMS`): copied from
  `swarm-coord/firmware/esp32/`. In place since 2026-12-03 (the next `make setup` records the flashed hash; it doesn't
  reflash, the ESP32 already runs `a92b660`).

## Notes for the code

- `vl53l5cx_ctypes` must be initialised from the **main thread**: a worker-thread init segfaults on aarch64.
  Relevant for the real `swarm-tof` service.
- A role's `verify.yml` must not use another role's defaults, and must guard filters against empty probe output
  (`docs/ADDING_A_ROLE.md` §5).
- Prefer `--tags <role>` for toggle tests; run the full `make setup` only for the idempotency pair.
