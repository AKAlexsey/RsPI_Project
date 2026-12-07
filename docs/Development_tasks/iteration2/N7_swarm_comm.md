# N7: `swarm-comm` real service, UART v2 (Track E)

Architect task plan, 2026-12-05 (user go-ahead after Track F `FW READY edad59c`). Binding:
- [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N7;
- [swarm_bus.md](../../contracts/swarm_bus.md) §2, §6, §7, **§8, §8.1** (now with `esp32.rx.to`), §10;
- [esp32_uart_protocol.md](../../contracts/esp32_uart_protocol.md) v1 §2–§5 and **v2 §8–§11**, including the `2c422da`
  amendment (peers in numbered parts, `rx.to`);
- [PORTS_AND_IDS.md](../../architecture/PORTS_AND_IDS.md);
- Track context: [Track_E_ToF_Comm_API.md](Track_E_ToF_Comm_API.md) and [HANDOVER_Track_E.md](HANDOVER_Track_E.md).

**Inputs:**
- **The firmware release:** `swarm-coord/firmware/esp32/` = `edad59c` (`VERSION`, `SHA256SUMS` OK).
- **The laptop peer board (user, 2026-12-06): board B** at by-path `pci-0000:00:14.0-usb-0:2:1.0-port0` (`ttyUSB0`),
  MAC 8C:94:DF:8F:48:24. The architect read it on 2026-12-06: `edad59c`, `proto` 2, `caps` `["ota","mesh"]`, id
  `SMOKE_TEST`. The laptop board isn't plugged in. Always open the board by its MAC or by-path, and check the MAC first.
- **UART change since this plan:** `2e3de44` makes `tx_power_dbm` report the effective value, quantised by the driver.
  Publish it as received.
- **The bus input for the state broadcast:** `swarm-fc` (D3, merged) publishes `fc.status`, `fc.lidar_altitude` and
  `fc.battery`. No other track blocks N7.

## 1. Scope and ownership
| File | Change |
|---|---|
| `app/swarm/comm/` (package; replaces `comm.py`) | `__main__.py` (`python -m swarm.comm` keeps working), `settings.py`, `uart.py` (v2 client on top of `swarm.esp32.link`/`protocol`), `state.py` (drone state v1 from `fc.*`, pure), `service.py` (the loop, topics, commands) |
| Bus namespace | **`esp32`** (`esp32.sock`, `esp32.cmd.sock`). The stub's `comm.*` goes away |
| `roles/esp32/` | Knobs (`esp32_mesh_*`: channel, TX power, `state_hz`, `state_max_age_ms`, `peer_timeout_ms`, `announce_ms`) rendered into `/etc/swarm/esp32.env` (the existing file) or a new `comm` env file loaded by the unit. Add a verify row: `esp32.service` state `ok` → PASS, `degraded` → WARN, `error` or no answer → FAIL |
| Shared, small `# track E: N7` blocks | `roles/app_deploy/defaults/main.yml` (`swarm/comm.py` → `swarm/comm/__init__.py`, as in N4); `inventory/group_vars/drones/main.yml` (mesh knobs, if they don't fit role defaults) |
| `tests/fake_esp32.py` | Extend with v2 §8, per UART §11: two fake peers, `rx` with `to`, `peer_state`, `peer` `lost`/`joined`, `sent` failures, `uart_drops`, `peers` in numbered parts including a lost part, `busy` during an OTA, a reset (unsolicited `hello`) |
| `app/scripts/esp32_mesh_peer.py` (new, laptop) | A mesh peer tool for a laptop board: `--port <by-path> [--set-id LAPTOP_A]`, prints `rx`/`peer_state`/`peer`/`status`, `--send TO JSON`, `--state JSON` (sends `set_state` at 5 Hz). pyserial only, using `swarm.esp32.protocol` |
| Tests | `tests/test_comm_*.py` |

Don't touch Track D files (`app/swarm/fc*`, `roles/services`, `roles/fc_*`). The unit `swarm-comm` already has
`devices: [esp32_uart]`, so `esp32ctl flash` stops it.

## 2. Service behaviour
1. **The port:**
   - `swarm-comm` owns `/dev/serial0` at 115200 and runs one main loop (serial read with a short timeout, then
     `CommandServer.poll(0)`, then the fc subscriber poll, then timers);
   - on a port error, reopen with backoff (1 s up to 10 s). The service never crash-loops.
2. **Start-up and every ESP32 reset** (an unsolicited `hello`, or the link silent for over 10 s, then `info`):
   - read `info` and publish `esp32.link` (`connected`, `proto`, `fw`, `id`, `mac`, `caps`, `uptime_s`);
   - send `mesh_config` with the configured knobs. Check that `peer_timeout_ms` ≥ 2 × `announce_ms` before sending;
   - `proto` 1, or no `"mesh"` in `caps`: `esp32.service` `degraded` ("firmware without mesh"), and the mesh commands
     answer `device_unavailable` (UART §11);
   - an empty `id`, or an `id` other than `DRONE_ID` from `drone.env`: `degraded` with the reason in `detail`.
     **swarm-comm never writes the id;** that's `esp32ctl set-id` or the role.
3. **Topics** (bus §8; payloads exactly per contract, with units converted):
   - `rssi` → `rssi_dbm`;
   - `last_seen_ms` → `last_seen_s`;
   - `uptime_ms` → `uptime_s`;
   - `esp32.peers`: send the UART `peers` request every 1 s; publish on change and at 1 Hz;
   - **peer parts:** collect `part` 1..N by `rid`. A missing, duplicate or out-of-range part means the reply is dropped
     and asked for again at the next tick (UART §8.1a);
   - `esp32.rx` comes with `to`;
   - `esp32.peer_state` is published as received;
   - `esp32.status` comes from the 5 s `status` event;
   - `esp32.tx` comes from each `sent`;
   - `esp32.service` at 1 Hz.
4. **Commands:**
   - **`send`:**
     - validate `to` and `data` (an object, ≤ 180 bytes as compact UTF-8 JSON with `ensure_ascii=False`, the same rule
       as `swarm.api`);
     - write UART `send` with a `rid`, then reply **DEFERRED** with `{"seq": S}` when the `sent` line for that `rid`
       arrives, and publish `esp32.tx` (`seq`, `to`, `ok`, `reason`). That's ≤ 200 ms normally (contract §6);
     - no `sent` within 1 s → `device_unavailable`. `busy` (an OTA) → `device_unavailable` with "busy";
     - UART `too_big` → `bad_arg`;
     - **no retry inside swarm-comm.** A `queue_full` is reported in `esp32.tx`; the program decides;
   - `peers`: the latest complete table;
   - the common commands come from E0.
5. **The drone state broadcast** (bus §8.1):
   - subscribe to `fc.status`, `fc.lidar_altitude` and `fc.battery`;
   - every 200 ms (`state_hz` 5), build state v1 (`sv`, `id`, `fc`, `armed`, `mode`, `guided`, `alt_m`, `bat_pct`) and
     send `set_state`;
   - fc data stale (contract §2 rules) or `swarm-fc` down → `fc: false`, and the other fc fields `null`;
   - `alt_m` only if `valid`, rounded to 0.01;
   - check the size against 180 B;
   - no `set_state` while the link is down or the firmware has no mesh.
   - `state.py` is pure and unit-tested.
6. **Unexpected lines:**
   - ignore lines it doesn't know, and log them once with a rate limit;
   - a `peer_state` line can arrive between `ota_begin` and `ota_ready` (Track F note); ignore it;
   - a `dup_id` error event → `esp32.service` `degraded`, with the detail.
7. **`esp32.service`:**
   - `ok` = link up, `proto` 2 with mesh, and `id` == `DRONE_ID`;
   - `degraded` = no ESP32 answer, no mesh, an id mismatch, or `dup_id`;
   - `error` = the port can't be opened.

## 3. Unit tests (laptop, against the extended `fake_esp32`)
- The start-up sequence and `mesh_config`.
- Every topic payload, with the unit conversions.
- `peers` reassembly (normal, a lost part, a duplicate part).
- `send` → the DEFERRED reply plus `esp32.tx`; failure codes; a too-big message.
- The state v1 builder: fresh fc, stale fc, fc down, invalid lidar.
- The `set_state` cadence.
- A reset (an unsolicited `hello`) → reconfigured; the port disappearing and coming back.
- `proto` 1 → `degraded`.
- An id mismatch → `degraded`.
- Ignoring the stray `peer_state` around an OTA.
- `drone.esp32` (N8b) against the real service code: an end-to-end test with the fake ESP32 behind `swarm-comm`.

## 4. Acceptance on drone1 (under the lock, `ANSIBLE_SSH_CONTROL_PATH_DIR=~/.ansible/cp-E`)
0. Copy `swarm-coord/firmware/esp32/{firmware.bin,firmware-merged.bin,VERSION,SHA256SUMS}` into **this worktree's**
   `firmware/esp32/` (gitignored). Run `sha256sum -c`, and check `VERSION` = `edad59c`.
1. `make setup HOST=drone1` twice. The second run shows `changed=0`.
2. `make flash HOST=drone1`:
   - `esp32ctl` stops the real `swarm-comm`, flashes `edad59c`, and starts it again;
   - `esp32ctl info` shows `edad59c`, `proto` 2, `id` `DRONE_1`;
   - `esp32.service` returns to `ok`.
3. **The laptop board B** (`esp32_mesh_peer.py --port /dev/serial/by-path/pci-0000:00:14.0-usb-0:2:1.0-port0 --set-id LAPTOP_A`, then
   `--state '{"sv":1,"id":"LAPTOP_A"}'`):
   - drone1's `esp32.peers` lists `LAPTOP_A`, `active`. The laptop board lists `DRONE_1`;
   - **laptop → drone:** the laptop board sends `{"hello":"from laptop"}` to `DRONE_1`. It appears on drone1's `esp32.rx` with
     `to` `DRONE_1` (seen through `swarm-run api_read.py` or a bus subscriber). Then a broadcast, which arrives with
     `to` `*`;
   - **drone → laptop:** `swarm-run bus_cmd.py esp32 send '{"to":"LAPTOP_A","data":{"hello":"from drone1"}}'` → `seq`,
     `esp32.tx` `ok:true`, and the laptop board prints the `rx`;
   - **state broadcast:** the laptop board prints `peer_state` from `DRONE_1` at about 5 Hz, with `fc`/`armed`/`mode` from
     `swarm-fc` (FC disarmed). Drone1 shows the `peer_state` of `LAPTOP_A`;
   - **`drone.esp32` on hardware** (the N8b check): `api_read.py` shows the link, the peers with `state_v1`, and the
     status.
4. **ESP32 reset while `swarm-comm` runs:**
   - pulse EN (GPIO23) without stopping the service, for example a `gpioset`/libgpiod pulse through Ansible ad hoc
     `-b`. `esp32ctl reset --wait-hello` opens the port, so it is refused while the service runs. *(Correction 2026-12-07: a plain `esp32ctl reset` only pulses EN and works while the service runs; that is what the acceptance used.)*;
   - the service logs the reset, reconfigures, and `esp32.link`/`peers` come back;
   - no crash: `NRestarts` doesn't change.
5. `kill -9 swarm-comm` → restarted. On the laptop board, the `peer_state` from `DRONE_1` stops while the service is down, and
   no state older than `state_max_age_ms` is shown as fresh. Then it resumes.
6. `make verify HOST=drone1` → 0 FAIL.
7. **Safety:** no FC writes, no arming, no reboot of drone1. Only the laptop board identified above is used.

## 5. Finish
`make lint` 0 and `make test` green. Commit (conventional, the Sonnet trailer), rebase, lint and test again, then
`READY: track/E <sha> (N7)` on the board. Report the PLAY RECAP lines, the flash output, the laptop/drone message logs,
the reset and kill outputs, the verify summary, and the deviations.

## 6. Review checklist (architect)
- Payloads exactly per bus §8 and units converted. `rx.to` present. Peer parts reassembled with the §8.1a rules.
- `send` uses a DEFERRED reply, never blocks the loop, does no retries, and its 180 B rule matches the API.
- State v1: stale fc → `fc:false` and nulls; ≤ 180 B; 5 Hz; never sent without mesh or an id.
- A reset and a port loss are handled without a crash. The id is never written by the service. `esp32ctl flash` still
  works.
- Role: idempotent, a verify row, the knobs in defaults/inventory, nothing hard-coded.
