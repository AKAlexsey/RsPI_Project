# Swarm Drone — Raspberry Pi Provisioning Spec (Ansible)

> **Purpose:** implementation brief for an agent (Claude Code) to build an Ansible project that provisions
> the Raspberry Pi Zero 2W companion computer on each swarm drone, updates its ESP32 firmware through the Pi,
> deploys test scripts, and runs the swarm software as supervised services.
>
> **Scope:** iteration 1. UWB ranging is explicitly out of scope; only leave room for it (see §10).
>
> **Working mode:** the developer runs the agent locally in the IDE with SSH access to a real drone Pi.
> Every milestone (§12) must be verified against real hardware before moving on.

---

## 1. System context (what the agent must know)

### 1.1 Per-drone hardware relevant to the Pi

| Device | Connected to | Pi-side interface |
|---|---|---|
| Flight controller GEPRC Taker H743 (ArduCopter) | Pi micro-USB **data** port (OTG cable, Pi is USB host) | `/dev/ttyACM0` → stable symlink `/dev/fc`, MAVLink2 |
| ESP32 (ESP-NOW mesh gateway). Now: DOIT DevKit V1 30-pin (no IO0 on header). Later: ESP32-DevKitC V4 with WROOM-32U (IO0 on header, u.FL antenna) | Pi hardware UART (PL011) on GPIO14/15 | `/dev/serial0` (→ `ttyAMA0`), 115200 8N1, JSON lines |
| ESP32 EN (reset) | Pi GPIO23 via 1 kΩ | GPIO line, used by reset helper and by both flash methods |
| ESP32 GPIO0 (boot strap) | Pi GPIO24 via 1 kΩ — **only with the DevKitC V4 board** (`esp32_flash_method: bootloader`) | GPIO line, used by bootloader flasher |
| TCA9548A I2C multiplexer @ 0x70 | Pi I2C1 (GPIO2 SDA / GPIO3 SCL) | `/dev/i2c-1` |
| 6× VL53L5CX ToF | TCA9548A channels 0–5 | via mux |
| Ground-mode jumper | Pi GPIO26 (pin 37) ↔ GND, internal pull-up | GPIO input |
| MG92B gripper servo | **Flight controller** (SERVO5) — not the Pi | Pi commands it via MAVLink (`MAV_CMD_DO_GRIPPER`) |
| GPS, ELRS receiver, VTX | Flight controller only | Pi reads GPS/RC data via MAVLink telemetry |

### 1.2 Pi GPIO allocation (authoritative)

```
Pin 1/17  3V3        (not used for power)
Pin 2/4   5V         ← BEC #1
Pin 3     GPIO2      I2C1 SDA  → TCA9548A
Pin 5     GPIO3      I2C1 SCL  → TCA9548A
Pin 6/9/14/20/25/30/34/39  GND  (common ground)
Pin 8     GPIO14     UART TXD  → ESP32 GPIO3 (RX0)
Pin 10    GPIO15     UART RXD  ← ESP32 GPIO1 (TX0)
Pin 12    GPIO18     OPTIONAL bench-only servo PWM (feature flag, default off)
Pin 16    GPIO23     → ESP32 EN   (1 kΩ series)
Pin 18    GPIO24     → ESP32 GPIO0 (1 kΩ series) — only wired with DevKitC V4 (bootloader method); reserved otherwise
Pin 37    GPIO26     ← ground-mode jumper to GND (pull-up)

RESERVED for a future SPI device (do not allocate): GPIO7, 8, 9, 10, 11 (SPI0), GPIO22, GPIO25
```

### 1.3 Decisions already made (do not re-litigate)

1. **Only one hardware UART is usable on the Zero 2W header** (both PL011 and mini-UART can only be on GPIO14/15).
   → The ESP32 gets the PL011 on GPIO14/15. The FC moves to **USB** (ArduPilot serves MAVLink on USB/SERIAL0 by default).
   GPIO17/27 are **not** a UART — older notes mentioning them are obsolete.
2. **The ESP32 uses its UART0 (GPIO1/3)** for the application link and for firmware updates.
   Firmware is built with `CORE_DEBUG_LEVEL=0`; the Pi-side parser must ignore any non-JSON line (ROM boot banner).
   ESP32 USB must not be plugged in while wired to the Pi (the board's USB-serial chip shares GPIO1/3).
   **Firmware update method is switchable** (`esp32_flash_method`, §4.8):
   - `uart_ota` (**current**, DOIT DevKit V1 has no IO0 on the header): the running firmware receives the new
     app image over the normal UART link and writes it to its second OTA partition, with rollback. No GPIO0 wire.
     The very first flash (OTA-capable firmware) is done once over USB from the laptop.
   - `bootloader` (when the DevKitC V4 / WROOM-32U boards arrive): ROM bootloader via EN + GPIO0 lines and `esptool`.
     Works even with broken firmware.
   GPIO0 is the **only** strapping pin that selects flash mode; GPIO2/5/12/15 are not alternatives
   (GPIO12 high at boot even breaks booting by selecting 1.8 V flash).
3. **Bluetooth disabled** (`dtoverlay=disable-bt`) so the PL011 is on GPIO14/15; serial console removed.
4. **Python for iteration 1**, in a venv. Hot paths may be ported to Rust later (PyO3/maturin or a separate binary) after profiling — keep module boundaries clean.
5. **Firmware: ArduPilot.** Obstacle avoidance later via `OBSTACLE_DISTANCE` (body frame) from the Pi, `PRX1_TYPE=2`. FC parameters are *not* managed by this project in iteration 1 (see §10).
6. **Pi Wi-Fi can be switched OFF while armed** (2.4 GHz coexistence with ELRS/ESP-NOW) by the Wi-Fi guard. It is configurable (`off` / `monitor` / `enforce`, default `off` for development) and always leaves Wi-Fi ON when disarmed, so SSH/Ansible work on the ground (§8).
7. **Serial devices have exactly one owner process each.** Other processes access the FC through `mavlink-router` UDP endpoints, and the ESP32 through the service that owns `/dev/serial0`.
8. **Drone identity** comes from the inventory (`drone_id: DRONE_1` …) and is written to `/etc/swarm/drone.env` + `/etc/swarm/drone.yaml`. ESP32 MAC is read automatically and recorded; nothing depends on hard-coded MACs (ESP-NOW auto-discovery).
9. **Pi MAVLink clients identify as an onboard computer, never as a ground station** (user decision 2026-12-04).
   - Why: a `MAV_TYPE_GCS` heartbeat from sysid 255 can satisfy ArduPilot's GCS failsafe (`SYSID_MYGCS` = 255) and
     hide a real GCS loss.
   - Heartbeats from Pi programs use `MAV_TYPE_ONBOARD_CONTROLLER` and `MAV_AUTOPILOT_INVALID`, and the vehicle's own
     sysid (the FC's `MAV_SYSID`, called `SYSID_THISMAV` before ArduCopter 4.7; inventory value `fc_sysid`, default 1).
   - Each client gets its own component id from 191–194, so mavlink-router can tell them apart:
     - 191: `swarm-fc`;
     - 192: wifi-guard;
     - 193: ad-hoc tools (`fc_heartbeat.py`, `gripper_test.py`);
     - 194: reserved for parameter management.
   - Implemented after M5 part 2 (A2) is merged, in `app/swarm/mavlink_link.py` and its users.

### 1.4 Target OS

- Raspberry Pi OS Lite 64-bit, Debian 12 (Bookworm) **or** 13 (Trixie). Detect via facts; boot files live in `/boot/firmware/`.
- Base image flashed with Raspberry Pi Imager customisation: hostname `droneN`, user (variable `swarm_user`, no default `pi` user assumed), SSH public key, Wi-Fi. That is the only manual step.
- The Imager-created user gets **sudo with a password** (no `NOPASSWD` entry). Ansible becomes root with the
  password stored in Ansible Vault (§3.4), so no manual sudoers edit is needed. A hand-made
  `/etc/sudoers.d/010_<user>-nopasswd` (as on `drone1`) also works; the vaulted password is then simply unused.

---

## 2. Repository layout

```
swarm-pi/
├── ansible.cfg
├── Makefile                      # developer entry points (§11)
├── requirements.yml              # Ansible collections (ansible.posix, community.general)
├── inventory/
│   ├── hosts.yml                 # group "drones": drone1..drone5 (ansible_host: droneN.local)
│   ├── group_vars/
│   │   └── drones/
│   │       ├── main.yml          # shared config + feature flags + service list
│   │       ├── vault.yml         # ansible-vault encrypted secrets (§3.4) — gitignored, stays on the control laptop
│   │       └── vault.yml.example # plaintext template with dummy values
│   ├── host_vars/
│   │   └── drone1.yml            # drone_id, per-drone overrides (use host_vars/droneN/{main,vault}.yml for a per-drone secret)
│   └── collected/                # written BY Ansible: per-host facts (ESP32 MAC etc.) — committed (§4.8.4)
├── site.yml                      # full provisioning
├── playbooks/
│   ├── deploy.yml                # app + scripts only (fast path)
│   ├── esp32_flash.yml           # flash ESP32 firmware
│   ├── services.yml              # (re)render + restart services
│   └── verify.yml                # health checks only
├── roles/
│   ├── common/
│   ├── boot_config/              # shared mechanism for config.txt / cmdline.txt fragments + reboot handler
│   ├── uart_esp32/
│   ├── i2c/
│   ├── fc_usb/
│   ├── mavlink_router/
│   ├── python_env/
│   ├── esp32/
│   ├── app_deploy/
│   ├── services/
│   ├── wifi_guard/
│   ├── servo_bench_pwm/          # optional, default off
│   └── verify/
├── firmware/
│   └── esp32/                    # merged firmware .bin dropped here from PlatformIO (gitignored)
├── app/                          # Python code deployed to the Pi
│   ├── requirements.txt
│   ├── swarm/                    # package: comm, tof, fc, logic, ...
│   └── scripts/                  # standalone device test scripts run over SSH
└── docs/
    └── ADDING_A_ROLE.md          # extension checklist (§10)
```

---

## 3. Inventory & variables

### 3.1 `inventory/hosts.yml`
```yaml
all:
  children:
    drones:
      hosts:
        drone1: { ansible_host: drone1.local }
        # drone2: { ansible_host: drone2.local }   # enable when drone2's Pi is set up
        # drone3..5 added later
```
Only drones whose Pi is set up are listed: an unreachable host makes every run without `HOST` exit non-zero.
`host_vars/drone2.yml` may exist ahead of time.

### 3.2 `inventory/host_vars/drone1.yml`
```yaml
drone_id: DRONE_1
```

### 3.3 `inventory/group_vars/drones/main.yml` (shape — names are binding, values are defaults)
```yaml
swarm_user: alexsey                 # user created by Pi Imager
ansible_user: "{{ swarm_user }}"
ansible_become_password: "{{ vault_swarm_become_password | default(omit) }}"   # §3.4; unset → passwordless sudo assumed
swarm_root: /opt/swarm
swarm_venv: /opt/swarm/venv
swarm_app_dir: /opt/swarm/app
swarm_etc: /etc/swarm
swarm_state: /var/lib/swarm

# ---- Feature flags: every role after `common` is gated by one of these ----
features:
  uart_esp32: true
  i2c: true
  fc_usb: true
  mavlink_router: true
  python_env: true
  esp32: true
  app_deploy: true
  services: true
  wifi_guard: true                  # installs the guard; behaviour is set by wifi_guard_mode (§8)
  servo_bench_pwm: false

# ---- Hardware ----
esp32_uart_device: /dev/serial0
esp32_uart_baud: 115200
esp32_flash_method: uart_ota       # uart_ota (current DOIT V1 boards) | bootloader (DevKitC V4 / WROOM-32U)
esp32_gpio_chip: gpiochip0          # verify on target (Zero 2W: gpiochip0)
esp32_en_gpio: 23
esp32_boot_gpio: 24                 # used only by the bootloader method
esp32_force_flash: false
# uart_ota
esp32_ota_firmware_local: "{{ inventory_dir }}/../firmware/esp32/firmware.bin"         # app image only (inventory_dir: playbook_dir differs between site.yml and playbooks/)
esp32_ota_baud: 460800              # temporary baud for the transfer; falls back to esp32_uart_baud
esp32_ota_chunk_size: 1024
# bootloader
esp32_flash_baud: 460800
esp32_merged_firmware_local: "{{ inventory_dir }}/../firmware/esp32/firmware-merged.bin" # bootloader+partitions+app @0x0

i2c_baudrate: 400000                # may try 1000000 for faster VL53L5CX firmware upload
i2c_expected_addresses: ["0x70"]

fc_device_symlink: /dev/fc
fc_usb_vendor_id: "1209"            # ArduPilot
fc_usb_product_id: "5741"           # ArduPilot application on the GEPRC Taker H743 (lsusb, 2026-12-03); the bootloader (-BL) differs
fc_baud: 115200                     # nominal for USB CDC

ground_mode_gpio: 26

# ---- Wi-Fi flight guard (§8) ----
wifi_guard_mode: off                # off | monitor | enforce — default off for local development
wifi_guard_disarm_delay_s: 10       # disarmed this long → Wi-Fi back on (enforce mode)

# ---- MAVLink router endpoints (local UDP) ----
mavlink_router_endpoints:
  - { name: swarm,  port: 14551 }
  - { name: guard,  port: 14552 }
  - { name: tools,  port: 14553 }   # for ad-hoc SSH test scripts / mavproxy

# ---- Services (data-driven; see §7) ----
swarm_target: swarm.target          # the one name of the stack's target; services, app_deploy and the helpers use it
services_autostart: true            # set false on a bench drone to keep services stopped for manual testing
swarm_services: [...]               # see §7.2
```

Rule: **no hard-coded values inside roles**. Each role has `defaults/main.yml`; shared values live in `group_vars`.

### 3.4 Secrets (Ansible Vault)
- Secrets live in `inventory/group_vars/drones/vault.yml`, encrypted with `ansible-vault`. Every secret variable
  is prefixed `vault_` and referenced from `main.yml` (indirection, so `grep` shows where a secret is used).
  Iteration 1 has one secret: `vault_swarm_become_password` (sudo password of `swarm_user`, same on all drones).
- Per-drone value: `inventory/host_vars/droneN/vault.yml` (host vars win over group vars).
- `vault.yml.example` (plaintext, dummy values, committed) documents the keys. **`vault.yml` itself is never committed,
  not even encrypted** (user decision 2026-12-03; `.gitignore`). Each control laptop creates it with `make vault-init`;
  git worktrees get a copy by hand. `make lint` still fails if a local `vault.yml` doesn't start with `$ANSIBLE_VAULT;`.
- Vault password: a file on the laptop **outside the repo**, default `~/.config/swarm-pi/vault-pass` (mode 0600),
  overridable with `VAULT_PASS_FILE=...`. The Makefile passes `--vault-password-file` if the file exists,
  otherwise `--ask-vault-pass` if `vault.yml` exists, otherwise nothing.
- Missing vault (fresh clone, or drones with passwordless sudo): playbooks still run; become then relies on
  passwordless sudo. The password must never appear in logs (`no_log` on any task that handles it; never `debug` it).

---

## 4. Roles — requirements

Every role:
- is **idempotent** (second run reports `changed=0`),
- is gated in `site.yml` by `when: features.<flag>` and tagged with its own name,
- provides `tasks/verify.yml` (read-only checks) that the `verify` role includes,
- contributes boot-file changes **only** through the `boot_config` mechanism (§4.2).

### 4.1 `common`
- Assert target: aarch64, Debian 12/13, `/boot/firmware/config.txt` exists, `swarm_user` exists.
- `apt update` (cache_valid_time), base packages:
  `git rsync python3-venv python3-dev build-essential i2c-tools gpiod libgpiod-dev python3-numpy python3-zmq jq curl`
  (package names to be verified per release; keep the list in `defaults` so roles can append).
- Create `{{ swarm_root }}`, `{{ swarm_etc }}`, `{{ swarm_state }}`, `/var/log/swarm` owned by `swarm_user`.
- Render `/etc/swarm/drone.env` (`DRONE_ID=...`, `SWARM_ROOT=...`, `FC_UDP_PORT=...`, `ESP32_PORT=...`) and `/etc/swarm/drone.yaml` (same data plus collected facts such as `esp32_mac`).
- journald: persistent storage, `SystemMaxUse=200M`, `SyncIntervalSec=10s` (knob `common_journald_sync_interval`)
  for post-flight debugging: at most ~10 s of non-critical logs are lost on a power cut or hang
  (default 5 min lost too much context on `drone1`). CRIT and above are synced immediately by journald anyway.
- Wi-Fi power-save **off** (BCM43430 power-save causes SSH stalls): NetworkManager drop-in
  `/etc/NetworkManager/conf.d/50-swarm-wifi-powersave.conf` with `[connection]` `wifi.powersave = 2`, knob
  `common_wifi_powersave_disable: true`. Apply without bouncing the link (`nmcli general reload conf`); it takes
  full effect on the next connection/boot. Never restart NetworkManager or the Wi-Fi connection from Ansible.
- Wi-Fi link heartbeat (diagnostic, tells a Wi-Fi stall from a system freeze): `swarm-linkmon.timer` (not part of
  `swarm.target`) runs a oneshot every `common_linkmon_interval` (default `60s`) that logs **one** journald line
  (identifier `swarm-linkmon`): uptime, wlan0 signal/bitrate (`iw dev wlan0 link`), default-gateway ping
  (`ping -c1 -W2`, ok/fail + rtt), throttled flags. Read-only: never touches the link. Knob `common_linkmon_enable: true`.
  After an outage: lines continue with ping failing → Wi-Fi stall; lines stop → system freeze.
  Details: script `/usr/local/sbin/swarm-linkmon` (knob `common_linkmon_script`; `--gateway <ip>` overrides the
  default route for testing). Runs as root because `vcgencmd` needs `/dev/vcio` (root-only) and `iw` lives in `/sbin`,
  hardened with `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `NoNewPrivileges=yes`. Priority `info` when
  the ping succeeds, `warning` when it fails or there is no default route; the script always exits 0 (a failed check
  is data, not a unit failure). Knob false → timer stopped/disabled, units and script removed.
  The line also ends with `mdns=<name>`, the name avahi publishes (`busctl call org.freedesktop.Avahi /
  org.freedesktop.Avahi.Server GetHostNameFqdn`, `n/a` if unreadable). **Self-heal** (knob
  `common_linkmon_avahi_selfheal: true`): if that name isn't `<hostname>.local`, log
  `avahi name X != Y, restarting avahi-daemon` (warning) and restart avahi-daemon, at most once per
  `common_linkmon_avahi_restart_gap_s` (300). State file in `RuntimeDirectory=swarm-linkmon` (the one exception to
  `ProtectSystem=strict`).
- Stable mDNS name (avahi, tag `avahi`, knob `common_avahi_manage: true`): `/etc/avahi/avahi-daemon.conf`
  `[server] use-ipv6=no`, `[publish] publish-aaaa-on-ipv4=no` (`community.general.ini_file`), restart avahi-daemon
  only when changed. Reason (2026-12-03, re-imaged drone1): the global IPv6 address arriving after boot made avahi see
  its own AAAA record as a conflict and rename the host `drone1-2.local`, so Ansible's reboot handler never reconnected.
  Verify: both options (PASS/FAIL), published name = `<hostname>.local` (PASS, else WARN).
- Hardware watchdog (BCM2835, `/dev/watchdog0`, petted by systemd PID 1): a full kernel/PID 1 freeze reboots the Pi.
  Raspberry Pi OS already enables it (`/usr/lib/systemd/system.conf.d/40-rpi-enable-watchdog.conf`,
  `RuntimeWatchdogSec=1m`); this role makes it explicit and switchable. Knobs: `common_watchdog_enable: true`,
  `common_watchdog_timeout: 1min` (`RuntimeWatchdogSec`), `common_watchdog_reboot_timeout: 2min` (`RebootWatchdogSec`).
  Drop-in `/etc/systemd/system.conf.d/50-swarm-watchdog.conf` (sorts after the OS file, so it wins). Knob false →
  the drop-in sets `RuntimeWatchdogSec=off` (deleting it would fall back to the OS default, which is on). Apply with
  `systemctl daemon-reexec` from a handler; no reboot. Verify: `systemctl show -p RuntimeWatchdogUSec` matches the
  knob, and PID 1 holds `/dev/watchdog0` when enabled.
- Add `swarm_user` to groups: `dialout`, `i2c`, `gpio`.
- Install helper commands into `/usr/local/bin` (§9).

### 4.2 `boot_config` (shared mechanism — key to extensibility)
- Exposes a handler `reboot required` (uses `ansible.builtin.reboot`, timeout ≥ 300 s) and sets a fact `swarm_reboot_required`.
- Other roles add config.txt lines with `blockinfile`, **one block per role**, marker
  `# {mark} ANSIBLE MANAGED: <role_name>`, path `/boot/firmware/config.txt`, notifying `reboot required`.
  Each block's first line is `[all]` (the stock file has `[cm4]`/`[cm5]`/`[pi5]` filter sections; this guarantees
  the lines apply to the Zero 2W regardless of where the block ends up).
- cmdline.txt edits use `replace`/`lineinfile` with regexes that preserve the single-line format.
- `site.yml` runs `meta: flush_handlers` before the `verify` role, so a reboot happens at most once per run.
- Removing a role/feature should remove its block (`state: absent` when the flag is false).

### 4.3 `uart_esp32`
- config.txt block: `enable_uart=1`, `dtoverlay=disable-bt`.
- Remove `console=serial0,115200` (and `console=ttyAMA0,...`) from `/boot/firmware/cmdline.txt`.
- Disable + mask `serial-getty@ttyAMA0.service`, `serial-getty@serial0.service`; disable `hciuart.service` and `bluetooth.service` if present.
- Verify: `/dev/serial0` → `ttyAMA0`; no getty on it; `swarm_user` can open it.

### 4.4 `i2c`
- config.txt block: `dtparam=i2c_arm=on`, `dtparam=i2c_arm_baudrate={{ i2c_baudrate }}`.
- `/etc/modules-load.d/i2c.conf` with `i2c-dev`.
- Verify: `/dev/i2c-1` exists; `i2cdetect -y 1` output contains every address in `i2c_expected_addresses` (warn, don't fail, if the sensor harness is unplugged — controlled by var `i2c_require_devices: false`).

### 4.5 `fc_usb`
- The USB port must stay in **host** mode: never enable `dtoverlay=dwc2` without `dr_mode=host` (gadget/OTG mode).
- USB host driver knob `fc_usb_host_driver: dwc2 | dwc_otg` (default `dwc2`). `dwc2` = config.txt block (through
  `boot_config`) `dtoverlay=dwc2,dr_mode=host`, one reboot. Reason (2026-12-03, drone1): with the Pi OS default `dwc_otg`
  (FIQ) driver, opening the ArduPilot FC's `/dev/ttyACM0` froze the Pi 4 of 4 times with no kernel message, also with
  the FC on battery power. `dwc_otg` stays selectable for comparison.
- Verify: the active host driver matches the knob (`/sys/bus/platform/drivers/<driver>/3f980000.usb` exists), the
  config.txt block matches the knob, the udev rule has the configured ids, ModemManager not active, `/dev/fc` present.
  Verified on drone1 2026-12-03 (task A5): `dwc2` bound after one reboot, and `dwc_otg` ↔ `dwc2` reversible.
- When `features.fc_usb` is off, `site.yml` removes the `fc_usb` boot block (same pattern as `uart_esp32`/`i2c`).
- udev rule `/etc/udev/rules.d/90-swarm-fc.rules`: match `fc_usb_vendor_id`/`fc_usb_product_id` and interface `ENV{ID_USB_INTERFACE_NUM}=="00"`, `SYMLINK+="fc"`, `GROUP="dialout"`, `MODE="0660"`. Reload rules + trigger.
- Disable ModemManager if installed (it probes ttyACM devices).
- Verify: `/dev/fc` exists when the FC is plugged in (warn-only if absent, var `fc_require: false`).

### 4.6 `mavlink_router`
- Install `mavlink-router` (not in Debian repos: build from source with meson/ninja — pin a release tag in defaults; skip build if the installed version matches). Build on the Zero 2W is slow (~10+ min): acceptable once; consider caching the built binary in `{{ swarm_state }}`.
- Config `/etc/mavlink-router/main.conf`: UART endpoint `{{ fc_device_symlink }}` @ `fc_baud`, one UDP **server** endpoint per entry in `mavlink_router_endpoints` on `127.0.0.1`.
- systemd unit `mavlink-router.service`, `Restart=always`, `After=dev-fc.device`, `BindsTo=dev-fc.device` is **not** used (router must survive FC replug; rely on restart).
- Verify: service active; a pymavlink one-shot on `udpout:127.0.0.1:14553` receives a `HEARTBEAT` within 5 s (warn-only without FC).

### 4.7 `python_env`
- Create venv at `{{ swarm_venv }}` **with `--system-site-packages`** (reuse apt-provided `numpy`, `zmq`).
- Install `app/requirements.txt` into it. Baseline content:
  ```
  pyserial
  pymavlink
  smbus2
  gpiod>=2.0        # libgpiod v2 Python bindings (used by esp32ctl)
  esptool           # pin a version; note v5 renamed commands to hyphenated form (write-flash, read-mac)
  pyyaml
  # ToF driver: wrapper around ST's ULD C driver (e.g. Pimoroni vl53l5cx library) — agent must verify the
  # correct package name/build on aarch64 Debian 12/13; do NOT implement the 84 KB firmware upload in pure Python.
  ```
- Do not use `--break-system-packages`; never pip-install into system Python.
- Re-run pip only when `requirements.txt` checksum changes (store hash in `{{ swarm_state }}`).
- Verify: `{{ swarm_venv }}/bin/python -c "import serial, pymavlink, smbus2, gpiod, esptool"`.

### 4.8 `esp32` (firmware update + identity)
Implements ESP32 reset and firmware updates **through the Pi**, with two switchable methods
(`esp32_flash_method`). Both share the same CLI, the same Ansible flow and the same safety rules.

#### 4.8.1 `esp32ctl` CLI (installed to `/usr/local/bin/esp32ctl`, venv Python, libgpiod v2)
```
esp32ctl reset            # pulse EN low 100 ms, release → normal boot            (both methods)
esp32ctl release          # set GPIO lines to input (high-Z) — the normal resting state
esp32ctl info             # {"cmd":"info"} → prints id, mac, fw version, running app sha256   (needs running firmware)
esp32ctl flash <bin> [--sha256 HEX]  # update firmware using the configured method (below); --sha256: the hash the image
                                     # must have (e.g. from SHA256SUMS); the ESP32 checks it, so a damaged file is rejected
esp32ctl mac              # MAC address: via `info` (uart_ota) or esptool read-mac (bootloader)
esp32ctl bootloader       # bootloader method only: hold GPIO0 low, pulse EN, hold until exit
```
Common rules for `flash`:
- Before touching the UART: `systemctl stop` every service whose `devices` includes `esp32_uart` (§7);
  restart them afterwards, **even on failure** (`try/finally`).
- GPIO lines are driven only while a command runs; at rest they are released (input).
- Exit non-zero with a clear message on failure. Print progress (%, bytes/s).

#### 4.8.2 Method `uart_ota` (current — DOIT DevKit V1, no IO0)
The running ESP32 firmware updates itself from an image streamed by the Pi over `/dev/serial0`.
Requires OTA-capable firmware already on the ESP32 (first flash once over USB from the laptop).

Protocol (Pi = host, ESP32 = device). Control messages are JSON lines; payload is binary frames.
```
1. Pi  → {"cmd":"ota_begin","size":<bytes>,"sha256":"<hex>","baud":460800,"chunk":1024}
2. ESP → {"evt":"ota_ready","baud":460800,"chunk":1024}     # or {"evt":"ota_error","reason":"..."}
   Both sides switch to the agreed baud (fallback: stay at 115200 if ESP replies baud 115200).
3. Pi  → binary frame:  0xA5 | seq:u32 LE | len:u16 LE | data[len] | crc32:u32 LE (over seq..data)
   ESP → {"evt":"ota_ack","seq":n}  or  {"evt":"ota_nak","seq":n,"reason":"crc|seq|write"}
   Pi resends on NAK or on 1 s timeout; abort after 5 retries of the same seq.
4. Pi  → {"cmd":"ota_end"}
   ESP verifies total size + SHA-256, sets the new boot partition, replies {"evt":"ota_ok"} and reboots.
   (On mismatch: {"evt":"ota_error","reason":"sha256"}, keeps the current firmware.)
5. Pi waits (≤ 10 s) at 115200 for {"evt":"hello","fw":"<version>","sha256":"<running app sha>"}.
   Pi replies {"cmd":"ota_confirm"} → ESP marks the app valid (cancel rollback).
   If no confirm arrives within 30 s after boot, the ESP32 reboots and the bootloader rolls back.
```
Abort at any step → Pi sends {"cmd":"ota_abort"}, restores 115200, runs `esp32ctl reset` if the device
stops responding.

ESP32 firmware requirements for this method (developer-owned, listed here so both sides match):
- Partition table with two OTA app slots (e.g. default 4 MB layout `app0`/`app1` + `otadata`).
- App rollback enabled (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`). Note: the stock Arduino-ESP32 bootloader may
  not have this enabled — build with ESP-IDF, or Arduino-as-IDF-component, in PlatformIO with a custom sdkconfig.
- Uses `esp_ota_begin / esp_ota_write / esp_ota_end / esp_ota_set_boot_partition`,
  `esp_ota_mark_app_valid_cancel_rollback()` on `ota_confirm`.
- Answers `{"cmd":"info"}` with `{"evt":"info","id":"...","mac":"AA:BB:..","fw":"<version>","sha256":"<running app sha>"}`.
- Sends `hello` once after boot.

Recovery: if the firmware is broken badly enough that it can't receive updates and rollback did not catch it,
reflash over USB from the laptop (or, with DevKitC V4 boards, switch to the `bootloader` method).

Artifact: **app image only** (`.pio/build/<env>/firmware.bin`) → `esp32_ota_firmware_local`.

#### 4.8.3 Method `bootloader` (later — DevKitC V4 / WROOM-32U with IO0 on header)
Wiring adds Pi GPIO24 → 1 kΩ → ESP32 IO0.
- Sequence: hold GPIO0 low → EN low 100 ms → EN high → wait 50 ms → run
  `esptool --chip esp32 --port {{ esp32_uart_device }} --baud {{ esp32_flash_baud }} --before no-reset --after no-reset write-flash 0x0 <merged.bin>`
  while still holding GPIO0 → release GPIO0 → pulse EN.
- Retry the bootloader entry once at 115200 if the high baud fails.
- `esp32ctl mac` uses `esptool read-mac` (works without valid firmware).
- Artifact: **merged image** (`esptool merge-bin`: bootloader @0x1000, partitions @0x8000, app @0x10000 → single image @0x0)
  → `esp32_merged_firmware_local`.
- Pin-version esptool; v5 uses hyphenated commands (`write-flash`, `read-mac`, `merge-bin`).

#### 4.8.4 Ansible tasks (both methods)
- Pick the artifact by method; skip the role gracefully (visible warning) if the file doesn't exist locally.
- Copy it to `{{ swarm_state }}/esp32/`.
- Flash only if the SHA-256 differs from `{{ swarm_state }}/esp32/flashed.sha256`
  (for `uart_ota` also compare with the running app sha256 from `esp32ctl info`), or if `esp32_force_flash=true`.
  Record the hash after success.
- Read MAC (`esp32ctl mac`) → set fact → write into `/etc/swarm/drone.yaml` and
  **fetch to `inventory/collected/<host>.yml`** on the laptop (also record `fw` version).
  These files are **committed to git** (decided 2026-12-03): every checkout then renders the same `drone.yaml`.
  When a run changes one, commit it like any other change. One file per drone, so tracks rarely conflict.
- Firmware build is **not** done on the Pi: the developer builds on the laptop with PlatformIO.
  One firmware image for all drones; the drone ID is not compiled in (assigned at runtime via `{"cmd":"set_id",...}`).

### 4.9 `app_deploy` (scripts & code — requirement: "load scripts and test over SSH")
- `ansible.posix.synchronize` (rsync) `app/` → `{{ swarm_app_dir }}`, `delete: true`, excluding `__pycache__`, `.venv`, `*.pyc`.
- If the sync changed files and `restart_on_deploy: true` (default true), restart `swarm.target` **only if it is active**
  (a stack stopped with `swarm-stop` or by `services_autostart: false` stays stopped). Agreed 2026-12-03.
- Must be runnable alone and fast: `make deploy HOST=drone1` (< 15 s for a typical change).
- Scripts in `app/scripts/` are runnable over SSH with `swarm-run <script> [args]` (§9). Ship at least:
  `esp32_echo_test.py`, `esp32_monitor.py` (prints JSON events from the ESP32), `i2c_scan.py`, `tof_read.py` (one sensor / all channels; ST UM2884 target_status: 5 = valid, 6/9 = valid with lower confidence, 13 = inconsistent (e.g. crosstalk/reflection), 255 = no target), `fc_heartbeat.py` (via UDP 14553), `gripper_test.py` (MAV_CMD_DO_GRIPPER open/close via FC).
- Bench diagnostics (not services, started by hand): `tof_web.py` serves a live grid of every ToF channel at
  `http://<host>.local:8080` (stdlib HTTP + SSE, works offline, no auth). Usage: `README.md` → "Debug ToF sensors".
- Scripts must refuse to start (clear message) if the device they need is owned by a running service, e.g. "swarm-comm owns /dev/serial0 — run `swarm-stop` first".

### 4.10 `services` (requirement: "run on startup and restart on failure")
See §7. Renders units from the `swarm_services` list.

### 4.11 `wifi_guard`
See §8.

### 4.12 `servo_bench_pwm` (optional, default off)
- config.txt block `dtoverlay=pwm,pin=18,func=2` for bench-testing the servo from the Pi via sysfs PWM. Final build drives the servo from the FC; keep off by default.

### 4.13 `verify`
- Includes `tasks/verify.yml` of every enabled role, collects results, prints one summary table (PASS / WARN / FAIL per check), fails the play only on FAIL.
- Roles are listed in the registry `verify_roles` (`roles/verify/defaults/main.yml`, order as §6, each with its feature flag).
  A registered role without `tasks/verify.yml` yet is skipped and named in a "not implemented yet" line, not a WARN.
- In check mode the table is printed but the play doesn't fail.
- Also: services in `swarm_services` with `enabled: true` are active; `NRestarts` per service reported (by the `services` verify);
  disk space and CPU temperature reported (PASS/WARN/FAIL by knobs); `vcgencmd get_throttled` reported (WARN only).

---

## 5. Boot-file end state (with default flags)

`/boot/firmware/config.txt` contains (in managed blocks):
```
enable_uart=1
dtoverlay=disable-bt
dtparam=i2c_arm=on
dtparam=i2c_arm_baudrate=400000
```
`/boot/firmware/cmdline.txt`: no `console=serial0,...` / `console=ttyAMA0,...`.

---

## 6. Ordering in `site.yml`

```
common → boot_config → uart_esp32 → i2c → fc_usb → servo_bench_pwm
→ [flush_handlers: reboot if needed]
→ python_env → mavlink_router → app_deploy → esp32 → services → wifi_guard
→ verify
```
Each role entry: `when: features.<name> | default(false)` and `tags: [<name>]`.

---

## 7. Services (startup + supervision)

### 7.1 Design
- One systemd **template file per service**, rendered from data — adding a service = adding a list item, no new role.
- All swarm services are `PartOf=swarm.target`; `swarm.target` is `WantedBy=multi-user.target` (enabled only if `services_autostart`).
- `systemctl restart swarm.target` restarts the whole stack; individual services can be restarted alone.
- Units for services removed from the list are stopped, disabled and deleted. Only units rendered by this role
  are candidates: each carries the header line `# ANSIBLE MANAGED: services`. Units of other roles that share the
  `swarm-` prefix (`swarm-linkmon.*` from `common`, `swarm-wifi-guard.service` from `wifi_guard`) are never touched.

### 7.2 Service list shape
```yaml
swarm_services:
  - name: swarm-comm                         # owns /dev/serial0 (ESP32 gateway client)
    description: ESP32 mesh gateway client
    exec: "{{ swarm_venv }}/bin/python -m swarm.comm"
    devices: [esp32_uart]                    # used by esp32ctl to stop/start around flashing
    enabled: true
  - name: swarm-tof                          # owns /dev/i2c-1 (ToF array)
    description: ToF sensor array client
    exec: "{{ swarm_venv }}/bin/python -m swarm.tof"
    devices: [i2c1]
    enabled: true
  - name: swarm-fc                           # talks to FC through mavlink-router UDP 14551
    description: Flight controller client
    exec: "{{ swarm_venv }}/bin/python -m swarm.fc"
    after: [mavlink-router]
    enabled: true
  - name: swarm-logic
    description: Swarm behaviour
    exec: "{{ swarm_venv }}/bin/python -m swarm.logic"
    after: [swarm-comm, swarm-tof, swarm-fc]
    enabled: false                           # off until logic exists
```
(Module names are placeholders; the Python package may start as stubs that log a heartbeat every 10 s (keeps journald volume and SD wear low).)

### 7.3 Unit template requirements
```ini
[Unit]
Description=Swarm: {{ item.description }}
After=network.target {{ item.after | map('regex_replace','$','.service') | join(' ') }}
PartOf=swarm.target
# never give up restarting (0 = no start limit). systemd has no inline comments: a comment needs its own line.
StartLimitIntervalSec={{ services_start_limit_interval_sec }}

[Service]
Type=simple
User={{ swarm_user }}
EnvironmentFile={{ swarm_etc }}/drone.env
Environment=PYTHONUNBUFFERED=1
WorkingDirectory={{ swarm_app_dir }}
ExecStart={{ item.exec }}
Restart=always
RestartSec={{ item.restart_sec | default(services_restart_sec_default) }}
RuntimeDirectory=swarm
RuntimeDirectoryPreserve=yes
# optional per item: Nice, CPUAffinity, WatchdogSec (+ sd_notify in app)

[Install]
WantedBy=swarm.target
```
- Role knobs (`roles/services/defaults/main.yml`): `services_start_limit_interval_sec: 0`, `services_restart_sec_default: 2`.
- Logs go to journald (`journalctl -u swarm-comm -f`).
- All services share `/run/swarm`. `RuntimeDirectoryPreserve=yes` prevents a service stop or restart
  from removing the directory and other services' socket paths. The directory remains until reboot, when
  `/run` is cleared, and is recreated on the next service start.
- Inter-process data (ToF → logic, comm → logic, fc → logic): ZeroMQ PUB/SUB on `ipc:///run/swarm/<name>.sock` (`RuntimeDirectory=swarm` in units). The agent creates a tiny `swarm/bus.py` helper; topic payloads are JSON.

### 7.4 Input checks and change order
Agreed 2026-12-03 (M6 review).
- **Checks before any change.** `swarm_services` must be a list of mappings. Per item: `name` and `exec` are
  non-empty strings; `after` and `devices`, when given, are lists (a string would render one `After=` entry per
  character, and `esp32ctl` rejects a non-list `devices`); `enabled`, when given, is boolean-like (true/false,
  yes/no, on/off, 1/0). One failed assert names the item and every wrong field. The name rules follow (regex,
  unique, not reserved). `description: null` and `restart_sec: null` count as unset; `restart_sec: 0` is kept.
- **Order of a run:** render the units and `swarm.target`, remove orphans → `daemon-reload` **task**, only when one
  of those changed → `meta: flush_handlers` (the `app_deploy` handler restarts `swarm.target` if it is active, §4.9)
  → enable/start → `try-restart` of changed units. The reload is a task, not a handler: handlers of imported roles
  run in definition order, so `app_deploy`'s restart would otherwise run on stale unit definitions.
- Known minor issue: when a unit file and the app change in the same run, the changed services restart twice
  (target restart, then `try-restart`). Harmless; accepted.

---

## 8. Wi-Fi flight guard

`swarm-wifi-guard.service` (not part of `swarm.target`) switches the Pi's Wi-Fi off while the drone is armed.
It is **configurable**, because during local development the developer stays close and debugs over SSH, so Wi-Fi must stay up.

### 8.1 Modes (`wifi_guard_mode`, set in `group_vars` or per drone in `host_vars`)

| Mode | Service | Behaviour | Use for |
|---|---|---|---|
| `off` **(default)** | stopped + disabled (unit still installed) | Wi-Fi never touched; always on | local development, bench, SSH debugging |
| `monitor` | running | reads arm state and **only logs** what it would do (`would block wifi: armed`); never calls rfkill | dry-run before real flights; verifying arm detection |
| `enforce` | running | full behaviour below | real flights / swarm tests at distance |

Examples:
```yaml
# host_vars/drone1.yml — dev drone, keep Wi-Fi always on
wifi_guard_mode: off
# group_vars/drones/main.yml — flight day
wifi_guard_mode: enforce
```
One-off override from the laptop without editing files: `make services HOST=drone1 WIFI_GUARD=enforce`
(passes `-e wifi_guard_mode=enforce`).

### 8.2 Runtime toggle on the Pi (no Ansible needed)
`wifi-guard off|monitor|enforce|status` (in `/usr/local/bin`):
- writes the mode to `{{ swarm_etc }}/wifi_guard.mode` and starts/stops/restarts the service accordingly;
- `status` prints mode, current arm state, Wi-Fi rfkill state, last transition time;
- the runtime choice persists across reboots **until the next Ansible run**, which re-applies `wifi_guard_mode` (inventory is the source of truth; Ansible prints a notice when it overwrites a differing runtime mode).
- `wifi-guard off` also immediately runs `rfkill unblock wifi`.

### 8.3 Behaviour in `enforce` mode
- Connects to mavlink-router UDP 14552, reads `HEARTBEAT.base_mode & MAV_MODE_FLAG_SAFETY_ARMED`.
- **Armed** → `rfkill block wifi` immediately.
- **Disarmed for ≥ `wifi_guard_disarm_delay_s`** → `rfkill unblock wifi`.
- **No FC heartbeat** (bench, FC unplugged) → Wi-Fi stays **ON** (never lock the developer out).
- **Ground-mode jumper fitted** (GPIO26 low) → Wi-Fi forced ON regardless of arm state (hardware override; log a warning if armed).
- **Switching away from `enforce`** (to `monitor` / `off`), and every service stop/crash/start → Wi-Fi unblocked (`ExecStopPost=rfkill unblock wifi`, unblock on start).

### 8.4 Common
- Reads its mode from `{{ swarm_etc }}/wifi_guard.mode` on start (rendered by Ansible, changed by `wifi-guard`).
- Runs as root (rfkill) or with `CAP_NET_ADMIN`; prefer a minimal-privilege unit.
- Every mode change and Wi-Fi state change logged to journald.
- `swarm-status` shows the current guard mode and Wi-Fi state.

---

## 9. Developer helpers on the Pi (`/usr/local/bin`)

| Command | Action |
|---|---|
| `swarm-run <script> [args]` | run `app/scripts/<script>` with the venv Python and `drone.env` loaded |
| `swarm-stop` / `swarm-start` | stop/start `swarm.target` (free devices for manual tests) |
| `swarm-status` | one-screen status: services, restarts, `/dev/fc`, `/dev/serial0` owner, Wi-Fi state, temperature |
| `swarm-logs [service]` | `journalctl -f` for all swarm units or one |
| `esp32ctl …` | see §4.8 |
| `wifi-guard off\|monitor\|enforce\|status` | switch/inspect the Wi-Fi flight guard at runtime (§8.2) |

---

## 10. Extensibility contract (`docs/ADDING_A_ROLE.md`)

To add a capability later (e.g. an SPI peripheral):
1. `roles/<name>/` with `defaults/main.yml`, `tasks/main.yml`, `tasks/verify.yml`, optional `templates/`, `handlers/`.
   Register it in `verify_roles` (`roles/verify/defaults/main.yml`, §4.13).
2. Add `features.<name>: false` to `group_vars/drones/main.yml`.
3. Add the role to `site.yml` at the right position with `when` + `tags`.
4. Boot-file changes → own `blockinfile` block via `boot_config` conventions; never edit another role's block.
5. Extra apt packages → role's own task (not by editing `common`). Extra Python deps → `app/requirements.txt`.
6. New long-running process → new item in `swarm_services` (no new unit-writing code). If it owns a device, add it to `devices`.
7. Reserve/document any GPIO in §1.2 of this spec.

Known future roles (not now): SPI device enablement (`dtparam=spi=on`, `spi` group), FC parameter deployment (upload a versioned ArduPilot param file via pymavlink), golden-image build.

---

## 11. Makefile targets (laptop)

```
make deps                      # ansible-galaxy install -r requirements.yml
make ping                      # ansible drones -m ping
make setup   [HOST=drone1]     # ansible-playbook site.yml (-l $(HOST))
make deploy  [HOST=drone1]     # playbooks/deploy.yml — app + scripts only
make flash   [HOST=drone1] [FORCE=1] [METHOD=uart_ota|bootloader]   # playbooks/esp32_flash.yml
make services [HOST=drone1] [WIFI_GUARD=off|monitor|enforce]
make verify  [HOST=drone1]
make check   [HOST=drone1]     # site.yml --check --diff
make lint                      # ansible-lint + yamllint + "vault.yml is encrypted" check
make vault-init                # create the vault password file (if missing) and an encrypted vault.yml from the example
make vault-edit                # ansible-vault edit inventory/group_vars/drones/vault.yml
```
Optional on every playbook target: `VAULT_PASS_FILE=/path` (default `~/.config/swarm-pi/vault-pass`, §3.4).
`HOST` omitted = all drones in parallel.

---

## 12. Implementation milestones & acceptance criteria

Agent: implement in this order; after each milestone run it against the real drone (`HOST=drone1`), then run it **again** and confirm `changed=0`.

**Order change agreed 2026-12-02:** M6 (services) and M5 (FC) may run before or in parallel with M4, because M4 waits for the ESP32
firmware (separate track). M7 and the M3b-2 watchdog setting are deferred (README "Nice to have"). M8 goes last.
**Status 2026-12-04:** M1–M4, M6 and M8 are done on drone1. M5 part 1 (`fc_usb`) is done; part 2 (`mavlink_router`, A2)
is in progress. M7 was brought back by the user on 2026-12-04 (stage 1 = code, `B3_M7_wifi_guard.md`). M3b-2 stays deferred.
M8 needs no more work: new roles join the summary table through the `verify_roles` registry (§4.13).
Parallel tracks and their rules: `docs/Development_tasks/parallel/00_COORDINATION.md`. ESP32 wire protocol: `docs/contracts/esp32_uart_protocol.md`.

| # | Milestone | Acceptance |
|---|---|---|
| M1 | Skeleton: repo layout, ansible.cfg, Makefile, `common`, `boot_config`, lint clean | `make ping` OK; `make setup` idempotent; `/etc/swarm/drone.env` correct; runs both with and without `vault.yml`; lint rejects a plaintext `vault.yml` |
| M2 | `uart_esp32` + `i2c` + reboot handling | after one automatic reboot: `/dev/serial0`→`ttyAMA0`, no getty, `/dev/i2c-1`, `i2cdetect` shows `0x70` |
| M3 | `python_env` + `app_deploy` + helpers + test scripts | `make deploy` < 15 s; `swarm-run i2c_scan.py`, `swarm-run esp32_echo_test.py` work over SSH |
| M4 | `esp32` role + `esp32ctl` (method `uart_ota`) | ESP32 pre-flashed once over USB with OTA-capable firmware; `make flash FORCE=1` updates it through the Pi; `esp32ctl info` shows the new fw version; a deliberately corrupted image is rejected (sha256) and the old firmware keeps running (`esp32ctl flash bad.bin --sha256 <hash of the good image>`; without `--sha256` a damaged file is rejected as `write` by image validation); `esp32ctl mac` matches known MAC; second `make flash` skips; MAC in `inventory/collected/`. (Repeat with `bootloader` method once DevKitC V4 boards are installed.) |
| M5 | `fc_usb` + `mavlink_router` | `/dev/fc` present; `swarm-run fc_heartbeat.py` receives HEARTBEAT via UDP 14553 |
| M6 | `services` | stub services start on boot; `kill -9` of a service → restarted within ~2 s; `swarm-stop` frees devices; removing a list item removes its unit |
| M7 | `wifi_guard` | default `off`: service inactive, Wi-Fi untouched. `monitor`: arming (props off!) only logs. `enforce`: arming blocks Wi-Fi; disarm → back after ~10 s; FC unplugged → stays on; jumper → forced on; `wifi-guard off` restores Wi-Fi immediately; next Ansible run re-applies inventory mode |
| M8 | `verify` | `make verify` prints summary table; deliberately broken check shows FAIL |

Safety for M7 and any FC test: **propellers removed**.

---

## 13. Non-goals for iteration 1

- UWB ranging hardware/software.
- Building ESP32 firmware on the Pi.
- Managing ArduPilot parameters.
- Swarm behaviour logic itself (only stubs/supervision).
- Golden SD image.

---

## Appendix A — Related decisions from design discussion (context, not Ansible tasks)

- **RF coexistence:** ELRS 2.4 GHz and ESP-NOW share a band → ESP32 and ELRS antennas ≥10–15 cm apart and not parallel; reduce ESP32 TX power in firmware (`esp_wifi_set_max_tx_power`); fixed ESP-NOW channel at a band edge (1 or 13); consider an ESP32 board with u.FL external antenna (ESP32-WROOM-32U). Consider ELRS 868 MHz later.
- **Placement priorities:** GPS on a mast, far from Pi/VTX/ESC/battery leads; ELRS ↔ ESP32 separated; antennas outside carbon plates. Check GPS satellite count/SNR with Pi+VTX on vs off, and ELRS LQ while the ESP32 broadcasts.
- **VTX:** Germany licence-free 5.8 GHz limit 25 mW EIRP.
- **Obstacle avoidance (later iteration):** pilot flies via ELRS; the Pi sends ToF data as `OBSTACLE_DISTANCE` (arbitrary sector spacing, fits 6 sensors at 60°); ArduPilot `PRX1_TYPE=2`, `AVOID_ENABLE` incl. proximity, `AVOID_MARGIN`, `AVOID_BEHAVE`. Works fully in Loiter. Indoors Loiter needs an optical-flow + lidar module (Matek 3901-L0X ≤~2 m, or MicoAir MTF-01 ≤~8 m) on FC UART6 (`SERIAL6_PROTOCOL=32`, `FLOW_TYPE=7`, `RNGFND1_TYPE=32`). Optional Pi emergency layer: switch FC to BRAKE. Avoid RC override.
- **Swarm awareness (later):** each drone broadcasts its own state (position, velocity, yaw, attitude, altitude) over ESP-NOW at 10–20 Hz; velocity matters more than orientation for collision avoidance.
- **Power:** BEC (buck) 6S → 5 V, then AMS1117 LDO 5 V → 3.3 V; LDOs never on battery voltage.
- **Language:** Python is fine for the Pi's 5–20 Hz decision layer; real-time loops are in ArduPilot (C++) and ESP32 firmware (C++). Profile with `py-spy`; port hotspots to Rust only if measured.
- **ESP32 firmware expectations (developer-owned):** UART0 at 115200 for the app link, `CORE_DEBUG_LEVEL=0`, JSON-lines protocol (`cmd`/`evt`), drone ID assignable at runtime from the Pi (e.g. `{"cmd":"set_id","id":"DRONE_1"}`, persisted in NVS), one firmware image for all drones, `info` + `hello` messages and the UART OTA protocol with rollback (§4.8.2).
- **ESP32 hardware plan:** current DOIT DevKit V1 (30-pin, PCB antenna, no IO0 on header) → `uart_ota`. Replacement: ESP32-DevKitC V4 with WROOM-32U (IO0 on header, u.FL antenna) → `bootloader` method available. In flight use a light IPEX 2.4 GHz antenna (flex PCB or ELRS-style T-antenna) instead of the kit's SMA antennas; secure the u.FL connector; never transmit without an antenna.