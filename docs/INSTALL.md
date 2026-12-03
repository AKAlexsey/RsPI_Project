# Installing one drone: ESP32 + Raspberry Pi

State on 2026-12-02. Commands run **on the laptop** unless a step says "on the Pi".
Replace `drone1` / `DRONE_1` with your drone.

| Part | Works today? |
|---|---|
| 1. ESP32 firmware over USB | Yes, tested (build `a92b660`) |
| 2–3. Pi: OS, base setup, UART, I2C, Python, app | Yes (milestones M1–M3) |
| 4. Wiring ESP32 ↔ Pi | Not done yet |
| 5. ESP32 update through the Pi (`make flash`) | Code on branch `track/B`, **not merged, not tested on a Pi** |
| 6. Autostart services (M6), flight controller (M5) | M6: yes, tested with stubs. M5: not available yet |

**Two safety rules**
- **Never connect the ESP32 to USB and to the Pi at the same time.** Both drive the same pins and can damage the board.
- **Wire only with everything unpowered.** Propellers off whenever the flight controller is powered.

## 1. Flash the ESP32 (once per board, USB)

1. Disconnect the ESP32 from the Pi (VIN, TX, RX, EN, GND). Plug it into the laptop. Close Arduino IDE.
2. Check that the port is free and the published files are intact:
   ```bash
   cd /home/akalexsey/AI_Projects/swarm-coord/firmware/esp32
   fuser /dev/ttyUSB0          # must print nothing
   sha256sum -c SHA256SUMS     # both lines: OK
   ```
3. Check the chip. **Stop unless it says ESP32 and 4MB**:
   ```bash
   PY=/home/akalexsey/AI_Projects/swarm-esp32-fw/.venv/bin/python
   ESPTOOL=~/.platformio/packages/tool-esptoolpy/esptool.py
   $PY $ESPTOOL --port /dev/ttyUSB0 flash_id
   ```
4. Erase and write (deletes everything on the board, including its ID):
   ```bash
   $PY $ESPTOOL --port /dev/ttyUSB0 erase_flash
   $PY $ESPTOOL --port /dev/ttyUSB0 write_flash 0x0 firmware-merged.bin
   ```
   Use `firmware-merged.bin` at `0x0` for USB. `firmware.bin` is only for updates through the Pi.
5. Check it, then set the drone ID. The ID is stored on the board and survives firmware updates through the Pi:
   ```bash
   $PY /home/akalexsey/AI_Projects/swarm-esp32-fw/tools/devinfo.py --port /dev/ttyUSB0
   cd /home/akalexsey/AI_Projects/swarm-wt-B      # after M4 is merged: the main project folder
   PYTHONPATH=app .venv/bin/python -m swarm.esp32.cli --port /dev/ttyUSB0 --no-gpio set-id DRONE_1
   PYTHONPATH=app .venv/bin/python -m swarm.esp32.cli --port /dev/ttyUSB0 --no-gpio info
   ```
   Expected: `fw: a92b660` (or the current `VERSION`), `id: DRONE_1`, `ota_pending: False`.
   An empty `sha256` is normal after a USB flash. Write down the MAC.
6. Unplug USB.

## 2. Prepare the Pi's SD card

In Raspberry Pi Imager choose **Raspberry Pi OS Lite (64-bit)** and set: hostname `drone1`, user `akalexsey` with a
password, your SSH public key, and your Wi-Fi. Insert the card, power the Pi, wait about 2 minutes, then:
```bash
ssh akalexsey@drone1.local 'hostname; uname -m'     # drone1, aarch64
```
If the name doesn't resolve, use the Pi's IP address from the router. A DHCP reservation per drone avoids this.

## 3. Set up the Pi with Ansible

```bash
cd /home/akalexsey/AI_Projects/Swarm_Intelligence
make deps                   # first time on this laptop
make vault-init             # first time: stores the Pi's sudo password, encrypted
make ping   HOST=drone1
make setup  HOST=drone1     # several minutes, reboots the Pi once
make setup  HOST=drone1     # second run must show changed=0
make verify HOST=drone1     # no FAIL
```
Skip `make vault-init` if the Pi has passwordless sudo (drone1 has).
For a new drone, first add it to `inventory/hosts.yml` and create `inventory/host_vars/droneN.yml` with `drone_id: DRONE_N`.
While several tracks share drone1, run these under the lock (`docs/Development_tasks/parallel/00_COORDINATION.md` §3).

## 4. Connect the ESP32 to the Pi

**First test the Pi's UART** (drone1's pin GPIO15 once saw 3.9 V). Power off, fit a jumper between GPIO14 (pin 8) and GPIO15
(pin 10), power on, then on the Pi:
```bash
swarm-stop
swarm-run esp32_echo_test.py --send loopback --count 3      # must echo "loopback"
```
Power off and **remove the jumper**. If nothing echoes, stop: don't connect the ESP32.

Then, with everything off and **ESP32 USB unplugged**:

| ESP32 pin | Pi |
|---|---|
| VIN | 5 V supply (BEC), **never the 3V3 pin** |
| GND | GND, common with the Pi (e.g. pin 6) |
| TX0 (GPIO1) | GPIO15, pin 10 |
| RX0 (GPIO3) | GPIO14, pin 8 |
| EN | GPIO23, pin 16, through **1 kΩ** |

Check the supply at the ESP32 with a multimeter before connecting it. Don't use the power board's 3.3 V output; it is faulty.

## 5. Update the ESP32 through the Pi (after M4 is merged)

```bash
cd /home/akalexsey/AI_Projects/Swarm_Intelligence
cp ../swarm-coord/firmware/esp32/firmware.bin firmware/esp32/
make setup HOST=drone1                  # installs esp32ctl; also flashes if needed
make flash HOST=drone1                  # FORCE=1 to flash the same image again
ssh akalexsey@drone1.local 'swarm-stop; esp32ctl info'      # fw, MAC and id
make verify HOST=drone1
```
After the first update `sha256` is no longer empty, and a second `make flash` skips. If a new image isn't confirmed
within 30 s, the ESP32 returns to the previous firmware by itself.
Today `make flash` in the main folder answers "not implemented yet (M4)".

## If something goes wrong

| Symptom | Do this |
|---|---|
| Port busy | Close Arduino IDE / serial monitors; `fuser -v /dev/ttyUSB0` |
| Old firmware boots after a USB write | Repeat step 1.4 (erase, then the merged image) |
| ESP32 silent on the Pi | `swarm-stop`, check TX/RX crossing, GND and VIN; then step 1 over USB, harness disconnected |
| `drone1.local` not found | Use the IP address; check the router. After a reboot the Pi may have renamed itself `drone1-2.local` (avahi name conflict): `ssh drone1-2.local sudo systemctl restart avahi-daemon` (task A4 makes the heartbeat do this automatically) |
| `Incorrect sudo password` at `Gathering Facts` | The vault still holds the example value: `make vault-edit`, set `vault_swarm_become_password` to the Pi's password |
