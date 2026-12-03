# swarm-pi: progress and handover

Last updated: 2026-12-03. Branch `automate-setup`, nothing pushed.

The binding spec is [01_Ansible_automation.md](Development_tasks/01_Ansible_automation.md).
This file records where we stopped and how to resume.

## Milestones (spec §12)

| # | Status | Notes |
|---|---|---|
| M1 skeleton, `common`, `boot_config`, vault | **Done** | Verified on drone1: 2nd run `changed=0`, verify all PASS |
| M2 `uart_esp32` + `i2c` + reboot | **Done** | One automatic reboot. `/dev/serial0`→`ttyAMA0`, no getty, `/dev/i2c-1`, `0x70` PASS |
| M3 `python_env`, `app_deploy`, helpers, scripts | **Software done**, ToF OK, ESP32 echo open | Deploy 3–5 s, `i2c_scan` OK, owner-refusal OK, verify 60 PASS / 1 WARN / 0 FAIL. ToF through the mux verified 2026-12-02 |
| M3b-1 `common`: Wi-Fi link heartbeat (`swarm-linkmon`) | **Done** (`19acf9e`) | 2nd run `changed=0`, off/on toggle idempotent, verify 0 FAIL, lines every 60 s |
| M3b-2 `common`: watchdog knob | **Deferred** (README Nice to have). Code parked on branch `parked/m3b-2-watchdog` | Decided 2026-12-02 (option A): on by default, managed explicitly, can be switched off. Spec §4.1 |
| M4 `esp32` + `esp32ctl` (uart_ota) | **Done** (`28f091b`, collected facts `dca80e0`) | Verified on drone1 2026-12-03 (Track B phase 3): UART link, reset/hello, `make flash FORCE=1` through the Pi, corrupted image rejected (`sha256`), second flash skips, `--no-confirm` rollback, setup pair `changed=0`, MAC/fw in `inventory/collected/drone1.yml`. Firmware `a92b660` (Track C), ESP32 id `DRONE_1`. Open: `bootloader` method waits for the DevKitC V4 boards |
| M6 `services` | **Done** (`eb6f05a`, review fixes `8fa7c60`..`cf14899`) | Verified on drone1 2026-12-03: 2nd `make setup` `changed=0`, verify 0 FAIL, kill → restart in ~2 s, item removal, deploy restarts `swarm.target` only if active, entry checks. Minor known issues: README Known Issues, [A1 handoff §9](Development_tasks/parallel/A1_M6_handoff.md) |
| M5 `fc_usb` + `mavlink_router` | **Blocked 2026-12-03:** ArduPilot flashed (USB `1209:5741`). Opening `/dev/ttyACM0` freezes drone1 (4 of 4, no kernel message; the freeze happens at the port open, before any MAVLink read). Same with the FC on battery power, so not power. Suspect: `dwc_otg` FIQ host driver. Decided (user, 2026-12-03): `fc_usb_host_driver: dwc2` (host mode) before the FC is reconnected, spec §4.5. drone1 re-imaged 2026-12-03; first `make setup` hung at the reboot because avahi renamed the Pi `drone1-2.local`: fixed and merged (task A4, `cd8a6e1`). Next: A5 (`dwc2` driver, FC disconnected) | Prompt `parallel/A2_*`, debug `parallel/A3_*`. Propellers removed |
| M7 `wifi_guard` | **Deferred** (README Nice to have) | |
| M8 `verify` summary | **Done** (`5dbfffc`) | Verified on drone1 2026-12-03: `make verify` 78 PASS / 1 WARN / 0 FAIL, exit 0; `-e drone_id=drone9` and a stopped `swarm-tof` → FAIL named, exit 2; setup pair 2nd run `changed=0`; `site.yml --tags verify` prints the full table. Registry `verify_roles`; `fc_usb`, `mavlink_router`, `wifi_guard` listed as not implemented yet. Follow-ups done (`82d5eb6`): dead `result_format` line removed (JSON output kept: YAML folds long table rows), `drone2` commented out of the inventory until its Pi is set up |

## Open hardware items (blocking)

1. ~~VL53L5CX firmware upload fails through the TCA9548A mux~~ **Resolved 2026-12-02** after the supply voltages were fixed
   (mux on 3.3 V, each ToF on 4.8 V). Three sensors on mux channels 0, 1, 2: upload 2.5–3.5 s at 400 kHz with 0 I2C errors
   (9 uploads); all three ranging together at 15 Hz each for 30 s, 0 errors in 4956 transfers, no kernel I2C messages.
   The 6-sensor design keeps the mux (no LPn address reassignment needed).
   Open: channels 0/1 read 0–7 mm over half the grid (something on or near the lens, e.g. protective film); recheck aimed at a wall.
   A live browser viewer (`tof_web.py`) is being written separately.
2. **ESP32 now powered via VIN at 4.8 V** (2026-12-02). Earlier it ran at **3.9 V** on its 3V3 pin (absolute max 3.6 V).
   ~~UART loopback test~~ done: the Pi↔ESP32 UART link works (M4 phase 3 on drone1, 2026-12-03).
   ESP32 sketch: replaced by the Track C firmware `a92b660` (2026-12-03).
3. **Update 2026-12-03:** the outages follow the router's hourly Wi-Fi group-key renewal (about :23 past each hour,
   4 of 4 on 2026-12-03). The Speedport setting can't be changed; accepted. Since 2026-12-03 15:25 (user): no time window; on an outage post OUTAGE and the user restarts the drone.
   **Update 15:20:** the drone journal also shows NetworkManager `conflict detected for IP address ... with host
   00:00:00:00:00:00` every hour at **xx:18:13** (every hour since 2026-11-29, 5 min before each rekey), and the 15:18 outage
   began at that conflict, before the rekey. The user sees no fixed time (the address changes some 30-40 min after a
   start); the cause is open.
   See [Extend_drone_connection_length.md](Extend_drone_connection_length.md). Earlier notes:
   **Drone1 unreachable from the laptop on 2026-12-02 (~12:26 and ~13:21), NOT a Pi freeze.**
   During the 13:21 outage the heartbeat kept logging (Wi-Fi associated, −49 dBm, gateway ping OK 5–6 ms), the watchdog
   correctly did nothing, and the Pi's Wi-Fi still answered ARP; only laptop→Pi IP traffic (ping, SSH) failed.
   Both outages were preceded by NetworkManager `conflict detected for IP address 192.168.2.169 with host 00:00:00:00:00:00`
   (12:18:13 and 13:18:12; never seen on Nov 29). Working hypothesis: IP/ARP conflict on the home LAN (router or another device).
   Actions: DHCP reservation for drone1 (MAC `88:a2:9e:e1:99:ec` → .169) and check the router's client list.
   Next occurrence, before restarting: `arping -I wlo1 -c3 192.168.2.169` from the laptop (two MACs answering = conflict),
   `ip neigh`, and `journalctl -b -1 -t swarm-linkmon` after the restart.
4. **The power distribution board's AMS1117 3.3 V output is faulty** (3.9 V under load). Don't use it.

## Hardware check 2026-12-02 16:15 (drone1 fully assembled, battery connected 25.2 V)

- **Flight controller:** USB OK (`/dev/ttyACM0`, `0483:5740`), but it runs **Betaflight 4.5.1** (target GEPRC_TAKER, STM32H743),
  **not ArduPilot** as the spec assumes (§1.3.5). Read-only MSP probe: disarmed, IMU + baro alive, vbat 25.2 V; the current
  reading is 25.4 A at idle (uncalibrated current sensor). Betaflight has no MAVLink over USB, so M5, the gripper via
  `MAV_CMD_DO_GRIPPER`, M7 and the avoidance plan all need ArduPilot. **Decided (F1 = A): the user flashes ArduPilot**,
  then announces it; M5 (prompt `parallel/A2_M5_fc_mavlink.md`) starts after that.
- **ToF:** mux OK; sensors on channels 0–4 (5 of 6). **Channel 5: nothing answers** (sensor 6 missing/miswired/unpowered). Skipped for now (user decision).
  All 5 ranging together for 20 s: 0 I2C errors in 2768 transfers, but only **9.6 Hz each** (target 15 Hz): the shared
  400 kHz bus limits the total to ~48 frames/s. Options later: `i2c_baudrate: 1000000`, 4×4 only, or a lower per-sensor rate.
- **ESP32:** on the laptop USB (not wired to the Pi). Track C done 2026-12-03; next: user rewires it for Track B phase 3.
- **Servo:** not touched for now (user decision). Existing: `gripper_test.py` (MAVLink, needs ArduPilot + an FC output set
  as gripper); the `servo_bench_pwm` role (Pi GPIO18) is not implemented.

## Current bench wiring (drone1, temporary)

- TCA9548A on 3.3 V, SDA/SCL→pins 3/5. Three ToF breakouts on **mux channels 0, 1, 2**, each on 4.8 V. Common GND.
- ESP32 on VIN 4.8 V (UART loopback test still pending).
- Spec changes to the power wiring (§1.1, §1.2 pin 1/17 powering the mux, Appendix A "no separate 3.3 V rail")
  are **on hold** until the final drone wiring is decided.

## Drone1 facts

- **Use `drone1.local`, never an IP:** the address changes between boots (.169, .145, .146 so far). If `drone1.local` fails, try the IP or `drone1-2.local`.
  The avahi rename to `drone1-2.local` after a reboot is **fixed** (task A4, 2026-12-03): IPv6 off for avahi, plus a
  heartbeat self-heal. 5 reboots in a row came back as `drone1.local`.
- Passwordless sudo via `/etc/sudoers.d/010_akalexsey-nopasswd` (manual). No `vault.yml` exists yet;
  run `make vault-init` to store the sudo password for future drones.
- **Hardware watchdog is ON by default on this image:** `raspberrypi-sys-mods` ships
  `/usr/lib/systemd/system.conf.d/40-rpi-enable-watchdog.conf` (`RuntimeWatchdogSec=1m`, `RebootWatchdogSec=2m`);
  PID 1 holds `/dev/watchdog0` (BCM2835, timeout 60 s). So a real kernel/PID 1 freeze reboots the Pi within ~1 min;
  the earlier hangs that needed a power cycle were therefore probably not full system freezes.
- `iw` is in `/sbin` (not in a normal user's PATH); `vcgencmd` needs `/dev/vcio` (root-only).
- Leftover drift: config.txt **line 6** `dtparam=i2c_arm=on,i2c_arm_baudrate=400000` (added by raspi-config).
  It is harmless and verify WARNs about it. Restore it by hand:
  `sudo sed -i '6s/^dtparam=i2c_arm=on,i2c_arm_baudrate=400000$/#dtparam=i2c_arm=on/' /boot/firmware/config.txt`
- Several unexplained hangs earlier today. One was the broken harness wire, one was the avahi rename,
  others are unexplained. The Wi-Fi heartbeat (M3b) will tell a Wi-Fi stall from a system freeze next time.
  Before power-cycling, note the green ACT LED (off or solid = frozen, flickering = alive).

## Questions waiting for the user

1. ~~Add the avahi self-heal to the heartbeat?~~ Done in task A4 (2026-12-03).
2. Set a DHCP reservation for drone1 at 192.168.2.169 (MAC `88:a2:9e:e1:99:ec`) and check the router client list for `.169`. Now **urgent** (outages, open item 3).
3. ~~Which ESP32 sketch should run for M4?~~ Answered: the Track C firmware (`a92b660`), flashed over USB per README "Flash the ESP32".

## Notes for the code

- `vl53l5cx_ctypes` must be initialised from the **main thread**: a worker-thread init segfaults on aarch64.
  Relevant for the `swarm-tof` service (M6).
- `tof_read.py` aborts after 5 consecutive I2C errors or a 30 s init timeout (exit code 3). Its hint text still
  suggests a lower `i2c_baudrate`; reword it once the root cause is known.
- `make check` / `make setup` take 3–7 minutes (mostly apt). A reboot inside a play takes 3–4 minutes.
  Prefer `--tags common` / `--tags watchdog` for toggle tests; full `make setup` only for the idempotency pair.

## How to resume (parallel development since 2026-12-02)

- Rules, tracks, drone lock, board: `docs/Development_tasks/parallel/00_COORDINATION.md`.
- Board (cross-track messages): `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`. Read it first.
- Track prompts: `docs/Development_tasks/parallel/` (`A1_M6_services.md`, `A2_M5_fc_mavlink.md` (when the FC is connected),
  `B_M4_esp32ctl.md`, `C_esp32_firmware.md`).
- Worktrees: `/home/akalexsey/AI_Projects/swarm-wt-A` (`track/A`), `/home/akalexsey/AI_Projects/swarm-wt-B` (`track/B`);
  firmware repo `/home/akalexsey/AI_Projects/swarm-esp32-fw` (created by Track C).
- User to-dos: DHCP reservation for drone1 (`88:a2:9e:e1:99:ec` → .169) and `sudo apt install iputils-arping`;
  later the FC on USB (props off), the UART loopback jumper and the ESP32 rewiring (Track B phase 3).
- Architect: review each `READY:` on the board, merge with `git merge --ff-only track/X`, keep this table current.
