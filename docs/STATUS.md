# swarm-pi: progress and handover

Last updated: 2026-11-29, end of session. Branch `automate-setup`, nothing pushed, working tree clean.

The binding spec is [01_Ansible_automation.md](Development_tasks/01_Ansible_automation.md).
This file records where we stopped and how to resume.

## Milestones (spec §12)

| # | Status | Notes |
|---|---|---|
| M1 skeleton, `common`, `boot_config`, vault | **Done** | Verified on drone1: 2nd run `changed=0`, verify all PASS |
| M2 `uart_esp32` + `i2c` + reboot | **Done** | One automatic reboot. `/dev/serial0`→`ttyAMA0`, no getty, `/dev/i2c-1`, `0x70` PASS |
| M3 `python_env`, `app_deploy`, helpers, scripts | **Software done**, 2 hardware items open | Deploy 3–5 s, `i2c_scan` OK, owner-refusal OK, verify 60 PASS / 1 WARN / 0 FAIL |
| M3b `common`: Wi-Fi link heartbeat + watchdog switch | **Planned, next dev task** | Spec §4.1 (heartbeat committed). Watchdog: knob `common_watchdog_enable`, default **off** (agreed) |
| M4 `esp32` + `esp32ctl` (uart_ota) | Not started | Needs the ESP32 on 5 V VIN and an OTA-capable sketch first |
| M5–M8 | Not started | |

## Open hardware items (blocking)

1. **The VL53L5CX firmware upload fails through the TCA9548A mux, but works when the sensor is wired directly to the Pi.**
   - Direct test (2026-11-29 evening, legacy `test_tof.py`, 400 kHz): the firmware uploaded and live 8×8 frames streamed.
     Sensor, kernel, driver, venv and power are fine.
   - Through the mux (channel 0): EIO on the first long write, at both 400 and 100 kHz.
     The mux ran at 3.9 V earlier and is a generic clone.
   - Channel 1 test (same evening): the sensor is detected at 0x29 on channel 1, but init never finishes
     (100 s timeout; I/O errors are intermittent, not consecutive like on channel 0).
     **Conclusion: the mux itself is faulty or unsuitable**, since both channels fail and direct wiring works.
   - **Next:** replace the TCA9548A (another module, ideally a genuine Adafruit #2717 or SparkFun) and retest
     on channels 0 and 1. Until then, develop with the sensor wired directly. Decide later whether 6 sensors use
     a mux, or LPn-based address reassignment (6 GPIOs, would need spec §1.2 changes).
   - Current wiring: the sensor is on **mux channel 1** (mux VCC→Pi pin 1, SDA/SCL→pins 3/5, sensor VIN→pin 4).
2. **The ESP32 is disconnected.** It ran on a faulty AMS1117 rail at **3.9 V** on its 3V3 pin (absolute max 3.6 V).
   Reconnect it via **5 V → its VIN pin**, never 3V3, and never from the Pi's 3.3 V.
   Before M4: run a UART loopback test (jumper GPIO14↔GPIO15) to confirm Pi GPIO15 survived 3.9 V logic.
   Find out which sketch is on the ESP32: it was silent at 115200.
3. **The power distribution board's AMS1117 3.3 V output is faulty** (3.9 V under load). Don't use it.

## Current bench wiring (drone1, temporary)

- TCA9548A VCC→Pi pin 1 (3V3), SDA/SCL→pins 3/5. ToF breakout on **mux channel 1**, VIN→Pi pin 4 (5V). Common GND.
- ESP32 disconnected.
- Spec changes to the power wiring (§1.1, §1.2 pin 1/17 powering the mux, Appendix A "no separate 3.3 V rail")
  are **on hold** until the final drone wiring is decided.

## Drone1 facts

- IP **192.168.2.169** (the laptop is .160). If `drone1.local` fails, try the IP or `drone1-2.local`.
  An avahi name conflict after quick reboots renamed it once; `sudo systemctl restart avahi-daemon` fixes it.
- Passwordless sudo via `/etc/sudoers.d/010_akalexsey-nopasswd` (manual). No `vault.yml` exists yet;
  run `make vault-init` to store the sudo password for future drones.
- Leftover drift: config.txt **line 6** `dtparam=i2c_arm=on,i2c_arm_baudrate=400000` (added by raspi-config).
  It is harmless and verify WARNs about it. Restore it by hand:
  `sudo sed -i '6s/^dtparam=i2c_arm=on,i2c_arm_baudrate=400000$/#dtparam=i2c_arm=on/' /boot/firmware/config.txt`
- Several unexplained hangs earlier today. One was the broken harness wire, one was the avahi rename,
  others are unexplained. The Wi-Fi heartbeat (M3b) will tell a Wi-Fi stall from a system freeze next time.
  Before power-cycling, note the green ACT LED (off or solid = frozen, flickering = alive).

## Questions waiting for the user

1. Add the avahi self-heal to the heartbeat? (If the announced name isn't `<hostname>.local`, warn and restart avahi.)
2. Set a DHCP reservation for drone1 at 192.168.2.169?
3. Which ESP32 sketch should run for M4? (The OTA-capable firmware must be flashed once over USB from the laptop.)

## Notes for the code

- `vl53l5cx_ctypes` must be initialised from the **main thread**: a worker-thread init segfaults on aarch64.
  Relevant for the `swarm-tof` service (M6).
- `tof_read.py` aborts after 5 consecutive I2C errors or a 30 s init timeout (exit code 3). Its hint text still
  suggests a lower `i2c_baudrate`; reword it once the root cause is known.
- `make check` takes about 2 minutes. A reboot inside a play takes 3–4 minutes.

## How to resume

1. `make ping HOST=drone1`, then `make verify HOST=drone1` (expect 0 FAIL).
2. Replace the mux and retest (above). Alternatively, wire the sensor directly to keep developing ToF code
   (verify then WARNs that 0x70 is missing, which is expected).
3. Start M3b (heartbeat + watchdog switch), then M4 once the ESP32 is on 5 V.
