# swarm-pi: solution architecture

Status: **2026-12-04**. This describes iteration 1, branch `automate-setup` at `9086409`.
Binding spec: [01_Ansible_automation.md](../Development_tasks/01_Ansible_automation.md). If this file and the spec
disagree, the spec wins. Progress and handover: [STATUS.md](../STATUS.md).
How to find and debug the running pieces on the Pi: [DIAGNOSTICS.md](DIAGNOSTICS.md).
Every deployment setting, its values and how to apply it: [CONFIGURATION.md](../CONFIGURATION.md).

## 1. The system at a glance

Each of the 5 drones carries a Raspberry Pi Zero 2W companion computer. The Pi connects three devices:

- the flight controller (FC);
- the ESP32 mesh gateway;
- the ToF sensor array.

A laptop provisions every Pi with Ansible over Wi-Fi/SSH.

```mermaid
flowchart LR
    subgraph Laptop["Control laptop"]
        REPO["swarm-pi repo<br/>Makefile + Ansible<br/>vault.yml (local only)"]
    end
    subgraph Drone["Drone N"]
        subgraph Pi["Raspberry Pi Zero 2W (Pi OS Lite 64-bit)"]
            SVC["swarm.target<br/>swarm-comm / swarm-tof / swarm-fc / (swarm-logic)"]
            ROUTER["mavlink-router<br/>(M5 part 2, not installed yet)"]
        end
        FC["Flight controller<br/>GEPRC Taker H743, ArduCopter"]
        ESP["ESP32 DOIT DevKit V1<br/>ESP-NOW mesh gateway"]
        MUX["TCA9548A I2C mux @0x70"]
        TOF["VL53L5CX ToF x6 (5 wired)"]
    end
    REPO -- "SSH (Ansible), drone1.local" --> Pi
    FC -- "USB CDC, /dev/fc → ttyACM0<br/>MAVLink2" --> ROUTER
    ESP -- "UART PL011 /dev/serial0 → ttyAMA0<br/>115200 8N1 JSON lines" --> SVC
    Pi -- "GPIO23 → EN (reset)" --> ESP
    MUX -- "I2C1 /dev/i2c-1, 400 kHz" --> SVC
    TOF --> MUX
    ESP <-. "ESP-NOW (other drones)" .-> ESP
```

There are two layers:

| Layer | Where it runs | What it is |
|---|---|---|
| **Provisioning** | Laptop | Ansible roles that turn a fresh Pi OS card into a working drone. They are idempotent: a second run reports `changed=0`. |
| **Runtime** | Pi | systemd services running the Python app (`/opt/swarm/app`, package `swarm`), plus helper commands for SSH debugging. |

## 2. What is done, and what isn't yet

| Piece | State | Notes |
|---|---|---|
| Base OS setup (`common`): packages, dirs, identity, journald, Wi-Fi power-save off, link heartbeat, stable mDNS | **Done** | M1, M3b-1, A4 |
| Boot-file mechanism (`boot_config`) + automatic reboot | **Done** | M1 |
| ESP32 UART (`uart_esp32`), I2C (`i2c`) | **Done** | M2 |
| Python venv (`python_env`), app + scripts (`app_deploy`), helpers | **Done** | M3 |
| ESP32 flashing through the Pi (`esp32`, `esp32ctl`) | **Done** | M4, method `uart_ota` |
| systemd services (`services`, `swarm.target`) | **Done** | M6. The service modules are **stubs**: they log, publish `<name>.service` and answer the common commands (E0) |
| Verify summary table (`verify`) | **Done** | M8 |
| FC USB: `dwc2` host driver, `/dev/fc` udev rule (`fc_usb`) | **Done** | M5 part 1 (A5) |
| **`mavlink_router`**: one owner of `/dev/fc`, UDP fan-out | **Next** | M5 part 2 (A2). **FC integration builds on it** |
| Wi-Fi flight guard (`wifi_guard`) | Deferred | M7 |
| Real logic in `swarm.comm` / `swarm.tof` / `swarm.fc` / `swarm.logic` | Not started | Iteration 1 ships stubs; the test scripts in `app/scripts/` exercise the real hardware |

## 3. Provisioning layer (laptop → Pi)

### 3.1 Entry points

All commands run on the laptop from the repo root. Add `HOST=droneN` to target one drone.

| Command | Playbook | Use |
|---|---|---|
| `make setup` | `site.yml` | Full provisioning (8–9 min, a reboot if boot files changed) |
| `make deploy` | `playbooks/deploy.yml` | Push `app/` only (fast). Restarts `swarm.target` if it was active |
| `make services` | `playbooks/services.yml` | Re-render and apply the systemd units only |
| `make flash` | `playbooks/esp32_flash.yml` | Flash the ESP32 through the Pi |
| `make verify` | `playbooks/verify.yml` | Read-only health table (PASS/WARN/FAIL) |
| `make check` | `site.yml --check --diff` | Dry run |
| `make lint` / `make test` | – | yamllint + ansible-lint / pytest of `app/swarm` on the laptop |

The sudo password comes from `inventory/group_vars/drones/vault.yml`. That file is encrypted, local only and
never committed. Its key is `~/.config/swarm-pi/vault-pass`.

### 3.2 Role order (`site.yml`, spec §6)

```mermaid
flowchart LR
    common --> boot_config --> uart_esp32 --> i2c --> fc_usb
    fc_usb --> FLUSH{{"flush handlers:<br/>reboot if a boot file changed"}}
    FLUSH --> python_env --> MR["mavlink_router<br/>(A2)"] --> app_deploy --> esp32 --> services --> WG["wifi_guard<br/>(M7)"] --> verify
```

- `common` and `boot_config` always run.
- Every other role is gated by `features.<name>` in `inventory/group_vars/drones/main.yml` and has its own tag:
  `make setup EXTRA='--tags fc_usb'`.
- A role that edits `/boot/firmware/config.txt` does it only through a managed block. The block markers are
  `# BEGIN/END ANSIBLE MANAGED: <role>`. When the role's feature flag is off, `site.yml` removes its block.

### 3.3 What each role puts on the Pi

| Role | Files / units on the Pi | Purpose |
|---|---|---|
| `common` | `/etc/swarm/drone.env`, `/etc/swarm/drone.yaml`; dirs `/opt/swarm`, `/var/lib/swarm`, `/var/log/swarm`; `/etc/systemd/journald.conf.d/50-swarm.conf` (persistent journal, 200 MB); `/etc/NetworkManager/conf.d/50-swarm-wifi-powersave.conf`; avahi `use-ipv6=no`; `swarm-linkmon.timer` + `.service` + `/usr/local/sbin/swarm-linkmon`; helpers `swarm-run/-stop/-start/-status/-logs` in `/usr/local/bin` | Identity, logs, Wi-Fi stability, debugging tools |
| `boot_config` | Backup of the pristine boot files in `/var/lib/swarm/boot-backup/`; the `reboot required` handler | Shared mechanism for all boot-file edits |
| `uart_esp32` | config.txt block `enable_uart=1`, `dtoverlay=disable-bt`; serial console removed from `cmdline.txt`; `serial-getty@ttyAMA0` masked | PL011 UART on GPIO14/15 for the ESP32 |
| `i2c` | config.txt block `dtparam=i2c_arm=on`, `i2c_arm_baudrate=400000`; `/etc/modules-load.d/i2c.conf` | `/dev/i2c-1` for the ToF mux |
| `fc_usb` | config.txt block `dtoverlay=dwc2,dr_mode=host`; `/etc/udev/rules.d/90-swarm-fc.rules` (`1209:5741`, interface 00 → `/dev/fc`, group `dialout`); ModemManager masked if present | Stable FC device name; USB driver that doesn't freeze the Pi |
| `python_env` | `/opt/swarm/venv` (`--system-site-packages`), pinned `app/requirements.txt` | pyserial, pymavlink, smbus2, gpiod, esptool, vl53l5cx-ctypes |
| `mavlink_router` (A2) | `mavlink-routerd` binary (source build, pinned tag), `/etc/mavlink-router/main.conf`, `mavlink-router.service` | Single owner of `/dev/fc`; UDP endpoints for all clients |
| `app_deploy` | `/opt/swarm/app/` (rsync of `app/`) | Python package `swarm` + `scripts/` |
| `esp32` | `/usr/local/bin/esp32ctl`, `/etc/swarm/esp32.env`, `/var/lib/swarm/esp32/flashed.sha256` | Flash/reset/query the ESP32 through the Pi |
| `services` | `/etc/systemd/system/swarm-*.service`, `swarm.target`, `/etc/swarm/services.yaml` | Start at boot, restart on failure |
| `verify` | Nothing (read-only) | Summary table of every role's `verify.yml` |

### 3.4 Where configuration lives

| What | File (laptop) |
|---|---|
| Shared values: paths, feature flags, hardware ids, UDP ports, service list | `inventory/group_vars/drones/main.yml` |
| Per-drone values (`drone_id`, overrides) | `inventory/host_vars/droneN.yml` |
| Secrets (sudo password) | `inventory/group_vars/drones/vault.yml` (local only) |
| A role's own knobs (`<role>_<knob>`) | `roles/<role>/defaults/main.yml` |
| ESP32 firmware artifacts (local only) | `firmware/esp32/` |

Change the inventory, never the files on the Pi. The next `make setup` overwrites manual edits.

## 4. Runtime layer (on the Pi)

### 4.1 Processes and units

```mermaid
flowchart TB
    MU["multi-user.target"] --> ST["swarm.target"]
    ST --> COMM["swarm-comm.service<br/>python -m swarm.comm<br/>owns /dev/serial0"]
    ST --> TOFS["swarm-tof.service<br/>python -m swarm.tof<br/>owns /dev/i2c-1"]
    ST --> FCS["swarm-fc.service<br/>python -m swarm.fc<br/>After=mavlink-router"]
    ST -.-> LOGIC["swarm-logic.service<br/>disabled (enabled: false)"]
    MU --> MR["mavlink-router.service (A2)<br/>owns /dev/fc"]
    TT["timers.target"] --> LM["swarm-linkmon.timer → .service<br/>oneshot every 60 s, root"]
    MU -.-> WG["swarm-wifi-guard.service (M7)<br/>not in swarm.target"]
```

| Unit | Process (as seen in `ps`) | User | Owns (by design; the stubs don't open devices yet) | Lifetime |
|---|---|---|---|---|
| `swarm-comm.service` | `/opt/swarm/venv/bin/python -m swarm.comm` | `akalexsey` | `/dev/serial0` (ESP32) | Always running, `Restart=always`, 2 s delay, never gives up |
| `swarm-tof.service` | `/opt/swarm/venv/bin/python -m swarm.tof` | `akalexsey` | `/dev/i2c-1` (ToF) | Same |
| `swarm-fc.service` | `/opt/swarm/venv/bin/python -m swarm.fc` | `akalexsey` | nothing; it reaches the FC over UDP 14551 | Same |
| `swarm-logic.service` | none (disabled until logic exists) | `akalexsey` | – | – |
| `swarm.target` | none (a target is only a group) | – | – | `systemctl restart swarm.target` restarts the stack |
| `swarm-linkmon.service` | none most of the time; runs for about 1 s every 60 s | `root` | – | Timer-driven oneshot |
| `mavlink-router.service` (A2) | `mavlink-routerd` | per A2 | `/dev/fc` | `Restart=always`, survives an FC replug |

Today the three modules are stubs. They log `heartbeat #N` every 10 s, publish `<name>.service` (health, 1 Hz) and
answer `ping`/`version`/`snapshot` on the command channel (E0), but they **don't
open any device**, so `/dev/serial0` and `/dev/i2c-1` show as free. Ownership becomes real when a module gets its
hardware code.

All swarm units:

- run with `EnvironmentFile=/etc/swarm/drone.env`, `WorkingDirectory=/opt/swarm/app` and `PYTHONUNBUFFERED=1`;
- log to journald;
- are generated from the `swarm_services` list. To add a service, add a list item and run `make services`.

### 4.2 Data paths

```mermaid
flowchart LR
    FC["FC (ArduPilot)"] -- USB --> DEV["/dev/fc"]
    DEV --> MR["mavlink-router"]
    MR -- "UDP 127.0.0.1:14551 'swarm'" --> FCS["swarm-fc"]
    MR -- "UDP 127.0.0.1:14552 'guard'" --> WG["wifi-guard (M7)"]
    MR -- "UDP 127.0.0.1:14553 'tools'" --> TOOLS["swarm-run fc_heartbeat.py<br/>mavproxy, ad-hoc scripts"]
    ESP["ESP32"] -- "/dev/serial0" --> COMM["swarm-comm"]
    TOF["ToF via mux"] -- "/dev/i2c-1" --> TOFS["swarm-tof"]
    COMM -- "ipc:///run/swarm/comm.sock" --> BUS(("ZeroMQ<br/>PUB/SUB"))
    TOFS -- "ipc:///run/swarm/tof.sock" --> BUS
    FCS -- "ipc:///run/swarm/fc.sock" --> BUS
    BUS --> LOGIC["swarm-logic"]
```

Rules (spec §1.3.4, §1.3.7):

1. **Every serial device has exactly one owner process.**
   - `/dev/serial0` belongs to `swarm-comm`.
   - `/dev/fc` belongs to `mavlink-router`.
   - `/dev/i2c-1` belongs to `swarm-tof`.

   Everyone else uses the owner: the FC through a UDP endpoint, the ESP32 through `swarm-comm`. The test scripts
   refuse to start while a service owns their device (`swarm.devices.require_free`). Stop the stack first with
   `swarm-stop`.
2. **Modules talk only over the bus** (`swarm.bus`, ZeroMQ PUB/SUB), never through shared state.
   - Each module binds one publisher socket, `ipc:///run/swarm/<name>.sock`.
   - Topics are `<name>.<event>`. Example: `fc.service`.
   - Each module also binds a command socket, `ipc:///run/swarm/<name>.cmd.sock` (ROUTER; clients use
     `swarm.bus.CommandClient`). See [the bus contract](../contracts/swarm_bus.md) §6.
   - Messages have 2 frames: the topic and a JSON payload.
   - `/run/swarm` is a shared `RuntimeDirectory` that is kept until reboot.
3. **mavlink-router UDP endpoints are servers.** A client must send first (pymavlink `udpout:` plus a GCS heartbeat,
   see `swarm.mavlink_link.wait_heartbeat`). Otherwise the router doesn't know where to send.

### 4.3 Files on the Pi

| Path | Content | Written by |
|---|---|---|
| `/etc/swarm/drone.env` | `DRONE_ID`, `SWARM_ROOT`, `FC_UDP_PORT=14551`, `ESP32_PORT=/dev/serial0` | `common` |
| `/etc/swarm/drone.yaml` | Same plus `esp32_mac`, `esp32_fw` | `common` |
| `/etc/swarm/esp32.env` | `esp32ctl` settings (baud, GPIO lines, method) | `esp32` |
| `/etc/swarm/services.yaml` | Which service uses which device; `esp32ctl flash` reads it to stop `swarm-comm` | `services` |
| `/opt/swarm/app/` | Deployed `app/`: `swarm/` package, `scripts/`, `requirements.txt` | `app_deploy` |
| `/opt/swarm/venv/` | Python venv | `python_env` |
| `/var/lib/swarm/` | State: boot backups, requirements hash, ESP32 flashed hash, (A2) router build cache | several |
| `/run/swarm/*.sock` | Bus sockets (gone at reboot) | services at runtime |
| `/etc/mavlink-router/main.conf` | Router endpoints (A2) | `mavlink_router` |
| `/etc/udev/rules.d/90-swarm-fc.rules` | `/dev/fc` symlink rule | `fc_usb` |
| `/boot/firmware/config.txt` | Managed blocks `uart_esp32`, `i2c`, `fc_usb` | `boot_config` via roles |
| `/var/log/journal/` | Persistent journal (survives reboots, 200 MB cap) | `common` |

### 4.4 Network ports and device names

The complete registry (ports, sockets, MAVLink ids, pins, radio channels; how to allocate new ones):
[PORTS_AND_IDS.md](PORTS_AND_IDS.md).

| Name | Value |
|---|---|
| UDP 14551 | `swarm` endpoint → `swarm-fc` (`FC_UDP_PORT`) |
| UDP 14552 | `guard` endpoint → wifi-guard (M7) |
| UDP 14553 | `tools` endpoint → ad-hoc scripts (`fc_heartbeat.py` default) |
| TCP 8080 | `tof_web.py` bench viewer, only while you run it |
| `/dev/fc` → `ttyACM0` | FC, USB `1209:5741` (ArduPilot application; the bootloader uses another id) |
| `/dev/serial0` → `ttyAMA0` | ESP32 UART |
| `/dev/i2c-1` | ToF mux `0x70`, sensors `0x29` behind channels 0–4 |
| GPIO23 | ESP32 EN (reset), driven only while `esp32ctl` runs |
| GPIO26 | Ground-mode jumper (M7) |

The full GPIO map is in spec §1.2. The ESP32 wire protocol is in [esp32_uart_protocol.md](../contracts/esp32_uart_protocol.md).

## 5. FC integration: where your code goes

The pieces already in place:

| Piece | File | State |
|---|---|---|
| Long-running FC client (service `swarm-fc`) | `app/swarm/fc.py` | Stub: logs every 10 s, publishes `fc.service`, answers `ping`; doesn't talk to the FC (Track D, N3) |
| MAVLink helpers (`connect`, `wait_heartbeat`, `describe_heartbeat`) | `app/swarm/mavlink_link.py` | Ready, unit-tested |
| Ad-hoc FC check | `app/scripts/fc_heartbeat.py` | Ready. Needs mavlink-router (A2) |
| Gripper test (commands the FC; propellers off) | `app/scripts/gripper_test.py` | Ready. Needs the FC gripper parameters |
| Service skeleton (signals, logging, bus publisher) | `app/swarm/runtime.py` | Ready |

The intended design:

```mermaid
sequenceDiagram
    participant FC as FC (ArduPilot)
    participant R as mavlink-router
    participant F as swarm-fc
    participant B as bus fc.sock
    participant L as swarm-logic
    F->>R: udpout:127.0.0.1:14551, GCS heartbeat (registers client)
    FC->>R: HEARTBEAT, ATTITUDE, GPS, SYS_STATUS ... (/dev/fc)
    R->>F: same stream (UDP)
    F->>B: publish fc.state {armed, mode, battery, position}
    B->>L: subscribers (logic, wifi-guard reads the router directly)
    L->>B: (later) commands
    F->>R: (later) MAV_CMD_*, OBSTACLE_DISTANCE
    R->>FC: forwarded
```

Rules for FC work:

- **Prerequisite: A2 (`mavlink_router`).** Before it, the only way to reach the FC is opening `/dev/fc` directly, as
  the 2026-12-03 probe did. After A2, never open `/dev/fc` from app code: the router owns it.
- `swarm-fc` reads its port from `FC_UDP_PORT` (`drone.env`). Hand-run scripts use 14553, so they never steal the
  service's endpoint.
- Read-only telemetry is safe on the bench. Anything that **commands** the FC (arm, mode change, `MAV_CMD_*`, servo,
  motor test) requires the **propellers removed**, confirmed by the user before each test.
- FC parameters are **not** managed by this project in iteration 1. Set them in Mission Planner.
- The development loop:
  1. Edit `app/` on the laptop and run `make test`.
  2. Run `make deploy HOST=drone1`. It syncs the app and restarts `swarm.target` if it is active.
  3. On the Pi, follow `swarm-logs fc`, or run `swarm-run <script>.py` for one-off scripts.
- Laptop-side alternative while the drone is off: run pymavlink code against ArduPilot SITL on UDP. It's the same
  interface the router gives on the Pi.

Known FC facts:

- ArduPilot quad (`FRAME_CLASS=1`), `SERIAL0_PROTOCOL=2` (MAVLink2 on USB).
- The probe saw only 72 messages in 60 s because it requested no streams.
- Raise the rates with `SET_MESSAGE_INTERVAL` / `REQUEST_DATA_STREAM` from `swarm-fc`, or with the `SR0_*` parameters.
- The Pi must use the `dwc2` USB driver: with `dwc_otg` it froze when the FC port was opened (spec §4.5).

## 6. Safety and recovery design

| Risk | Protection |
|---|---|
| Losing SSH | The Wi-Fi guard defaults to `off`. Wi-Fi power-save is off. avahi IPv6 is off, so the name stays `droneN.local`. linkmon restarts avahi if the name drifts. Ansible never restarts NetworkManager |
| Bad boot-file edit | Only managed blocks change. The pristine copies are in `/var/lib/swarm/boot-backup/`. The SD card's `config.txt` can be fixed on the laptop |
| Hung Pi | The hardware watchdog (Pi OS default, 60 s) reboots it. The persistent journal keeps the logs of the previous boot |
| Crash-looping service | `Restart=always` with no start limit; the journal shows the cause. `NRestarts` counts the restarts |
| Two processes on one serial port | The one-owner rule plus `swarm.devices` checks in the scripts; `esp32ctl flash` stops `swarm-comm` and restarts it in `finally` |
| Unexpected arming | Nothing in iteration 1 arms the FC. `gripper_test.py` requires `--yes-props-removed` |

## 7. Extending

- **New hardware role:** follow [ADDING_A_ROLE.md](../ADDING_A_ROLE.md). It needs:
  - defaults;
  - a feature flag and a tag;
  - `verify.yml`, registered in `verify_roles`;
  - boot edits only through `boot_config`.
- **New service:** add an item to `swarm_services` in group_vars (`name`, `exec`, `devices`, `after`, `enabled`).
  No new role is needed.
- **New FC client:** add an entry to `mavlink_router_endpoints` (a new UDP port). Don't share an endpoint between
  long-running clients.
