# Swarm Intelligence Raspberry Pi Tools

Minimal tooling for preparing DietPi boot configuration files.


## Setup Python environment and ToF Sensors.

Install deps 

```
sudo apt update && \
    sudo apt install python3-venv python3-full && \
    sudo apt install -y i2c-tools && \
    python -m pip install --upgrade pip && \ 
    python3 -m venv .venv && \
    source .venv/bin/activate && \
    pip3 install numpy && \
    pip3 install vl53l5cx-ctypes --break-system-packages
```

Setup i2c interfaces

```
i2cset -y 1 0x70 0x01
i2cset -y 1 0x70 0x02 

# Check they setup
i2cdetect -y 1
```

# Install ToF sensors


sudo raspi-config

Interface Options → I2C → Enable, then reboot.

Bump the I²C speed for the VL53L5CX firmware upload (add to /bootfs/config.txt):

```
dtparam=i2c_arm=on,i2c_arm_baudrate=400000
```

Ensure that it setup

```
grep i2c_arm /boot/firmware/config.txt
```


sudo apt install -y i2c-tools
i2cdetect -y 1

i2cset -y 1 0x70 0x01    # select channel 0
i2cdetect -y 1            # expect 0x29 to appear

i2cset -y 1 0x70 0x02    # channel 1
i2cdetect -y 1


pip3 install vl53l5cx-ctypes --break-system-packages

### Testing

script test_scripts/test_tof.py

Install Numpy as it used to numalize Array of paramters

Inside virtual environment

```
pip3 install numpy
```

Run test 

```
source .venv/bin/activate


timeout --signal=SIGKILL 30 python3 scripts/test_tof.py

timeout --signal=SIGKILL 30 python3 scripts/test_tof_4x4.py 700


timeout --signal=SIGKILL 30 python3 scripts/test_tof_4x4_test.py
```

### Debug ToF sensors

`tof_web.py` shows the live distance grid of every VL53L5CX sensor behind the TCA9548A mux in a browser.
It is a bench tool that you start by hand over SSH. It is not a systemd service and doesn't start on boot.

Prerequisites:

- The drone is provisioned (`make setup HOST=drone1`) and the app is deployed (`make deploy HOST=drone1`).
- No other process holds `/dev/i2c-1`. Stop the swarm services with `swarm-stop` and close any running `tof_read.py`.
  Otherwise the tool refuses to start and names the process that holds the bus.

Start (from the laptop):

```
ssh -t akalexsey@drone1.local 'swarm-run tof_web.py --channels 0-2'
```

Use `ssh -t` so that Ctrl-C reaches the drone. Without it, the tool can keep running and hold the I2C bus after you
disconnect.

The tool starts the sensors one after another (about 3 s each), then prints the URL. Open it in a browser on the
same network, a phone included:

```
http://drone1.local:8080
```

Stop it with Ctrl-C in the SSH session. It stops every sensor and switches the mux off.

Parameters:

| Option | Default | Meaning |
|---|---|---|
| `--channels` | `0-5` | Mux channels to show, e.g. `0-2`, `0,3`, `0-7` |
| `--res` | `4` | Grid size: `4` (4×4) or `8` (8×8) |
| `--freq` | `15` | Ranging frequency in Hz. Allowed: 1–60 at 4×4, 1–15 at 8×8 |
| `--port` | `8080` | HTTP port |
| `--bind` | `0.0.0.0` | Listen address (`0.0.0.0` = all interfaces) |
| `--bus` | `1` | I2C bus number (`/dev/i2c-N`) |
| `--mux` | `0x70` | TCA9548A address |
| `--raw` | off | Show the sensor buffer order (no left-right mirroring to scene orientation) |
| `--init-timeout` | `30` | Give up on one sensor if it isn't started within this many seconds |
| `--max-i2c-errors` | `5` | Give up on one sensor after this many I2C errors in a row |

Examples:

```
swarm-run tof_web.py                                # channels 0-5, 4x4 @ 15 Hz
swarm-run tof_web.py --channels 0-2 --res 8         # 8x8 detail
swarm-run tof_web.py --channels 0-5 --freq 8        # many sensors: lower, steadier rate
swarm-run tof_web.py --port 8081                    # if 8080 is taken
```

What the page shows:

- One card per channel. The header shows the channel, state, fps, sensor die temperature, I2C errors and the age of
  the last frame.
- Card states:
  - `ok`: frames arrive.
  - `absent`: no sensor answers at 0x29 on that channel.
  - `init_failed`: the sensor didn't start. The reason is shown.
  - `stale`: no frame for more than 1 s.
- Cell colour shows distance: red is near, blue is far. The scale is 0–2000 mm by default and can be changed at the
  top of the page.
- Cell styling by target status:
  - `5`: plain cell, valid reading.
  - `6` / `9`: small marker, valid with lower confidence.
  - `4` / `13`: hatched and dimmed with `?`, suspect reading (crosstalk or a reflection).
  - `255`: grey `----`, no target.
- A "Disconnected" banner appears if the drone stops answering. The page reconnects by itself.

Data for scripts and debugging (from the laptop):

```
curl -s http://drone1.local:8080/api/frames | jq '.[] | {channel,state,fps,i2c_errors}'   # one snapshot
curl -sN http://drone1.local:8080/events                                                  # live stream (SSE)
```

Notes:

- Sensors are detected only at start. After you connect more sensors, restart the tool. Connect sensors with the power
  off. Channels 6–7 need `--channels 0-7`.
- All sensors share one 400 kHz I2C bus. With many sensors or `--res 8`, fps per sensor drops. Lower `--freq` to get
  a steady rate. Keep `i2c_errors` at 0 and check `vcgencmd get_throttled` (`0x0` = power OK).
  Measured on drone1 (3 sensors, channels 0–2): 4×4 → 15 fps each; 8×8 → about 6 fps each (asked for 15).
- A sensor that fails quickly at start (e.g. doesn't answer) is shown as `init failed` and the others keep running.
  But if a sensor hangs or throws I2C errors in the middle of its firmware upload, the driver can't be recovered. The
  tool then switches the mux off and exits with code 3 about `--init-timeout` + 10 s after the start. Start again
  without that channel, e.g. `--channels 0,2`.
- Exit codes:
  - `0`: stopped with Ctrl-C.
  - `1`: no sensor could be started.
  - `2`: bad arguments, or the port is in use.
  - `3`: the I2C bus is held by another process, or a sensor hung during its firmware upload.

Possible improvements (not planned yet):

- **Show the page while sensors start.** Today the page is served only after every sensor has started (about 3 s per
  sensor, 15–20 s with six). An `initializing` card state would let the page open at once, with each card turning
  `ok` as its sensor comes up.
- **More than 8 sensors.** The tool drives one mux (`--mux`). A second TCA9548A at another address (e.g. 0x71) would
  need support for several muxes and a spec decision first.
- **`tof_read.py` and Ctrl-C.** When `tof_read.py` is started in the background from a non-interactive shell, it
  ignores SIGINT (the shell sets it to ignored). It stops with SIGTERM. An explicit SIGINT handler would make both
  behave the same.

### Test servo

Install dependencies

```
// Install library specific configuration for Python. To compile C packages
sudo apt update

sudo apt install swig python3-dev python3.13-dev python3-lgpio liblgpio-dev -y 



// Install library

pip3 install lgpio
```

### Test ESP 32

Install dependencies

```
// Install Arduino IDE

// Necessary for running IDE
sudo apt install libfuse2t64
```

Enable UART hardware

```
# Check if UART enabled
sudo raspi-config

# Interface Options
# → Serial Port
# → "Would you like login shell over serial?" → NO
# → "Would you like serial port hardware enabled?" → YES
# → Finish → Reboot

sudo reboot
```

Install libraries for testing

```
# Check if already installed
python3 -c "import serial; print('pyserial OK!')"

# If not installed:
pip3 install pyserial

# Or system-wide:
sudo apt install python3-serial -y
```

### Flash the ESP32

Writes the swarm firmware (JSON link + UART update) to a DOIT ESP32 DevKit V1 from the laptop over USB.
You do this **once per board**. After M4 is merged, later updates go through the Pi ([docs/INSTALL.md](docs/INSTALL.md), step 5).

**Before you start**
- **Unplug the ESP32 from the Pi** (VIN, TX, RX, EN, GND). Never connect USB and the Pi at the same time: it can damage the board.
- Close Arduino IDE and every serial monitor.
- Flashing **erases the whole board**, including the old sketch and the drone ID.

Run everything in the same terminal. Change the port if yours isn't `/dev/ttyUSB0`.

```bash
PORT=/dev/ttyUSB0
FW=/home/akalexsey/AI_Projects/swarm-esp32-fw                # firmware source and tools
PY=$FW/.venv/bin/python
ESPTOOL=~/.platformio/packages/tool-esptoolpy/esptool.py

# 1. The port must be free (prints nothing) and the files intact (two lines "OK")
fuser $PORT
cd /home/akalexsey/AI_Projects/swarm-coord/firmware/esp32
sha256sum -c SHA256SUMS

# 2. Check the chip. STOP unless it says "Chip is ESP32" and "Detected flash size: 4MB"
$PY $ESPTOOL --port $PORT flash_id

# 3. Erase, then write
$PY $ESPTOOL --port $PORT erase_flash
$PY $ESPTOOL --port $PORT --baud 460800 write_flash 0x0 firmware-merged.bin

# 4. Check: prints the firmware version and the MAC
$PY $FW/tools/devinfo.py --port $PORT
cat VERSION
```

The check is good when:
- `fw` equals `VERSION`, `partition` is `ota_0` and `ota_pending` is `False`.
- `id` and `sha256` are empty. That is normal after a USB flash; write down the `mac`.

Use `firmware-merged.bin` at `0x0` for USB. `firmware.bin` is only for updates through the Pi.

**Set the drone ID** (stored on the board, survives updates through the Pi). Until Track B is merged, run it from its folder:

```bash
cd /home/akalexsey/AI_Projects/swarm-wt-B
PYTHONPATH=app .venv/bin/python -m swarm.esp32.cli --port $PORT --no-gpio set-id DRONE_1
PYTHONPATH=app .venv/bin/python -m swarm.esp32.cli --port $PORT --no-gpio info      # id: DRONE_1
```

Unplug USB before you wire the ESP32 to the Pi. Wiring and Pi setup: [docs/INSTALL.md](docs/INSTALL.md).

**Changed the firmware code?** Build it, then flash `dist/firmware-merged.bin` instead of the published file
(in step 3 use `$FW/dist/firmware-merged.bin`). Commit first: `make package` refuses uncommitted changes.
One-time toolchain setup: `README.md` in that folder.

```bash
cd $FW && make test && make package
```

| Problem | Fix |
|---|---|
| `Permission denied` on the port | `sudo usermod -aG dialout $USER`, then log out and in |
| Port busy | `fuser -v $PORT` shows the program; close it |
| `Failed to connect` | Try another USB cable or port (some are charge-only). Hold the **BOOT** button while it says `Connecting...` |
| Old firmware still boots | Repeat step 3, including the erase |


## Run the swarm services (M6)

Architecture (roles, services, data paths): [docs/architecture/README.md](docs/architecture/README.md).
Finding and diagnosing the services on the Pi (`ps`, systemd, logs): [docs/architecture/DIAGNOSTICS.md](docs/architecture/DIAGNOSTICS.md).
All deployment settings (what they configure, values, how to apply): [docs/CONFIGURATION.md](docs/CONFIGURATION.md).
Writing a program for the drone (`swarm.api`: FC, ToF, mesh, UWB): [docs/api/SWARM_API.md](docs/api/SWARM_API.md).

After the [initial Pi setup](docs/INSTALL.md#3-set-up-the-pi-with-ansible), systemd starts `swarm-comm`,
`swarm-tof` and `swarm-fc` at boot. `swarm-logic` is disabled until application logic is implemented.
The current applications are heartbeat/IPC stubs: they log every 10 seconds and do not open hardware devices.
If a running service crashes, systemd restarts it after about 2 seconds.

**Apply configuration and check it — on the laptop:**

```bash
cd /home/akalexsey/AI_Projects/Swarm_Intelligence
DRONE_LOCK=/home/akalexsey/AI_Projects/swarm-coord/drone1.lock
flock -w 3600 "$DRONE_LOCK" make services HOST=drone1   # apply units and enabled/disabled states
flock -w 3600 "$DRONE_LOCK" make verify HOST=drone1     # services checks should all PASS
```

`make setup HOST=drone1` also includes the services role. To deploy application changes, use
`make deploy HOST=drone1`; changed app files restart the application stack (`swarm.target`) only if it is
running. A stack stopped with `swarm-stop` stays stopped after a deployment.
During parallel development, run drone commands under the shared lock described in
[the coordination rules](docs/Development_tasks/parallel/00_COORDINATION.md#3-the-drone-lock-the-only-orchestration-needed).

**Control services and inspect logs — on the Pi:** open a Pi shell from the laptop. This holds the shared
lock while you work; run `exit` when finished so other tracks can use the drone.

```bash
flock -w 3600 /home/akalexsey/AI_Projects/swarm-coord/drone1.lock \
    ssh akalexsey@drone1.local
```

Use these commands as needed:

| Command | What it does |
|---|---|
| `swarm-status` | Show service states, restart counts, PIDs and device owners |
| `swarm-stop` | Stop the application stack (`swarm.target` and its services) |
| `swarm-start` | Start the enabled application services |
| `swarm-logs` | Follow the swarm journal; Ctrl-C leaves the services running |
| `swarm-logs tof` | Follow one service (`comm`, `tof`, `fc` or `logic`) |
| `journalctl -u swarm-tof -n 50 --no-pager` | Print recent ToF service logs without following them |
| `sudo systemctl restart swarm-tof` | Restart one service without restarting the other applications |

`swarm-stop` leaves `swarm-linkmon.timer` running. Stop the application stack before bench tools only when
the services use the same devices; today's stubs do not. Finish the bench tool before running `swarm-start`.
Stopping services is temporary: with the defaults, a reboot, `make services` or `make setup` can start them
again. A deployment does not start a stopped stack.

**Change which services run:** edit `swarm_services` in
[inventory/group_vars/drones/main.yml](inventory/group_vars/drones/main.yml), then run `make services HOST=drone1`.
Set an item's `enabled: false` to stop it and disable it. Removing an item also removes its old managed unit;
units owned by other roles, such as link monitoring, are preserved.

Each item is checked before anything on the drone changes: `name` and `exec` must be non-empty text, `after` and
`devices` must be lists (`after: [mavlink-router]`, not `after: mavlink-router`), and `enabled` must be true or
false. A bad item stops the run with a message that names the item and the wrong field.

`services_autostart: true` is the default and stays enabled on drone1. Setting it to `false` disables target
autostart and leaves already running enabled services alone; use `swarm-stop` to stop them immediately.
With `restart_on_deploy: true`, deploying changed app files restarts the target only if it is active, so a
stack that is stopped (by `swarm-stop` or because `services_autostart` is `false`) stays stopped.


## Nice to have (deferred)

Agreed with the user on 2026-12-02. These are not needed for the current development; pick them up later.

| Item | Why deferred | Where it stands |
|---|---|---|
| **M3b-2: hardware watchdog setting** (`common_watchdog_enable`, spec §4.1) | Raspberry Pi OS already enables the watchdog (1 min). The setting only makes it explicit and lets you switch it off | Code written, lint clean, **not tested on the drone**: branch `parked/m3b-2-watchdog` (`78f9a1a`). The branch also contains the M3b-1 review fix (the heartbeat verify check WARNs on any warning-level line, not only `ping=fail`) |
| **M7: Wi-Fi flight guard** (`wifi_guard`, spec §8) | Only needed for real flights at distance. The default mode is `off` anyway | Not started. Needs M5 (mavlink-router UDP 14552). Propellers removed for every test |


## Known Issues

| Issue | Impact | Where it stands |
|---|---|---|
| **drone1 sometimes unreachable from the laptop** (the drone keeps running; seen near the hourly NetworkManager IP-conflict event at about :18 and the router key renewal at about :23) | The laptop loses drone1 (SSH, ping, `drone1.local`) although the drone keeps running and reaches the router; a restart brings it back | The router's setting can't be changed (Telekom Speedport). Accepted on 2026-12-03: no time window for runs; on an outage the user restarts the drone. Option B (drone reconnects by itself) deferred. See [Extend_drone_connection_length.md](docs/Extend_drone_connection_length.md) |
| **Service list error message tested on the laptop only** (`services` role, M6) | None expected. A run with a bad `swarm_services` item still stops before any change; that was tested on drone1. Only the newer message, which names the wrong field, was not seen on a drone run | Accepted by the user on 2026-12-03. Check it the next time a bad item reaches a drone |
| **A late `uwb_config` answer is ignored** (`swarm-comm`, U5) | None today (no UWB firmware yet). If the ESP32 answers `uwb_config` after `swarm-comm` gave up (2 tries, 1 s each), `esp32.service` stays `degraded` ("uwb_config not answered") until the next ESP32 reset or service restart, although the ESP32 did apply the values | Found in the U5 review (2026-12-07). Fix when U4 firmware exists, if it shows up on hardware |
| **`swarm-comm` restarts twice in one `make setup`** when both `esp32.env` and the app change (the env handler and the deploy restart) | A second short mesh/state gap of a few seconds on that run only | Seen in U5 part B (2026-12-07). Harmless; could be merged into one restart later |
| **`drone.tof.frames` / `points` docstring says `{sensor: ...}`** but the keys are sensor **indices** (int, the order of `tof_sensors`) | Doc only. [docs/api/SWARM_API.md](docs/api/SWARM_API.md) states it correctly | Found while writing N11 docs (2026-12-07) |
| **`swarm-fc` altitude ceiling can be passed by a few cm** (D4) | A climb is cut to 0 only once the altitude (10 Hz `LOCAL_POSITION_NED`) reads at or above `max_alt_m`; with 0.3 m/s that is about 3–6 cm over. The Pi altitude controller itself approaches its target without overshoot | Found in D4 (2026-12-08). Later: limit `up` to the remaining headroom, or an FC fence (N2b) |
| **The GUIDED path of `swarm-fc` is proven only with the fake FC** (D4) | Setpoints, hold, altitude control and the gripper have never reached a real FC: drone1 has no position estimate (no GPS, no Matek), so ArduCopter won't enter GUIDED | By design for D4. The first real test is N10 (Matek installed, user present, propellers off); the gripper on hardware is N9 |
| **The test fake FC keeps flying the last velocity forever** (`tests/fake_fc_stream.py`) | Tests are more forgiving than a real FC, which stops by itself after its guided timeout (about 3 s) | Found in D4. Add the FC-side timeout to the fake if a test ever depends on it |
| **`bus_cmd.py` is one command per process**, while a lease lives 0.2–2 s | Manual lease checks on the Pi (Python starts in about 1 s) can see `lease_required` between two calls | Found in D4. Use `drone.fc.control()` (auto-renew) or one script for multi-step checks |
| **Track E's `FakeFc` lets the same client re-acquire the lease**; the real `swarm-fc` answers `lease_held` (the token is the identity) | None today: no Track E test depends on it. A program written against the fake could expect it | Found in D4. Align `tests/fake_services.py` in a Track E task |
| **`swarm-fc` knob ranges are written twice** (`roles/fc_control/tasks/main.yml` asserts and `app/swarm/fc/settings.py`) | Only the defaults have an equality test; the ranges could drift apart | Found in D4. Add a range equality test when the role is touched next |
| **`make test` takes about 6 minutes** | Slower feedback; most of it is the `ansible-playbook` subprocess tests of the role tests | Noted in D4. Could get a fast target without the role playbook tests |
| **A first `make setup` with a silent ESP32 fails at the flash task** (`esp32` role, `bootloader` method, E3) | The play stops at the flash step (no ROM response). Roles after `esp32` don't run on that pass; nothing is broken on the drone | Seen in E3 phase 2 (2026-12-08) with a wiring fault. Fix the wiring, then rerun `make setup` |
| **An "id" NOTICE can show right after a boot** (`esp32` role, `set_id.yml`) | A NOTICE that `esp32.link` isn't connected yet, if setup runs within seconds of a Pi or ESP32 reset. The id step waits 5 × 2 s, then skips; nothing changes | Seen in E3 (2026-12-08). Rerun `make setup` if the id really needs setting |
| **The id check runs only when the flash artifact exists** (`esp32` role) | Without a firmware image on the laptop, a wrong NVS id isn't corrected by `make setup`. `esp32ctl set-id DRONE_N --stop-services` works by hand | Found in the E3 review (2026-12-08) |
| **A spurious "bootloader" NOTICE when `info` answers with the services stopped** (`esp32ctl`, E3) | Log noise only; the flash result is right | Found in the E3 review (2026-12-08) |
| **The role doesn't print the `esp32ctl flash --json` result** (`esp32` role) | You see `changed` but not the fw/id/method; run `esp32ctl flash … --json` by hand to see them | Found in the E3 review (2026-12-08) |
| **`make setup` and `make verify` take 10–12 minutes each on drone1** | Slow feedback on hardware runs | Noted in E3 (2026-12-08). Use tags for focused runs: `EXTRA='--tags fc_control'` (the Makefile has no `TAGS=` option) |
| **Verify blames the bind address when the FC is unplugged** (`verify`, `mavlink_router` rows) | With `/dev/fc` missing, `mavlink-router` can't start and the 4 UDP rows FAIL with "listens on 127.0.0.1 only", which hides the real cause | Seen in D5 (2026-12-09). Check `/dev/fc` and `journalctl -u mavlink-router` first; the row could say "mavlink-router not running" |
| **A worktree with another firmware image reflashes drone1's ESP32** (`make setup`/`make flash` flashes whatever `firmware/esp32/` of that tree holds when its hash differs from the one recorded on the drone) | An unwanted flash, for example `swarm-wt-D` still holds `edad59c` | Seen in D5 (2026-12-09). **Resolved for the main tree 2026-12-09 18:03:** drone1 and the main tree both run `24abd7a` (firmware `main`), so a main-tree setup doesn't flash and needs no `--skip-tags esp32`. Before a setup from a track worktree, copy the main tree's `firmware/esp32/` into it or use `EXTRA="--skip-tags esp32"` |
| **`make lint` has no Python linter** (only `ansible-lint` and `yamllint`) | Python style and unused-code problems in `app/` aren't caught automatically | Noted in D5. Add `ruff` to `make lint` later |
| **`swarm-fc` can miss an in-place edit of the mode file** that keeps the same size and modification time | Only for hand edits that bypass `swarm-control` (it rewrites the file, so the change is seen) | Found in D5. Use `swarm-control`; or also compare the inode/content |
| **The verify row "fc.status control_mode equals the mode file" FAILs when `swarm-fc` is down** | One extra FAIL next to the service-down FAIL for the same cause | Found in D5. Could WARN/skip when the service isn't active |
| **One drone1 verify WARN is unnamed** (121 PASS / 4 WARN after D5; 3 are known: the ESP32 fw row and 2 UWB rows) | None known | Seen in D5 (2026-12-09). Run `make verify HOST=drone1 \| grep WARN` the next time to name it |
