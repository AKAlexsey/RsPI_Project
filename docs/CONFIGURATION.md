# swarm-pi: deployment configuration reference

State: **2026-12-04**, branch `automate-setup`. This file lists every setting you're expected to change:

- what it configures;
- its possible values;
- how to set it and apply it.

The spec ([01_Ansible_automation.md](Development_tasks/01_Ansible_automation.md)) is binding for names and design.
Architecture: [architecture/README.md](architecture/README.md).

Settings marked **(after A2)** or **(after M7)** belong to roles that are written but not merged yet.

---

## 1. Where configuration lives

All configuration is on the **laptop**, in the repo. Never edit the generated files on the Pi: the next Ansible run
overwrites them.

| Level | File | Use for |
|---|---|---|
| Role defaults (lowest priority) | `roles/<role>/defaults/main.yml` | A role's own knobs, named `<role>_<knob>`. Don't edit these to configure a drone: override them instead |
| Fleet (all drones) | `inventory/group_vars/drones/main.yml` | Shared values: paths, feature flags, hardware ids, ports, services |
| Secrets (all drones) | `inventory/group_vars/drones/vault.yml` | Encrypted. Local only, never committed |
| One drone | `inventory/host_vars/droneN.yml` | `drone_id` and per-drone overrides |
| One run (highest priority) | `make … EXTRA='-e name=value'` or a Makefile option | Experiments and one-off overrides. Not persistent: the next normal run puts back the file values |
| Generated, don't edit | `inventory/collected/droneN.yml` | Facts read from the drone (ESP32 MAC and firmware) |

The precedence is Ansible's: **role defaults < group_vars < host_vars < `-e` on the command line.**

Any role knob can be overridden in `group_vars` (all drones) or `host_vars` (one drone) by writing the same variable name.

## 2. How to change a setting

1. Edit the file at the right level (§1).
2. Preview the change: `make check HOST=drone1`. This is a dry run that shows a diff and changes nothing.
3. Apply it with the target that runs the affected role (table below). Changes to boot files trigger **one
   automatic reboot**.
4. Check it: `make verify HOST=drone1` must show 0 FAIL.
5. Commit the inventory change. Never commit `vault.yml`.

| Target | Runs | Use after changing |
|---|---|---|
| `make setup` | Everything (`site.yml`), 8–9 min | Anything. The safe default |
| `make deploy` | `app_deploy` only, fast | Code in `app/` (no settings) |
| `make services` | `services` (+ `wifi_guard` after M7) | `swarm_services`, `services_autostart`, `wifi_guard_mode` |
| `make flash` | ESP32 firmware update | `firmware/esp32/` artifacts, `esp32_*` flash settings |
| `make setup EXTRA='--tags <role>'` | One role (plus the always-run boot handling) | One role's settings; faster than a full setup |

## 3. Makefile options

Add them to any target, for example `make setup HOST=drone1 FORCE=1`.

| Option | Values | Effect |
|---|---|---|
| `HOST` | `drone1` … `drone5` | Limit the run to one drone (`-l`). Without it, every drone in `inventory/hosts.yml` |
| `FORCE` | `1` | `make flash`: reflash the ESP32 even if the firmware hash is unchanged (`esp32_force_flash=true`) |
| `METHOD` | `uart_ota`, `bootloader` | ESP32 flash method for this run (`esp32_flash_method`). Both are implemented; drone1 uses `bootloader` (N12) |
| `CONTROL` | `pilot`, `follower` | `swarm-fc` control mode for this run (`fc_control_mode`, §6.9). The next plain run restores the inventory value **(after D5)** |
| `WIFI_GUARD` | `off`, `monitor`, `enforce` | Wi-Fi guard mode for this run (`wifi_guard_mode`) **(after M7)** |
| `EXTRA` | any `ansible-playbook` arguments | For example `EXTRA='-e fc_usb_host_driver=dwc_otg'`, `EXTRA='--tags i2c'` |
| `VAULT_PASS_FILE` | a path | Vault key file. Default `~/.config/swarm-pi/vault-pass` |

`EXTRA=…` on the command line **replaces** the Makefile's own `EXTRA`. So `FORCE`, `METHOD`, `WIFI_GUARD` and
`CONTROL` are ignored in the same call. Combine them by hand, for example `EXTRA='-e esp32_force_flash=true -e esp32_flash_method=uart_ota'`.

## 4. Inventory: drones and identity

### 4.1 `inventory/hosts.yml`: which drones exist
```yaml
all:
  children:
    drones:
      hosts:
        drone1: { ansible_host: drone1.local }
        # drone2: { ansible_host: drone2.local }   # enable when drone2's Pi is set up
```
- Use the mDNS name (`droneN.local`), never an IP: the address changes between boots.
- Uncomment a drone only once its Pi exists. An unreachable host makes every run without `HOST` fail.

### 4.2 `inventory/host_vars/droneN.yml`: per-drone values

| Variable | Required | Values | What it configures |
|---|---|---|---|
| `drone_id` | **yes** | `DRONE_1` … `DRONE_5` (non-empty string, unique per drone) | Written to `/etc/swarm/drone.env` (`DRONE_ID`) and `/etc/swarm/drone.yaml`. The services and the ESP32 identity use it. `common` fails the run if it's missing |
| any group or role variable | no | as in §6–§7 | A per-drone override, for example `wifi_guard_mode: "off"` on a bench drone |

`host_vars/drone2.yml` (`DRONE_2`) already exists for when drone2 is added.

### 4.3 `inventory/collected/droneN.yml` (generated)
The `esp32` role writes `esp32_mac` and `esp32_fw` here after reading the ESP32. `common` copies them into
`drone.yaml`. Don't edit this file.

## 5. Secrets (Ansible Vault)

| Variable | File | What it configures |
|---|---|---|
| `vault_swarm_become_password` | `inventory/group_vars/drones/vault.yml` (encrypted) | The sudo password of `swarm_user` on the drones (the same on all). Feeds `ansible_become_password`. Unused if the Pi has passwordless sudo |

- First time on a laptop: `make vault-init`. It creates the key `~/.config/swarm-pi/vault-pass` and the encrypted file,
  then opens an editor.
- Change the password: `make vault-edit`.
- The file is gitignored and stays on the laptop. Back up the key file and keep the password in a password manager.
  If you lose them, run `make vault-init` again.
- `make lint` fails if a `vault.yml` is not encrypted.
- A git worktree needs its own copy of `vault.yml`.

## 6. Fleet settings: `inventory/group_vars/drones/main.yml`

### 6.1 User and paths

| Variable | Default | What it configures |
|---|---|---|
| `swarm_user` | `akalexsey` | The user Ansible logs in as (created by Pi Imager). The services run as this user. It must exist on the image |
| `swarm_root` | `/opt/swarm` | Root of the installation |
| `swarm_venv` | `/opt/swarm/venv` | Python venv |
| `swarm_app_dir` | `/opt/swarm/app` | Deployed `app/` |
| `swarm_etc` | `/etc/swarm` | `drone.env`, `drone.yaml`, `services.yaml`, `esp32.env`, `wifi_guard.mode` |
| `swarm_state` | `/var/lib/swarm` | State: boot backups, requirement hashes, ESP32 flashed hash, build caches |
| `swarm_target` | `swarm.target` | Name of the systemd target that groups the swarm services |

Change the paths only before the first setup of a drone. Changing them later leaves the old directories behind.

### 6.2 Feature flags (`features:`)

Every role after `common`/`boot_config` runs only if its flag is `true`.

| Flag | Default | Role | When set to `false` |
|---|---|---|---|
| `uart_esp32` | `true` | UART for the ESP32, serial console off, Bluetooth off | The `config.txt` block is **removed** (reboot). Other changes stay |
| `i2c` | `true` | I2C bus for the ToF mux | The `config.txt` block is **removed** (reboot) |
| `fc_usb` | `true` | USB host driver `dwc2` + `/dev/fc` rule | The `config.txt` block is **removed** (reboot → back to `dwc_otg`, which froze the Pi with the FC) |
| `mavlink_router` | `true` | mavlink-router build + service **(after A2)** | Role skipped; nothing is uninstalled |
| `python_env` | `true` | venv + Python packages | Role skipped; nothing is uninstalled |
| `esp32` | `true` | `esp32ctl`, ESP32 flash and identity | Role skipped |
| `tof` | `true` | `/etc/swarm/tof.yaml` for `swarm-tof` (sensor list and poses), verify rows | Role skipped; the file stays |
| `app_deploy` | `true` | Copy `app/` to the Pi | Role skipped |
| `services` | `true` | systemd units, `swarm.target` | Role skipped; existing units stay and keep running |
| `wifi_guard` | `true` | Wi-Fi flight guard **(after M7)**. Installing it changes nothing on its own: behaviour comes from `wifi_guard_mode` | Role skipped |
| `fc_params` | `true` | `fc-params` tool + ArduPilot parameters from the inventory (§6.10) **(after N2)** | Role skipped; the FC keeps its parameters |
| `fc_control` | `true` | `/etc/swarm/fc.env` and the control mode file for `swarm-fc`, `swarm-control` (§6.9) **(after N3)** | Role skipped; the files stay |
| `servo_bench_pwm` | `false` | Optional bench servo on GPIO18 (spec §4.12) | Not implemented |

Only the three boot-file roles undo their change when switched off. For the other roles, `false` means
"stop managing it", not "uninstall".

### 6.3 ESP32 (UART, reset, firmware)

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `esp32_uart_device` | `/dev/serial0` | device path | The ESP32 serial port (→ `ttyAMA0`). `ESP32_PORT` in `drone.env` |
| `esp32_uart_baud` | `115200` | baud | Normal link speed. It must match the firmware |
| `esp32_flash_method` | `uart_ota` | `uart_ota` (implemented), `bootloader` (not implemented yet: the run fails with a message) | How `make flash` updates the ESP32. `uart_ota` for the current DOIT V1 boards; `bootloader` for DevKitC V4 / WROOM-32U |
| `esp32_force_flash` | `false` | `true`, `false` | Reflash even if the hash is unchanged (`FORCE=1`) |
| `esp32_ota_firmware_local` | `firmware/esp32/firmware.bin` | laptop path | App image for `uart_ota` |
| `esp32_ota_baud` | `460800` | baud | Temporary speed during the OTA transfer. It falls back to `esp32_uart_baud` |
| `esp32_ota_chunk_size` | `1024` | bytes | OTA frame size |
| `esp32_merged_firmware_local` | `firmware/esp32/firmware-merged.bin` | laptop path | Full image for `bootloader` |
| `esp32_flash_baud` | `460800` | baud | `bootloader` method speed |
| `esp32_gpio_chip` | `gpiochip0` | chip name | GPIO chip for EN/BOOT (Zero 2W: `gpiochip0`) |
| `esp32_en_gpio` | `23` | GPIO number | Pi pin wired to ESP32 EN (reset). **Wiring**: change only with a rewire (spec §1.2) |
| `esp32_boot_gpio` | `24` | GPIO number | Pi pin wired to ESP32 GPIO0. `bootloader` method only |

The firmware files in `firmware/esp32/` are local only (gitignored). Track C publishes them in
`swarm-coord/firmware/esp32/`.

#### 6.3.1 ESP32 mesh (`swarm-comm`, role defaults in `roles/esp32/defaults/main.yml`)

These values are rendered into `/etc/swarm/esp32.env` as `ESP32_MESH_*`. `swarm-comm` sends them to the ESP32 as UART
`mesh_config` after every ESP32 reset, because the firmware doesn't store them. A change restarts `swarm-comm`. **Every
drone and the laptop board must use the same `esp32_mesh_channel`.** The ranges are checked by an assert before
anything is written.

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `esp32_mesh_channel` | `1` | 1–13 | ESP-NOW Wi-Fi channel. A band edge keeps clear of the access point |
| `esp32_mesh_tx_power_dbm` | `8` | 2–20 | Requested TX power. The driver quantises it, so `esp32.status.tx_power_dbm` shows the applied value (8 → 6 on drone1) |
| `esp32_mesh_state_hz` | `5` | 1–10 | How often this drone's state v1 is broadcast |
| `esp32_mesh_state_max_age_ms` | `500` | 100–5000 | The firmware stops broadcasting a state older than this (for example when `swarm-comm` dies) |
| `esp32_mesh_peer_timeout_ms` | `3000` | 1000–10000, at least 2 × `announce_ms` | A peer with no traffic for this long becomes `lost` |
| `esp32_mesh_announce_ms` | `1000` | 200–5000 | Interval of the mesh ANNOUNCE |

The mesh **id** (`DRONE_1`, ...) is not a knob here. It comes from `drone_id` (host_vars) and is written by the `esp32`
role (`esp32ctl set-id`), never by `swarm-comm`.

#### 6.3.2 UWB ranging (`swarm-comm`, U5; contract [uwb_ranging.md](contracts/uwb_ranging.md) §5, §8)

These values are rendered into `esp32.env` as `ESP32_UWB_*`. They are sent as UART `uwb_config` after every ESP32
reset, **only** to firmware that reports the `"uwb"` capability; older firmware gets nothing. **All drones must use the
same values, except `ant_delay`.**

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `esp32_uwb_enable` | `true` | bool | `false` = the module stays idle and the drone doesn't take part in ranging |
| `esp32_uwb_channel` | `9` | 5, 9 | UWB channel |
| `esp32_uwb_slot_ms` | `10` | 5–50 | One ranging slot per pair of drones |
| `esp32_uwb_guard_ms` | `2` | 1–10, below `slot_ms / 2` | Guard time at the start of a slot |
| `esp32_uwb_sched_ms` | `1000` | 200–5000 | How often the schedule owner broadcasts the schedule |
| `esp32_uwb_reply_delay_us` | `1500` | 500–5000 | DS-TWR reply delay |
| `esp32_uwb_ant_delay` | `16385` | 15000–17500 | **Per board**, from calibration. Set it in `host_vars/droneN.yml` |
| `esp32_uwb_filter_n` | `5` | 1–15 | Median filter length (1 = none) |
| `esp32_uwb_gate_m` | `1.0` | 0.1–10 | A sample this far from the median is dropped (`outlier`) |
| `esp32_uwb_max_range_m` | `60` | 5–60 | Longer readings are treated as errors |
| `esp32_uwb_report_hz` | `5` | 1–5 | Rate of the `ranges` line, and so of `esp32.ranges`. At most 5 while the UART is 115200 |
| `esp32_uwb_require` | `false` | bool | `true`: a missing module makes `esp32.service` `degraded` and `make verify` FAIL. `false`: WARN |
| `esp32_uwb_verify_listen_s` | `3` | seconds | How long `make verify` listens for ranges |

### 6.4 I2C / ToF

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `i2c_baudrate` | `400000` | `100000`, `400000`, `1000000` | I2C bus speed (`dtparam=i2c_arm_baudrate`). **Reboot.** `1000000` lets 5–6 VL53L7CX reach about 15 Hz each (measured 15.1 Hz); not enabled yet |
| `i2c_expected_addresses` | `["0x70"]` | list of hex strings | Devices `make verify` expects on the bare bus (the TCA9548A mux) |
| `i2c_require_devices` | `false` | `true`, `false` | `false`: a missing device is WARN (harness unplugged). `true`: FAIL |

**ToF sensors (`swarm-tof`, N4; contract [swarm_bus.md](contracts/swarm_bus.md) §5.1).** The fleet values are in the
`# track E: N4` block of `group_vars/drones/main.yml`. The `tof` role renders them into `/etc/swarm/tof.yaml`, checks the
file with the service's own validator (`tof_config.py`), and `swarm-tof` reads it at start-up.

| Variable | Default | What it configures |
|---|---|---|
| `tof_sensors` | 6 entries, channels 0–5 (channel 5 `enabled: false`) | One entry per sensor: `name`, mux `channel`, `enabled`, `pos_m` [forward, right, up] in metres, `yaw_deg` (0 = forward, clockwise positive), `pitch_deg` (+90 = up), `roll_deg`. Optional per-sensor overrides: `res`, `hz`, `fov_deg`, `max_range_m`, `min_range_m`. **The current poses are placeholders: the sensors are not mounted yet** |
| `tof_defaults` | `res: 4`, `hz: 15`, `fov_deg: [60, 60]`, `max_range_m: 4.0`, `min_range_m: 0.02` | Applied to every sensor that doesn't set its own. `res` 4 (4×4) or 8 (8×8). The driver limit is 60 Hz at 4×4 and 15 Hz at 8×8 |
| `tof_obstacle_band_m` | `0.5` | Height band around the reference point. Only zones inside it count for the horizontal sectors |
| `tof_obstacles_hz` | `10` | Rate of `tof.obstacles` |
| `tof_retry_s` | `30` | How often a missing sensor is probed again |
| `tof_require_sensors` | `false` (role default) | `true`: a degraded `tof.service` is FAIL in `make verify`. `false`: WARN |
| `tof_init_timeout_s`, `tof_init_attempts`, `tof_max_i2c_errors` | `30`, `2`, `5` (role defaults) | Bring-up safety nets for one sensor |

- **Horizontal vs vertical:** a sensor with `|pitch_deg|` over 45 is vertical. Vertical sensors feed
  `up_min_m`/`down_min_m`; the others each make one sector.
- **Keep the list order.** Disable a broken sensor with `enabled: false` rather than deleting it, so the sensor
  indices never shift.
- **Trying a value on the Pi:**
  1. edit `/etc/swarm/tof.yaml`;
  2. run `swarm-run tof_config.py` to validate it;
  3. run `sudo systemctl restart swarm-tof`.

  The next `make setup` puts the inventory values back, so make permanent changes in group_vars or host_vars.

### 6.5 Flight controller (USB)

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `fc_device_symlink` | `/dev/fc` | path | Stable name the udev rule creates for the FC port |
| `fc_usb_vendor_id` | `"1209"` | 4 hex digits, quoted | USB vendor id matched by the udev rule (ArduPilot) |
| `fc_usb_product_id` | `"5741"` | 4 hex digits, quoted | USB product id (ArduPilot application on the GEPRC Taker H743; check with `lsusb`). The bootloader uses a different id |
| `fc_baud` | `115200` | baud | Serial speed for mavlink-router **(after A2)**. USB CDC ignores it in practice |
| `fc_require` | `false` | `true`, `false` | `false`: no FC plugged in is WARN. `true`: FAIL |
| `fc_sysid` | `1` | 1–254, unique per drone | The vehicle's MAVLink system id. The `fc_params` role writes it to the FC as `MAV_SYSID` (called `SYSID_THISMAV` before ArduCopter 4.7); Pi clients send it as their source system. Set it per drone in `host_vars`. A duplicate in the same play fails the run |

### 6.6 MAVLink router endpoints **(after A2)**

```yaml
mavlink_router_endpoints:
  - { name: swarm, port: 14551 }   # swarm-fc service; also FC_UDP_PORT in drone.env
  - { name: guard, port: 14552 }   # Wi-Fi guard
  - { name: tools, port: 14553 }   # ad-hoc scripts (fc_heartbeat.py), mavproxy
  - { name: params, port: 14554 }  # fc-params and its verify probe (N2)
```
- Each item becomes one UDP server endpoint on `127.0.0.1`. Clients must send first.
- The `swarm`, `guard` and `params` names are looked up by other roles, so keep those names.
- Add one item per new long-running FC client. Don't share an endpoint between two services.

### 6.7 Wi-Fi flight guard **(after M7)**

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `wifi_guard_mode` | `"off"` | `"off"`, `"monitor"`, `"enforce"`, **quoted** (an unquoted `off` is the boolean false in YAML) | `off`: service stopped, Wi-Fi never touched (development). `monitor`: only logs what it would do. `enforce`: Wi-Fi off while the FC is armed |
| `wifi_guard_disarm_delay_s` | `10` | seconds | In `enforce`: how long the FC must be disarmed before Wi-Fi comes back |
| `ground_mode_gpio` | `26` | GPIO number | Ground-mode jumper input (to GND = Wi-Fi forced on). **Wiring** |

- **Per drone:** set `wifi_guard_mode` in `host_vars/droneN.yml`.
- **For one run:** `make services HOST=drone1 WIFI_GUARD=monitor`.
- **On the Pi, until the next Ansible run:** `sudo wifi-guard monitor`.

Behaviour is in spec §8.

### 6.8 Services

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `services_autostart` | `true` | `true`, `false` | `true`: `swarm.target` is enabled at boot and the services are started. `false` (bench drone): the target is disabled, running services are left alone, nothing starts at boot |
| `restart_on_deploy` | `true` | `true`, `false` | Restart `swarm.target` (and a running Wi-Fi guard) after `make deploy` changed app files |
| `swarm_services` | 4 items (below) | list | One systemd unit per item, `swarm-<name>.service`, all `PartOf=swarm.target` |

The fields of a `swarm_services` item:

| Field | Required | Values | Meaning |
|---|---|---|---|
| `name` | yes | `swarm-[a-z0-9-]+`, unique; not `swarm-linkmon` or `swarm-wifi-guard` | Unit name (`<name>.service`) |
| `exec` | yes | command line | `ExecStart` |
| `description` | no | text | `Description=Swarm: …` |
| `devices` | no | list, for example `[esp32_uart]`, `[i2c1]` | Devices the service owns. `esp32ctl flash` stops services with `esp32_uart` while flashing |
| `after` | no | list of unit names without `.service` | Start order |
| `enabled` | no (default `true`) | boolean-like | `false`: the unit exists but is disabled and stopped |
| `restart_sec` | no | seconds (default 2) | Delay before an automatic restart |
| `nice` | no | -20…19 | CPU priority |
| `cpu_affinity` | no | CPU number(s) | Pin the service to cores |
| `watchdog_sec` | no | seconds | systemd watchdog (the app must send `sd_notify`) |

Today's list:

| Service | Owns | Enabled |
|---|---|---|
| `swarm-comm` | `esp32_uart` | yes |
| `swarm-tof` | `i2c1` | yes |
| `swarm-fc` | – (`after: mavlink-router`) | yes |
| `swarm-logic` | – | **no**, until the logic exists |

- **Remove a service:** delete its item. The next `make services` stops and deletes its unit.
- **Disable it but keep it:** set `enabled: false`.
- Every field is checked before any change. A wrong type fails the run and names the item and the field.

### 6.9 Flight limits and `swarm-fc` (`fc_control`) **(after N3)**

The indoor limits have one source: these values. The FC parameter set `limits_indoor` (§6.10) and the clamps of
`swarm-fc` are derived from them, and `fc.status` reports them.

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `fc_max_speed_mps` | `0.5` | m/s | Horizontal speed limit: `swarm-fc` clamps `set_velocity`; the FC gets `WP_SPD` |
| `fc_max_alt_m` | `1.5` | m | Altitude ceiling: `swarm-fc` stops a climb at it (it can pass it by a few cm, see README known issues); the FC gets `FENCE_ALT_MAX` |
| `fc_max_climb_mps` | `0.3` | m/s | Vertical speed limit of `set_velocity` and of the altitude controller |
| `fc_max_yaw_rate_dps` | `45` | deg/s | Yaw rate limit |
| `fc_control_mode` | `pilot` | `pilot`, `follower` | Control mode, written to `/etc/swarm/fc_control.mode` and reported in `fc.status`. No behaviour in contract v1 |
| `fc_telemetry_rates_hz` | status 2, attitude 10, local_position 10, lidar_altitude 10, flow 5, battery 1, gps 1 | Hz per topic, 0–50 | Publish rate of each `fc.*` topic; the FC streams are requested at the same rates. `0` turns a topic off; `status` must be > 0 |
| `fc_control_env_path` | `/etc/swarm/fc.env` | path | The file the role renders and the `swarm-fc` unit loads |

- A change in `fc.env` restarts `swarm-fc` (only if it is running). A change of the control mode does not: `swarm-fc`
  re-reads the mode file while running.
- **Switch the mode at runtime:** `swarm-control pilot|follower|status` on the drone. It lasts until the next
  `make setup`/`make services`, which writes `fc_control_mode` back (the same pattern as `wifi-guard`).

### 6.10 FC parameters (`inventory/group_vars/drones/fc_params.yml`) **(after N2)**

`make setup` compares the wanted ArduPilot parameters with the FC and writes only the ones that differ: a backup
first, then the write, then a read-back. The FC must be disarmed. It **never reboots the FC**: parameters that need a
reboot are listed in a warning. The backups are fetched to `backups/fc_params/<drone>/` on the laptop (gitignored).

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `fc_params_sets` | `base`, `limits_indoor`, `flow_matek` | name → `{PARAM: value}` | Named parameter sets. Values may be Jinja, for example `"{{ fc_max_alt_m }}"`; don't repeat a limit as a literal number |
| `fc_params_enabled_sets` | `[base, limits_indoor]` | list of set names | Applied in this order; a later set wins |
| `fc_params_host` | `{}` | `{PARAM: value}` | Per-drone overrides, in `host_vars`. Wins over every set |
| `fc_params_matek_serial` | `null` | FC UART number | The `SERIALn` the Matek 3901-L0X is wired to. Enabling `flow_matek` while it is `null` fails the run |

- `MAV_SYSID` comes only from `fc_sysid` (§6.5). A set or an override that gives it another value fails the run.
- Every name is checked against the FC's own parameter list: `fc-params apply` refuses a name the FC doesn't have.
  ArduCopter 4.7 renamed some parameters (`SYSID_THISMAV` → `MAV_SYSID`, `WPNAV_SPEED` in cm/s → `WP_SPD` in m/s).
- `flow_matek` (optical flow and rangefinder over MSP) is defined but not enabled until the Matek is wired.
- On the drone, `fc-params dump|get|set|diff|apply` does the same by hand (`fc-params --help`).

## 7. Role knobs you may want to tune

Override them in `group_vars` or `host_vars` with the same name. Everything else is in `roles/<role>/defaults/main.yml`,
with comments.

### 7.1 `common` (OS base)

| Variable | Default | What it configures |
|---|---|---|
| `common_packages_extra` | `[]` | Extra apt packages for all drones |
| `common_journald_system_max_use` | `200M` | Size cap of the persistent journal |
| `common_journald_sync_interval` | `10s` | How often logs are flushed to the SD card (lower = less lost on a power cut, more wear) |
| `common_wifi_powersave_disable` | `true` | Wi-Fi power-save off (it stalls SSH on the Zero 2W) |
| `common_linkmon_enable` | `true` | The Wi-Fi heartbeat line in the journal every `common_linkmon_interval` |
| `common_linkmon_interval` | `60s` | Heartbeat period |
| `common_linkmon_avahi_selfheal` | `true` | Restart avahi if the mDNS name drifts from `<hostname>.local` |
| `common_avahi_manage` | `true` | Manage avahi (IPv6 off for mDNS, so the name stays stable) |
| `common_user_groups` | `dialout`, `i2c`, `gpio` | Groups `swarm_user` is added to |

### 7.2 `boot_config` (boot files and reboots)

| Variable | Default | What it configures |
|---|---|---|
| `boot_config_reboot_allowed` | `true` | `true`: reboot automatically when a boot file changed. `false`: only warn ("reboot pending"); you reboot by hand |
| `boot_config_reboot_timeout` | `600` | Seconds to wait for the drone to come back |

### 7.3 `fc_usb`

| Variable | Default | Values | What it configures |
|---|---|---|---|
| `fc_usb_host_driver` | `dwc2` | `dwc2`, `dwc_otg` | USB host driver of the OTG port. **Reboot.** Keep `dwc2`: with `dwc_otg`, opening the FC port froze the Pi (spec §4.5). `dwc_otg` stays available for comparison |

### 7.4 `verify` (health thresholds)

| Variable | Default | What it configures |
|---|---|---|
| `verify_disk_warn_pct` / `verify_disk_fail_pct` | `15` / `5` | Free disk space (%) that gives WARN / FAIL |
| `verify_temp_warn_c` / `verify_temp_fail_c` | `75` / `82` | CPU temperature (°C) that gives WARN / FAIL |

### 7.5 `services`

| Variable | Default | What it configures |
|---|---|---|
| `services_restart_sec_default` | `2` | Restart delay for items without `restart_sec` |
| `services_start_limit_interval_sec` | `0` | `0` = never stop restarting a crashing service |

### 7.6 `fc_params`

| Variable | Default | What it configures |
|---|---|---|
| `fc_params_require_fc` | `false` | `false`: an FC that doesn't answer is a WARN and the run goes on. `true`: FAIL |
| `fc_params_connect_timeout_s` | `5` | Wait for the first FC heartbeat |
| `fc_params_heartbeat_max_age_s` | `3` | A write needs a heartbeat at most this old (checked before every write) |
| `fc_params_dump_timeout_s` | `90` | A complete parameter dump |
| `fc_params_retries` | `5` | Retries of one parameter read or write |
| `fc_params_backup_keep` | `20` | Newest backups kept on the drone (the laptop keeps all of them) |
| `fc_params_reboot_patterns` | `SERIAL*_PROTOCOL`, `FLOW_TYPE`, `MAV_SYSID`, … | Parameters reported as "needs an FC reboot" |

### 7.7 `fc_control` (`swarm-fc`)

The role checks the ranges before writing `fc.env`. `swarm.fc.settings` has the same defaults (a test keeps them equal).

| Variable | Default | Range | What it configures |
|---|---|---|---|
| `fc_control_heartbeat_timeout_s` | `3` | s | No FC heartbeat for this long → `fc.status.connected = false` |
| `fc_control_setpoint_timeout_s` | `0.5` | 0.2–1.0 s | No `set_velocity`/`set_altitude` refresh for this long → one `hold`, then nothing is sent |
| `fc_control_setpoint_rate_hz` | `10` | 2–50 Hz | Rate of the setpoint stream to the FC |
| `fc_control_lease_ttl_default_s` | `1.0` | 0.2–2.0 s | Lease lifetime when `acquire` gives no `ttl_s` |
| `fc_control_alt_kp` | `0.8` | > 0, ≤ 5 (1/s) | Gain of the Pi-side altitude controller |
| `fc_control_gripper_ack_timeout_s` | `2.0` | 0.1–2.0 s | Wait for the FC's answer to a gripper command |
| `fc_control_flow_min_quality` | `1` | 0–255 | `fc.flow.valid` needs at least this quality |
| `fc_control_confirm_timeout_s` | `3` | s | `swarm-control` waits this long for `fc.status` to show the new mode |

## 8. Recipes

**Add a new drone (droneN):**
1. Flash Pi OS Lite 64-bit with Pi Imager: hostname `droneN`, user `swarm_user`, your SSH key, Wi-Fi. Use the same
   sudo password as the vault.
2. Flash its ESP32 once over USB (see [INSTALL.md](INSTALL.md)), then wire it to the Pi.
3. Add `droneN: { ansible_host: droneN.local }` to `inventory/hosts.yml`, and create
   `inventory/host_vars/droneN.yml` with `drone_id: DRONE_N`.
4. Run `make ping HOST=droneN`, then `make setup HOST=droneN` twice (the second must be `changed=0`), then
   `make verify HOST=droneN`.

**Bench drone: keep the services stopped.** In `host_vars/droneN.yml`, set `services_autostart: false`, then run
`make services HOST=droneN`.

**Try a faster I2C bus.** Set `i2c_baudrate: 1000000` (for one drone: in `host_vars`), then
`make setup HOST=drone1 EXTRA='--tags i2c'` (one reboot), then test `swarm-run tof_read.py --all`.

**Compare USB drivers (FC unplugged or propellers off).** `make setup HOST=drone1 EXTRA='-e fc_usb_host_driver=dwc_otg'`.
To go back: `make setup HOST=drone1`. Each switch is one reboot.

**Reflash the ESP32 with the same firmware.** `make flash HOST=drone1 FORCE=1`.

**Add a service.** Add an item to `swarm_services` (§6.8), then `make deploy HOST=drone1 && make services HOST=drone1`.

**Change the sudo password of the drones.** Change it on every Pi (`passwd`), then run `make vault-edit`.

**Change an FC parameter (FC disarmed).** Add it to a set in `fc_params.yml`, or to `fc_params_host` in
`host_vars` for one drone, then `make setup HOST=drone1 EXTRA='--tags fc_params'`. Read the warnings: a parameter that
needs an FC reboot takes effect only after you reboot the FC yourself.

**Change the indoor limits.** Change `fc_max_speed_mps` / `fc_max_alt_m` in `group_vars`, then `make setup HOST=drone1`.
Both the FC parameters and `swarm-fc` follow.

**Switch the control mode.** For one run: `make services HOST=drone1 CONTROL=follower`. Without Ansible:
`swarm-control follower` on the drone. Lasting: `fc_control_mode` in `host_vars`.

**Change the Wi-Fi guard mode (after M7).** `make services HOST=drone1 WIFI_GUARD=monitor` for one run. For a
lasting change, put `wifi_guard_mode` in `host_vars`.

## 9. Rules

- Configure on the laptop. Commit inventory changes; never commit `vault.yml` or `firmware/esp32/*`.
- Quote values that YAML would misread: `"off"` (else boolean false), USB ids such as `"5741"` (else a number; an id like
  `0483` would lose its leading zero), I2C addresses such as `"0x70"` (else the number 112).
- Wiring settings (`esp32_en_gpio`, `esp32_boot_gpio`, `ground_mode_gpio`) must match the GPIO map in spec §1.2 and the
  real wiring.
- After any change: `make check` first, then `make setup` (or the narrower target), then `make verify`.
