# N4: `swarm-tof` real service (Track E)

Architect task plan, 2026-12-04. Binding: [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 (N4),
[swarm_bus.md](../../contracts/swarm_bus.md) §2, §3, §5, **§5.1 (sensor pose, new)**, §6, §7. Builds on E0
([E0_bus_command_channel.md](E0_bus_command_channel.md)). Track context: [Track_E_ToF_Comm_API.md](Track_E_ToF_Comm_API.md).

**User decisions (2026-12-04):**
- Every sensor is described by its **pose**: position `[forward, right, up]` from one reference point, the axis
  direction (yaw, pitch) and the roll about the axis. Plus its resolution, rate, field of view and maximum range.
- **All of it is runtime configuration on the Pi.** It is editable on a working drone without a redeploy. No per-channel
  constants in code.
- Not now: `ignore_zones`, `offset_mm`.
- The sensors are loose on wires today. The poses are placeholders (below) until they are mounted. Hardware faults
  (channel 5, the 0–7 mm readings on channels 0 and 1) are out of scope.
- One reboot of drone1 for the I2C speed test is allowed, under the coordination rules
  ([00_COORDINATION.md](../parallel/00_COORDINATION.md) §3: the lock, the board, and no power-cycles).

## 0. Scope change (user, 2026-12-05)
**N4 = a configurable `swarm-tof` service with green tests.** The sensors are loose on wires, with no fixed direction,
so the physical calibration waits until they are mounted on the drone:
- **Deferred:**
  - the hand test (§5.8);
  - the flat-wall test;
  - the zone order and the distance meaning (§3.2).
  `geometry.py` keeps its current assumptions, marked **unverified**. They are calibrated later through the
  configuration, without code changes where possible.
- **Kept:**
  - the configuration (§2);
  - the service behaviour (§3);
  - the unit tests (§4);
  - the setup pair `changed=0`, the runtime reconfiguration, `kill -9`, and `make verify` 0 FAIL (CLAUDE.md rules).
- **The rates table** (§5.4) was already measured on 2026-12-05 and is kept as information. `i2c_baudrate` stays at
  400 kHz; there's no decision now.

## 1. Scope and ownership

| File | Change |
|---|---|
| `app/swarm/tof/` (package; replaces `tof.py`) | `__main__.py` (`python -m swarm.tof` keeps working), `config.py`, `geometry.py`, `sensors.py`, `service.py` |
| `app/swarm/tofstatus.py` | Reuse or move into the package; keep the scripts that import it working |
| `app/swarm/bus.py` | E0 follow-up (§6 item 1) |
| `app/scripts/tof_config.py` (new) | `swarm-run tof_config.py [--file F]`: validate and print the effective config, exit 1 when invalid |
| `app/scripts/tof_watch.py` (new) | A bus subscriber that prints sectors, up/down and health once per second (for the hand test) |
| `app/scripts/tof_read.py`, `tof_web.py` | Keep them working with direct hardware (they refuse while `swarm-tof` runs). `tof_web.py` as a bus subscriber only if cheap |
| **`roles/tof/` (new, granted to Track E)** | Renders `/etc/swarm/tof.yaml` from the inventory, restarts `swarm-tof` on change, `tasks/verify.yml` |
| Shared, in `# track E: N4` blocks | `inventory/group_vars/drones/main.yml` (`features.tof`, `tof_*`), `site.yml` (role hook after `app_deploy`, before `services`), `roles/verify/defaults/main.yml` (`verify_roles` row, Track E owns it) |
| Tests | `tests/test_tof_*.py` |

`features.tof` starts as `false` and goes to `true` once the role is verified on drone1
([ADDING_A_ROLE.md](../../ADDING_A_ROLE.md) §2). Don't touch `roles/services/` (Track D). The `swarm-tof` unit already exists, with `devices: [i2c1]`. The new role
only renders the config file and restarts the unit with `ansible.builtin.systemd_service` when the file changes (and the
unit exists).

## 2. Configuration

**Inventory** (`group_vars/drones/main.yml`, overridable per drone in `host_vars/droneN.yml`):

```yaml
# track E: N4
tof_config_path: "{{ swarm_etc }}/tof.yaml"
tof_defaults:                # applied to every sensor unless the sensor sets its own value
  res: 4                     # 4 (4x4) or 8 (8x8)
  hz: 15                     # ranging frequency; the driver limits are 60 Hz at 4x4 and 15 Hz at 8x8
  fov_deg: [60, 60]          # [horizontal, vertical]; VL53L7CX datasheet: 60 x 60 per side (90 diagonal)
  max_range_m: 4.0           # user value; the VL53L7CX datasheet says 3.5 m. Configurable
tof_obstacle_band_m: 0.5     # height band for horizontal sectors (contract §5.1)
tof_obstacles_hz: 10
tof_retry_s: 30              # probe interval for a missing sensor
tof_sensors:                 # PLACEHOLDER poses: loose sensors, not yet mounted (user 2026-12-04)
  - { name: front,  channel: 0, enabled: true,  pos_m: [0.05, 0.0, 0.0],  yaw_deg: 0,   pitch_deg: 0,   roll_deg: 0 }
  - { name: right,  channel: 1, enabled: true,  pos_m: [0.0, 0.05, 0.0],  yaw_deg: 90,  pitch_deg: 0,   roll_deg: 0 }
  - { name: rear,   channel: 2, enabled: true,  pos_m: [-0.05, 0.0, 0.0], yaw_deg: 180, pitch_deg: 0,   roll_deg: 0 }
  - { name: left,   channel: 3, enabled: true,  pos_m: [0.0, -0.05, 0.0], yaw_deg: -90, pitch_deg: 0,   roll_deg: 0 }
  - { name: top,    channel: 4, enabled: true,  pos_m: [0.0, 0.0, 0.03],  yaw_deg: 0,   pitch_deg: 90,  roll_deg: 0 }
  - { name: bottom, channel: 5, enabled: false, pos_m: [0.0, 0.0, -0.03], yaw_deg: 0,   pitch_deg: -90, roll_deg: 0 }  # ch5 not working
```

**On the Pi:** `/etc/swarm/tof.yaml` (mode 0644, owner root, readable by the service user). It holds `version: 1`, the
merged effective values per sensor, a header comment saying "edit, then `sudo systemctl restart swarm-tof`; the next
Ansible run restores the inventory values; put permanent changes in host_vars", and the mux address and I2C bus from
the existing `i2c_*` vars.
- The service reads it **at start**. A `SIGHUP` reload is optional and not required.
- **The rule for a bad config:**
  - the service does not crash-loop;
  - it logs the problem once, publishes `tof.service` `state: "error"` with the reason in `detail`, keeps answering
    commands, and reads no sensors;
  - `tof_config.py` shows the same validation.
- **Validation:**
  - `res` must be in {4, 8};
  - `hz` must be 1..60 for 4×4 and 1..15 for 8×8;
  - channels must be unique, 0..7;
  - angles must be finite, and `fov_deg` must be two values in 1..180;
  - `max_range_m` must be > 0;
  - unknown keys → error. A typo must not be silently ignored.

## 3. Service behaviour
1. **Main-thread rule:** every VL53L5CX init and read runs in the main thread (a known segfault otherwise). One loop
   does these things, in order:
   - read every sensor whose data is ready, then publish `tof.frame`;
   - publish `tof.obstacles` at `tof_obstacles_hz`;
   - publish `tof.health` and `tof.service` at 1 Hz;
   - `CommandServer.poll(0)`.
2. **Geometry (`swarm.tof.geometry`, pure, no hardware imports; the API reuses it in N8):**
   - compute the zone direction unit vectors per (res, fov, roll) once, then rotate them by yaw/pitch;
   - point = `pos_m + d · direction`.
   - Find out from a flat-wall test whether the sensor's distance is radial or perpendicular, and handle it in one
     place. Document the result in the module.
   - Find out the zone order (rows, columns and any mirroring of the ST grid) with a hand test, and document it.
     `roll_deg: 0` means the grid as the code defines it.
3. **Obstacles:** these follow contract §5.1. Valid zones are status 5, 6 and 9 (document the filter). A sector is
   `valid=false` when the sensor isn't `ok` or has no valid zone in the band. `up_min_m`/`down_min_m` come from the
   sensors with `|pitch|` > 45.
4. **Missing sensors:**
   - At start, and every `tof_retry_s` while a sensor is missing, first do a **cheap probe**: select the mux channel and
     check that `0x29` ACKs. Only then do the full init with the firmware upload. A dead channel must never stall the
     loop for a firmware upload.
   - A sensor that stops answering → `error`, then `missing` after the retry probe fails.
   - No data for 3 periods → `stale`.
   - The other sensors keep running.
   - Report in the review how long one init blocks the loop. During that time the other sectors may go stale for 0.5 s.
5. `tof.service`: `ok` when every enabled sensor is `ok`; `degraded` when one or more are missing, stale or in error;
   `error` for a bad config or no I2C bus.
6. **The rate measurement** (report the numbers before changing any default):
   - the per-sensor `rate_hz` and the loop time, for 5 sensors at 400 kHz × {4×4, 8×8};
   - then set `i2c_baudrate: 1000000` (the shared `i2c` role and a config.txt change, so one reboot, under the lock;
     post on the board before and after);
   - the same two measurements again.
   - Leave the inventory at the value I approve after the numbers. Don't commit the 1 MHz value until then.

## 4. Unit tests (laptop)
- **Config:** defaults merge, every validation error, unknown keys rejected, and disabled sensors keep their index.
- **Geometry:**
  - the front sensor's centre zones point to +forward and the right sensor's to +right;
  - top → up, bottom → down;
  - `roll_deg` 90 rotates the grid;
  - `pos_m` offsets add up;
  - the horizontal-distance and band filter.
- **Obstacles:** built from synthetic frames. That includes invalid statuses, a sensor in `error` (`valid=false`), and
  `up_min_m`/`down_min_m`.
- **Service loop with a fake sensor driver** (no `vl53l5cx_ctypes` on the laptop):
  - a sensor missing at start, then appearing on a retry probe;
  - a sensor failing in the middle of a run (`error`, then `missing`);
  - a bad config gives `state: "error"`, no crash, and `ping` still answers;
  - `snapshot` has no `tof.frame`.
- `roles/tof` is covered by `make lint`. The rendered YAML round-trips through the same validator in a test.

## 5. Acceptance on drone1 (one lock call per step group; `ANSIBLE_SSH_CONTROL_PATH_DIR=~/.ansible/cp-E`)
1. `make setup HOST=drone1` twice. The second run shows **`changed=0`**.
2. `swarm-run tof_config.py` → valid; it lists 6 sensors, with `bottom` disabled.
3. The health of the 5 enabled sensors (`tof_watch.py` or `bus_cmd.py tof snapshot`), with the rate per sensor.
4. **Rates table** (§3.6): 400 kHz and 1 MHz × 4×4 and 8×8, with all 5 sensors. Add one flat-wall distance sample per
   sensor.
5. **Runtime reconfiguration without Ansible:**
   - edit `/etc/swarm/tof.yaml` on the Pi with Ansible ad hoc `-b` (for example set `enabled: true` for `bottom`), then
     restart `swarm-tof`;
   - `bottom` shows `missing`, the other 5 stay `ok`, there is no crash, and `tof.service` is `degraded`. This doubles
     as the "unplugged sensor" test, with no hardware touched;
   - then `make setup` restores the inventory file (`changed`, expected), and a second run shows `changed=0`.
6. `kill -9` of `swarm-tof` → restarted, and the health returns.
7. `make verify HOST=drone1`: 0 FAIL. The new rows:
   - `tof.yaml` present and valid;
   - `swarm-tof` active;
   - `tof.service` state `ok` or `degraded` → PASS or WARN;
   - `error` → FAIL.
8. **DEFERRED until the sensors are mounted (§0).** Hand test: with `tof_watch.py` running, a hand in
   front of each enabled sensor changes that sector's `min_m`, or `up_min_m` for `top`. The developer can't do it alone.
   Post `Q: hand test` on the board when everything else is green.
9. `make lint` and `make test` clean, commit, rebase, then lint and test again, then `READY`.

## 6. Carried over from the E0 review
1. **should-fix:** `CommandServer` must not send error codes that aren't in the contract. Map an unknown `CommandError`
   code to `internal`, and log it. Test the client's base-`CommandError` path with a raw ROUTER fake instead.

## 7. Open questions for the user (don't block the start)
- **Q1, the field of view: answered.** The user says the sensors are **VL53L7CX**, so `fov_deg: [60, 60]` per side (90°
  diagonal per the ST datasheet). If the pre-answer default `[61, 61]` is in the code, change it to `[60, 60]`. Report
  whether `vl53l5cx_ctypes` identifies the part as L5CX or L7CX: the device id or revision reads differ.

## 8. Review checklist (architect)
- No sensor constants in code. Every value comes from `tof.yaml`, and a bad config never crash-loops.
- All hardware work runs in the main thread, and the cheap probe comes before any firmware upload.
- The geometry module is pure, unit-tested, and documents the zone order and the distance meaning.
- The payloads match contract §5 and §5.1 exactly, and `snapshot` has no frames.
- The role: FQCN, an idempotent template, the restart only on change, `verify.yml` never fails, and a `verify_roles`
  row.
- The setup pair shows `changed=0`, verify 0 FAIL, the rates table is in the review, and the i2c baud change waits for
  approval.
