# swarm-pi: progress and handover

Last updated: 2026-12-02. Branch `automate-setup`, nothing pushed.

The binding spec is [01_Ansible_automation.md](Development_tasks/01_Ansible_automation.md).
This file records where we stopped and how to resume.

## Milestones (spec §12)

| # | Status | Notes |
|---|---|---|
| M1 skeleton, `common`, `boot_config`, vault | **Done** | Verified on drone1: 2nd run `changed=0`, verify all PASS |
| M2 `uart_esp32` + `i2c` + reboot | **Done** | One automatic reboot. `/dev/serial0`→`ttyAMA0`, no getty, `/dev/i2c-1`, `0x70` PASS |
| M3 `python_env`, `app_deploy`, helpers, scripts | **Software done**, ToF OK, ESP32 echo open | Deploy 3–5 s, `i2c_scan` OK, owner-refusal OK, verify 60 PASS / 1 WARN / 0 FAIL. ToF through the mux verified 2026-12-02 |
| M3b-1 `common`: Wi-Fi link heartbeat (`swarm-linkmon`) | **Done** (`19acf9e`) | 2nd run `changed=0`, off/on toggle idempotent, verify 0 FAIL, lines every 60 s |
| M3b-2 `common`: watchdog knob | **Paused mid-task, code uncommitted in the working tree** (see How to resume) | Decided 2026-12-02 (option A): on by default, managed explicitly, can be switched off. Spec §4.1 |
| M4 `esp32` + `esp32ctl` (uart_ota) | Not started | Needs the ESP32 on 5 V VIN and an OTA-capable sketch first |
| M5–M8 | Not started | |

## Open hardware items (blocking)

1. ~~VL53L5CX firmware upload fails through the TCA9548A mux~~ **Resolved 2026-12-02** after the supply voltages were fixed
   (mux on 3.3 V, each ToF on 4.8 V). Three sensors on mux channels 0, 1, 2: upload 2.5–3.5 s at 400 kHz with 0 I2C errors
   (9 uploads); all three ranging together at 15 Hz each for 30 s, 0 errors in 4956 transfers, no kernel I2C messages.
   The 6-sensor design keeps the mux (no LPn address reassignment needed).
   Open: channels 0/1 read 0–7 mm over half the grid (something on or near the lens, e.g. protective film); recheck aimed at a wall.
   A live browser viewer (`tof_web.py`) is being written separately.
2. **ESP32 now powered via VIN at 4.8 V** (2026-12-02). Earlier it ran at **3.9 V** on its 3V3 pin (absolute max 3.6 V).
   Before M4: run a UART loopback test (jumper GPIO14↔GPIO15) to confirm Pi GPIO15 survived 3.9 V logic.
   Find out which sketch is on the ESP32: it was silent at 115200.
3. **Drone1 unreachable from the laptop on 2026-12-02 (~12:26 and ~13:21), NOT a Pi freeze.**
   During the 13:21 outage the heartbeat kept logging (Wi-Fi associated, −49 dBm, gateway ping OK 5–6 ms), the watchdog
   correctly did nothing, and the Pi's Wi-Fi still answered ARP; only laptop→Pi IP traffic (ping, SSH) failed.
   Both outages were preceded by NetworkManager `conflict detected for IP address 192.168.2.169 with host 00:00:00:00:00:00`
   (12:18:13 and 13:18:12; never seen on Nov 29). Working hypothesis: IP/ARP conflict on the home LAN (router or another device).
   Actions: DHCP reservation for drone1 (MAC `88:a2:9e:e1:99:ec` → .169) and check the router's client list.
   Next occurrence, before restarting: `arping -I wlo1 -c3 192.168.2.169` from the laptop (two MACs answering = conflict),
   `ip neigh`, and `journalctl -b -1 -t swarm-linkmon` after the restart.
4. **The power distribution board's AMS1117 3.3 V output is faulty** (3.9 V under load). Don't use it.

## Current bench wiring (drone1, temporary)

- TCA9548A on 3.3 V, SDA/SCL→pins 3/5. Three ToF breakouts on **mux channels 0, 1, 2**, each on 4.8 V. Common GND.
- ESP32 on VIN 4.8 V (UART loopback test still pending).
- Spec changes to the power wiring (§1.1, §1.2 pin 1/17 powering the mux, Appendix A "no separate 3.3 V rail")
  are **on hold** until the final drone wiring is decided.

## Drone1 facts

- IP **192.168.2.169** (the laptop is .160). If `drone1.local` fails, try the IP or `drone1-2.local`.
  An avahi name conflict after quick reboots renamed it once; `sudo systemctl restart avahi-daemon` fixes it.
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

1. Add the avahi self-heal to the heartbeat? (If the announced name isn't `<hostname>.local`, warn and restart avahi.)
2. Set a DHCP reservation for drone1 at 192.168.2.169 (MAC `88:a2:9e:e1:99:ec`) and check the router client list for `.169`. Now **urgent** (outages, open item 3).
3. Which ESP32 sketch should run for M4? (The OTA-capable firmware must be flashed once over USB from the laptop.)

## Notes for the code

- `vl53l5cx_ctypes` must be initialised from the **main thread**: a worker-thread init segfaults on aarch64.
  Relevant for the `swarm-tof` service (M6).
- `tof_read.py` aborts after 5 consecutive I2C errors or a 30 s init timeout (exit code 3). Its hint text still
  suggests a lower `i2c_baudrate`; reword it once the root cause is known.
- `make check` / `make setup` take 3–7 minutes (mostly apt). A reboot inside a play takes 3–4 minutes.
  Prefer `--tags common` / `--tags watchdog` for toggle tests; full `make setup` only for the idempotency pair.

## How to resume (stop point 2026-12-02 ~13:40)

Working tree (not committed):
- **M3b-2 developer work** (lint clean, `make check` OK: only the new dir + drop-in change):
  `roles/common/{defaults/main.yml,handlers/main.yml,tasks/main.yml,tasks/verify.yml}` modified,
  `roles/common/tasks/watchdog.yml` and `roles/common/templates/watchdog-swarm.conf.j2` new.
  Includes the M3b-1 review fix (linkmon verify WARNs on any PRIORITY ≤ 4 line, knob `common_linkmon_warning_priority`).
  Nothing applied to drone1 yet (`/etc/systemd/system.conf.d/` absent, watchdog = OS default 1min/2min).
- **User's own work**: `app/scripts/tof_web.py`, `requirements-dev.txt`. Never stage these in architect/developer commits;
  stage by explicit path. Don't run `make deploy` until the user says `tof_web` is ready.

Steps:
1. `make ping HOST=drone1`. If unreachable: before restarting, run `arping -I wlo1 -c3 192.168.2.169` on the laptop
   (install first: `sudo apt install iputils-arping`; not installed yet) and note the ACT LED.
2. Developer finishes M3b-2 acceptance (spec §4.1 "Hardware watchdog"), with the code already in the tree:
   c. `make setup HOST=drone1` twice → 2nd `changed=0`; `systemctl show -p RuntimeWatchdogUSec -p RebootWatchdogUSec` = 1min/2min;
      drop-in content; `sudo find /proc/1/fd -lname /dev/watchdog0`; `systemd-analyze cat-config systemd/system.conf | grep -i watchdog`.
   d. `.venv/bin/ansible-playbook site.yml -l drone1 --tags common -e common_watchdog_enable=false` twice (2nd `changed=0`) →
      RuntimeWatchdogUSec=0, report whether PID 1 still holds the device; verify with `-e common_watchdog_enable=false` → PASS.
   e. `make setup HOST=drone1` twice → back to 1min/2min, 2nd `changed=0`.
   f. Linkmon disabled-branch verify PASS (`--tags linkmon -e common_linkmon_enable=false`, then verify with the same -e),
      restore immediately with `make setup`.
   g. `make verify HOST=drone1` → 0 FAIL.
   No freeze/crash tests without explicit user approval. On an outage: stop, arping/ping by IP and name, wait 3 min, report.
   Commits: `fix(common): linkmon verify warns on any warning-priority line`, then
   `feat(common): hardware watchdog knob (systemd drop-in, on by default)`. Don't push.
3. Architect reviews M3b-2 (findings blocker/should-fix/nit), updates this table.
4. Then M4 (`esp32` + `esp32ctl`): first the GPIO14↔GPIO15 UART loopback test (user fits the jumper), and the user
   answers question 3 (which OTA-capable sketch).
5. Optional: recheck ToF distances with the sensors aimed at a wall (channels 0/1 read 0–7 mm, open item 1).
