# Track E handover (ToF, ESP32 link, API)

## Update 2026-12-09: E3 DONE and merged (`RON_GEHECNC` `372ca0c`, not pushed)
- track/E rebased onto `bdb69c8` (docs-only moves; code identical to the reviewed `19cd0e5`). make test 2077 passed /
  2 skipped, lint 0. Fast-forward merge with the user's OK.
- Phase 2 rerun (2026-12-08) passed steps 2–4, 6, 7; step 5 passed on a power-on (2026-12-09). Details: the status
  note at the top of [N12_esp32_devkitc_antenna.md](N12_esp32_devkitc_antenna.md).
- Board naming final: **U1 = drone1** (`…C4:BC`, `DRONE_1`), **U2 = laptop** (`…C0:C4`, `SMOKE_U2`). This supersedes the
  2026-12-08 17:10 note below.
- drone1 now: Pi app = E3 code; ESP32 runs Track G's `80224d1` (Track G owes the restore of `edad59c`).
  `inventory/collected/drone1.yml` in the main tree has an uncommitted `esp32_fw: 80224d1` written by Track G's flash;
  left as is.
- Known issues from E3 are in README "Known Issues" (6 rows).
- **Track E is complete for now** (E0, N4, N7, N8a/b, U5, E3). The `drone.fc.control()` check on drone1 was already
  done in D4 (`fc_cmd_check.py` step 10). Next Track E work: **U6** (end to end with real ranges) after Track G's U4
  `FW READY`, and the N11 end-to-end check. Small items stay in README "Known Issues" (user rule 2026-12-08).

## Update 2026-12-08 17:10: E3 (N12, bootloader flash method) — superseded, see 2026-12-09
- **Phase 1** (laptop): DONE and approved. track/E `753bc61`, rebased on RON_GEHECNC (includes D4), plus `7deaa21` (host_vars
  drone1 `esp32_flash_method: bootloader`). Dev full run 2077 passed / 2 skipped, lint 0. **Not merged** (merge after phase 2).
- **H2** done by the user. drone1's ESP32 is a DevKitC-32U, most likely **U2** (90:15:06:94:C0:C4). The laptop board at
  usb-0:2 is **U1** (90:15:06:94:C4:BC, id SMOKE_U1), the reverse of N12 §1 naming; record it that way.
- **Phase 2 STOPPED at step 2: the drone ESP32 is silent.**
  - Results:
    - 0 bytes after an EN reset at 115200 and 74880;
    - no ROM response to `esptool chip-id`;
    - swarm-comm: "no answer to `info`".
  - Pi side is correct: GPIO14/15 TXD0/RXD0, `serial0` → `ttyAMA0`, no console; GPIO23/24 released, high.
  - The user swapped TX/RX (with power on) with no change.
  - **Cause is physical:** power LED, GND, TX/RX pins (DevKitC TX/RX, not TX2/RX2), loose jumpers.
  - Logs: `swarm-coord/handover/E3_20261208/` (INDEX.txt, 02_setup1.log, diag1_*, diag2_*).
- **Drone state:** the new app and `esp32.env` are deployed (setup `changed=3`, failed at the flash task). `flashed.sha256`
  is unchanged. swarm-comm/fc/tof are active; esp32.service is `degraded` (no answer). No flash happened, no reboot, no FC
  writes.
- **Resume:**
  1. After the user fixes the wiring (drone off), a 2-min read-only UART check: the swarm-comm snapshot, or the diag2
     procedure.
  2. Then rerun phase 2 steps 2–7 (the developer prompt pattern is in this session's history and N12 §4).
  3. Then step 5 (Pi reboot by the user), review, merge with the user's OK.
- Known-issue candidates for README at merge:
  - a first `make setup` with a silent ESP32 fails the play at the flash task;
  - the id NOTICE right after boot;
  - the bootloader NOTICE when `info` answers.

## Update 2026-12-07 (later): U5 DONE and merged (`7fe35c1`)
- **Pi side of UWB.** Plan [U5_uwb_pi_side.md](U5_uwb_pi_side.md).
  - `swarm-comm` sends `uwb_config` only to firmware with the `"uwb"` cap, including the late-cap path.
  - It publishes `esp32.ranges` and adds `status.uwb`.
  - API: `drone.esp32.ranges`/`on_range`/`uwb`; `swarm-run uwb_ranges.py`.
  - `esp32_uwb_*` knobs with asserts; three verify rows, WARN unless `esp32_uwb_require`.
- **Drone1 with `edad59c`, no module:** setup 2nd run `changed=0`; verify 118 PASS / 3 WARN (UWB) / 0 FAIL; no UWB
  traffic or log lines. Logs: `swarm-coord/handover/U5_20261207_161750/`. Merged tree: 1742 passed, 2 skipped.
- **Accepted deviation:** `esp32.status` omits `uwb` (rather than `null`) on old firmware.
- **Known nit:** a `uwb_config` reply that arrives after "not answered" is ignored until the next reinit.
- **U6 waits for:** UH soldering, Track G U4 (FW READY with caps uwb), and the user's module choice for drone1. At U6,
  set `esp32_uwb_ant_delay` in `host_vars/drone1.yml` from calibration.
- **N11 docs DONE (2026-12-07):**
  - [docs/api/SWARM_API.md](../../api/SWARM_API.md) (new);
  - CONFIGURATION §6.3.1 mesh, §6.3.2 UWB and §6.4 ToF;
  - DIAGNOSTICS §6.1 tools and §9 symptoms;
  - PORTS_AND_IDS command sockets;
  - UART §8.2 `time_offset_ms`/`uwb` and the v2.1 note;
  - the `esp32ctl reset` correction;
  - README Known Issues (3 minor items).

  The rest of N11, the end-to-end check on drone1, waits for the mounted sensors, D4 and U6.
- **Next without the user:** nothing required. Optionally `tof_web.py` as a bus subscriber.

## Update 2026-12-07: E1 DONE and merged (`823045e`)
- `app_deploy` uses `--omit-dir-times`. Proven red/green on drone1: a new `__pycache__` no longer makes the next deploy
  `changed`. That closes open item 1 below.
- `drone.fc` reads work against the real `swarm-fc`: status, attitude, battery and gps are fresh. This FC sends no
  local_position, lidar or flow (no Matek yet). The new read example is `api_fc_check.py`. That closes the read half of
  open item 3; the writes still wait for D4.
- **E2 DONE and merged (`ab34203`, 2026-12-07):** `drone.fc.events` is seeded from the snapshot (`from_snapshot=True`, no
  callbacks, deduplicated). Two flaky tests are fixed at the root (the `settle()` race and the mesh-peer drain race).
  The merged tree passes 1630 tests, 2 skipped.
- **Next without the user:** U5 laptop part (UWB Pi side, [uwb_ranging.md](../../contracts/uwb_ranging.md) §6/§7),
  and the N11 docs (architect).

## Current state (2026-12-06 evening): N7 DONE and merged (`3bddee9`). Track E is idle.

E0, N4, N8a, N8b and N7 are all merged in `automate-setup`. No Track E agent is running, `drone1.lock` is free, and
laptop board B (`LAPTOP_A`, usb-0:2) is free.

**Open Track E items (each one needs the user's go-ahead):**
1. **should-fix (`app_deploy`, shared):** the first start of a new package dir creates `__pycache__/` inside it. That
   changes the directory mtime, so the next rsync (`--times`) reports `changed` and restarts the services. Fix with
   `--omit-dir-times` in `app_deploy_rsync_opts`, or with `PYTHONPYCACHEPREFIX` for the services. Evidence:
   `N7_20261206_112627/setup2.log`, and the developer's dir-ctime notes in `N7_finish_20261206_185356`.
2. **N4 calibration** once the ToF sensors are mounted: the hand test, the flat-wall test and the zone order. Also the
   `i2c_baudrate` choice (15.1 Hz per sensor at 1 MHz).
3. **The fc side of the API against Track D:** the reads with the real `swarm-fc` (D3 is merged, not yet run through
   `api_read`), and the writes after D4 (FC disarmed, `not_guided`).
4. **N11:** docs (CONFIGURATION, DIAGNOSTICS, the port registry for `*.cmd.sock`, a `swarm.api` usage page) and the
   end-to-end check.
5. **Doc nits:** UART §8.2 `status` carries `time_offset_ms`; a plain `esp32ctl reset` only pulses EN and works while
   `swarm-comm` runs.

The text below is the paused-state record (history).

## (History) N7 PAUSED by the user (2026-12-06 12:15 CET, break)

**Done so far:** E0, N4, N8a and N8b are merged in `automate-setup`. N7 is almost done but **not READY and not merged**.

| Item | State |
|---|---|
| `track/E` (worktree `/home/akalexsey/AI_Projects/swarm-wt-E`) | `0612fae` = `4866eed` (`swarm.comm` package on UART v2, namespace `esp32`; `fake_esp32` v2; `esp32_mesh_peer.py`) + `0612fae` (`roles/esp32` mesh knobs, handler, verify rows). Base `24d6fee`. **Not rebased** onto the newest `automate-setup` |
| Worktree changes | None uncommitted. Before stopping, the developer committed `6da4eba` (`inventory/collected/drone1.yml`: `esp32_fw` → `edad59c`). `track/E` head = `6da4eba` |
| Laptop tests | `make lint` 0; `make test` 1611 passed / 2 skipped (part 1, 11:19) |
| drone1 | Real `swarm-comm` deployed and running (`edad59c`, proto 2, id `DRONE_1`, ESP32 MAC 8C:94:DF:60:CD:A4). The FC is connected and disarmed. No FC writes and no reboot happened. `drone1.lock` is free |
| Laptop board B | by-path `pci-0000:00:14.0-usb-0:2:1.0-port0`, MAC 8C:94:DF:8F:48:24, firmware `edad59c`, **id `LAPTOP_A`** (NVS). The architect stopped the watch process at 12:15; nothing holds the port. Board A isn't plugged in |
| N7 developer agent | Stopped at the user's request (it was waiting for a permission prompt) |

**N7 part 2 evidence** (`swarm-coord/handover/N7_20261206_112627/`):
- **Flash:** the ESP32 reports `edad59c`, proto 2, id `DRONE_1`. `esp32.service` is `ok`. The TX power asked is 8 dBm, the
  driver applies 6 dBm, and that's published as received.
- **Mesh with board B:**
  - each side lists the other as an `active` peer (RSSI about −22 dBm);
  - laptop → drone: 2 messages appear on drone1's `esp32.rx`;
  - drone → laptop: `bus_cmd.py esp32 send` → `seq`, then `esp32.tx`;
  - board B received about 3200 `peer_state` from `DRONE_1` (about 5 Hz), with `fc:true, armed:false,
    mode:"STABILIZE", guided:false` from the real `swarm-fc`.
  - The bus rates: `esp32.peers` 1.00 Hz, `esp32.service` 0.99 Hz, `esp32.status` 0.20 Hz.
- **`drone.esp32` on hardware** (the N8b check): `api_read.py` shows the link, the peer `LAPTOP_A` with its `state_v1`, and
  the status (`tx_fail` 0, `uart_drops` 0).
- **EN reset while the service runs:** `esp32ctl reset` (EN pulsed 100 ms) → `NRestarts` 0, the service stays active and
  the link comes back.
- **`kill -9 swarm-comm`:** restarted, link up again, `ping` uptime 12.8 s.
- **`make verify`:** **116 PASS, 2 WARN, 0 FAIL.** The 2 WARNs aren't analysed yet; check them.

**What's open before READY (the next session):**
1. **Idempotency (blocker for READY):**
   - `setup1` showed `changed=9`, then `setup2` `changed=2`: `app_deploy : Sync the app and scripts` plus its restart
     handler;
   - two plain deploys right after showed `changed=0/0`, so the sync is stable now. The likely cause is local files
     touched between the two setup runs (test runs or edits), not the role;
   - **Re-run a full `make setup HOST=drone1` pair inside ONE lock call and get `changed=0`.** If it's still non-zero,
     find the root cause with rsync `--itemize-changes` (`-vv`) before changing anything.
2. Analyse the 2 verify WARNs.
3. Plain `git rebase automate-setup` (`git fetch .` is refused while
   `automate-setup` is checked out in the main tree). Then lint and test again, and post `READY: track/E <sha> (N7)`.
4. Architect review (plan §6 checklist), then the ff-merge with the user's OK.
5. Doc suggestions from part 1, for the architect:
   - UART §8.2 `status` also carries `time_offset_ms`;
   - the N7 plan says `esp32ctl reset` is refused while the service runs. That's true only with `--wait-hello`; a plain
     reset just pulses EN.

**Resume:** the architect session in the main tree. Send a short developer pass for items 1–3 with drone1 online. It
needs no board B, unless it's re-running the mesh checks; open board B only by its by-path and `--expect-mac`, and note
that opening the port resets it. Plans: [N7_swarm_comm.md](N7_swarm_comm.md); the part 1 evidence is in
`swarm-coord/handover/N7_20261206_102922/`.

**After N7, on the user's go-ahead:** the N4 calibration tests (once the sensors are mounted), the fc reads and writes
against Track D's D3/D4 on drone1, and N11 integration (docs: CONFIGURATION, DIAGNOSTICS, the port registry for
`*.cmd.sock`). The agentic configuration is in §6 below.

---

**Update 2026-12-05: N8b DONE and merged (`066c92e`, laptop only).** E0, N4, N8a and N8b are complete. Track E is **stopped**.
Next, only on the user's go-ahead:
- **N7** (`swarm-comm` real, UART v2) after Track F `FW READY`. It includes the hardware check of `drone.esp32`. Serialize
  the `send` data for UART as compact UTF-8 JSON (`ensure_ascii=False`), the same way the API measures the 180 B limit.
- **N7:** waits for Track F `FW READY`.
- **Pending Track D:** the fc reads against the real `swarm-fc` (D3) and the fc writes on drone1 (D4).

Plan: [N8a_api_core_fc_tof.md](N8a_api_core_fc_tof.md). Evidence: `swarm-coord/handover/N8a_20261205_1240/`.
N4 merged earlier (`9bed170`). §3 below is history.

Rates measured 2026-12-05, per sensor, with 5 sensors: 400 kHz: 4×4@15 9.9 Hz, 8×8 4.2 Hz, 4×4@60 9.6 Hz; 1 MHz: 4×4@15
15.1 Hz, 8×8 8.5 Hz, 4×4@60 20.6 Hz. One init stalls the loop about 2.5 s at 400 kHz (1.3 s at 1 MHz); look at it again in N5.
Deferred until the sensors are mounted: the hand test, the flat-wall test (radial or perpendicular) and the zone order.
`geometry.py` marks them as UNVERIFIED assumptions. Evidence: `swarm-coord/handover/N4_20261205_1008/`.

---

History: paused 2026-12-04 21:35 CET, resumed 2026-12-05.

Paused by the user during N4. Resume from this file. Read it from top to bottom before starting anything.
**Don't start N8 or N7 without the user's go-ahead.**

## 1. Snapshot

| Item | State |
|---|---|
| `automate-setup` | `2c422da` or later. Contains E0 (`291ef4a`), Track B (M7 stage 1, B4) and Track D (N2a) |
| `track/E` (worktree `/home/akalexsey/AI_Projects/swarm-wt-E`) | `15997a5` (E0 follow-up) on top of `291ef4a`. **N4 code uncommitted** in the worktree (§3) |
| N4 WIP backup | **Latest: `swarm-coord/handover/N4_WIP_20261205_0944/`** (§3.2); older `N4_WIP_20261204_2131/` |
| drone1 | Up, reachable, `i2c_arm_baudrate=400000` (the inventory value), `swarm-tof` active as the **E0 stub**, no `/etc/swarm/tof.yaml`. N4 never ran on the drone: no reboot, no 1 MHz test |
| `drone1.lock` | Not held by Track E |
| Board | `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`, Track E section, ends with this pause |

## 2. Done

| Milestone | Result | Evidence |
|---|---|---|
| E0: bus command channel | **Done, merged** (`291ef4a`). `swarm.bus`: `CommandServer`/`CommandClient` (ROUTER/DEALER, `IMMEDIATE`, socket reset on timeout, deferred replies, typed errors, rate-limited error logs), `Publisher.snapshot()`, `now_ms()`, `cmd_endpoint()`. The stubs publish `<ns>.service` at 1 Hz and answer `ping`/`version`/`snapshot`. Debug CLI `swarm-run bus_cmd.py <ns> <cmd> ['<json>']` | `swarm-coord/handover/E0_20261204_2052/`. Deploy pair changed=2/0, verify 94 PASS 0 FAIL, `kill -9 swarm-tof` → restarted. 426 tests pass on the merged tree. Plan: [E0_bus_command_channel.md](E0_bus_command_channel.md) |
| E0 review follow-up | `15997a5` on `track/E` (not merged; it goes with N4): the server sends only contract error codes (others become `internal`) | Unit tests in `tests/test_bus_cmd.py` |
| Bus contract §5.1 (user decision) | ToF sensor pose: `pos_m` [forward, right, up], yaw/pitch/roll, `fov_deg`, `max_range_m`. Sectors from horizontal sensors only; `up_min_m`/`down_min_m`; `band_m`; health `res`/`hz`. Additive, no version bump | [swarm_bus.md §5.1](../../contracts/swarm_bus.md) |
| N4 plan | [N4_tof_service.md](N4_tof_service.md): binding for the rest of N4 | |

## 3. N4 in progress

### 3.1 What exists (uncommitted, in `swarm-wt-E`)
- `app/swarm/tof.py` deleted (`git rm`) and replaced by the package `app/swarm/tof/`:
  - `config.py` (319 lines): `tof.yaml` loader and validator, with a `main()` for the `tof_config` CLI;
  - `geometry.py` (175): pure geometry (sensor axes, zone model, frame → points, sector and vertical minimums);
  - `sensors.py` (265): `I2CGuard`, `Vl53Handle`, `Vl53Backend`;
  - `service.py` (483): `TofService` loop and `main()`;
  - `__init__.py`, `__main__.py`.
- Tests: `tests/test_tof_config.py`, `tests/test_tof_geometry.py`, `tests/test_tof_sensors.py`, `tests/test_tof_service.py`,
  `tests/tof_fakes.py`.
- **Test state at the pause:** the developer stopped at 21:4x on the usage limit, after the first backup. Re-checked
  2026-12-05 09:44: config 67, geometry 38, sensors 24 and service 31 all **pass** (160). The hang seen at 21:31 is
  gone. Laptop code isn't reviewed yet.

### 3.2 Backup and restore
The developer may have kept working for a few minutes after the backup. Compare `git -C swarm-wt-E status` and
`git log track/E` with the backup before you restore anything.

`N4_WIP_20261205_0944/` (latest) contains:
- `base_sha.txt` (`15997a5…`);
- `git_status.txt`, `tracked.diff` (the `tof.py` deletion), `untracked_files.txt`, `untracked.tgz` (all new files);
- `wip_tests.txt`.

Restore into a clean worktree at `15997a5`:
```bash
cd /home/akalexsey/AI_Projects/swarm-wt-E
git apply --index /home/akalexsey/AI_Projects/swarm-coord/handover/N4_WIP_20261205_0944/tracked.diff
tar xzf /home/akalexsey/AI_Projects/swarm-coord/handover/N4_WIP_20261205_0944/untracked.tgz
```

### 3.3 What's left (plan §1–§5)
1. Check the service against plan §3 (the probe before init, retry, error/missing/stale, a bad config → `error` with
   no crash-loop, `snapshot` without frames). Commit the laptop part.
2. The scripts `app/scripts/tof_config.py` and `tof_watch.py`. Keep `tof_read.py`/`tof_web.py` working.
3. The role `roles/tof/` (granted to Track E):
   - template `/etc/swarm/tof.yaml`;
   - restart `swarm-tof` on change;
   - `tasks/verify.yml`;
   - a `verify_roles` row.
   Then the shared `# track E: N4` blocks in `site.yml` and `group_vars/drones/main.yml` (`features.tof`, `tof_*`,
   the placeholder poses). Keep `features.tof: false` until verified.
4. Rebase onto `automate-setup` (it moved: Track B and Track D were merged), then `make lint` and `make test`.
5. drone1, under the lock:
   - the setup pair (`changed=0`) and `tof_config.py`;
   - health and rates;
   - the **rates table**: 400 kHz and 1 MHz × 4×4 and 8×8. Two reboots, allowed by the user under the coordination
     rules. Return to 400 kHz and **don't commit a baud change**; the architect decides from the numbers;
   - flat-wall distances, the zone order and the distance meaning (radial or perpendicular);
   - the runtime-reconfig test (`bottom` enabled → `missing`, the others `ok`, then `make setup` restores it);
   - `kill -9` → restarted;
   - verify 0 FAIL.
6. **Hand test with the user** (plan §5.8; the user agreed). drone1 powered, the user holds a hand 20–30 cm in front of
   each sensor for about 3 s (front, right, rear, left, top) while `swarm-run tof_watch.py` runs. Pass = that sector's
   `min_m` (or `up_min_m`) drops, and the others don't change. No FC involvement.
7. Commit, `READY: track/E <sha> (N4)`, architect review (plan §8 checklist), ff-merge (with the user's OK).

### 3.4 N4 decisions and facts
- The sensors are **VL53L7CX** (user). `fov_deg: [60, 60]` per side (90° diagonal per the ST datasheet).
  `max_range_m: 4.0` is the user's value; the L7CX datasheet says 3.5 m. Configurable. Check whether
  `vl53l5cx_ctypes` reports the part as L5CX or L7CX.
- Config is runtime on the Pi (`/etc/swarm/tof.yaml`; edit, then `systemctl restart swarm-tof`). The next Ansible run
  restores the inventory, so permanent changes go in `host_vars`. Not now: `ignore_zones`, `offset_mm`.
- Placeholder poses (loose sensors): ch0 front, ch1 right, ch2 rear, ch3 left, ch4 top, ch5 bottom (`enabled: false`;
  the channel doesn't work). Hardware faults are out of scope (user).
- The VL53L5CX/L7CX init must run in the main thread (segfault otherwise).

## 4. Later stages (don't start without the user)

| # | Milestone | Depends on | Notes |
|---|---|---|---|
| N8 | API `swarm.api`: `Drone()` with `fc`, `tof`, `esp32` | N4 (tof), Track D N3 (fc) | Build `fc` and `tof` first (Track D's N9/N10 need them). Typed values with `.age_s`/`.stale`; `control()` lease context manager with auto-renew; typed exceptions from `swarm.bus.ERRORS`; `drone.tof.points` reuses `swarm.tof.geometry`. Unit tests against fake services; read examples on drone1; fc writes tested disarmed and refused outside `GUIDED`. Plan §4 N8, contract §10 |
| N7 | `swarm-comm` real service (UART v2), namespace `esp32` (replaces `comm`) | Track F `FW READY` (N6) | Flash with `make flash HOST=drone1`. **UART v2 was amended 2026-12-04** (`2c422da`): `peers` comes in numbered parts (`part`/`parts` on every line; drop an incomplete set), and `rx` has `to` (`*` or own id). Update `tests/fake_esp32.py`. State v1 broadcast every 200 ms (contract §8.1). Second ESP32: Track F's laptop boards A `ttyUSB0` 8C:94:DF:8F:36:08 and B `ttyUSB1` 8C:94:DF:8F:48:24 (use by-path), shared through the board; Track F owns them until `FW READY`. `esp32ctl flash` must still stop and start the service |
| N11 | Integration, verify, docs | all | Architect: CONFIGURATION.md (`tof_*`, `tof.yaml`), DIAGNOSTICS (`tof_watch.py`, `tof_config.py`), port registry (`*.cmd.sock`) |

Other open items:
- **The `i2c_baudrate` choice** comes after the rates table.
- **Doc suggestions from E0, not done yet:** contract §6 could state that `bad_request` covers a non-object `args` and
  an unsupported `v`, and that clients keep extra `error` fields in `details`.

## 5. How to resume
1. Read the Track E section of the board, `docs/STATUS_iteration2.md`, and this file.
2. Check the worktree against §3.2 and restore from the backup if needed.
3. Architect session in the main tree (`claude --agent architect`). Delegate the rest of N4 to the `developer` agent
   with a prompt that points to [N4_tof_service.md](N4_tof_service.md) and §3.3 of this file.
4. Every drone run goes under `flock -w 3600 /home/akalexsey/AI_Projects/swarm-coord/drone1.lock`, with
   `ANSIBLE_SSH_CONTROL_PATH_DIR=~/.ansible/cp-E`.

## 6. Agentic configuration (where the team setup lives)

| What | Where | Notes |
|---|---|---|
| Project rules | [CLAUDE.md](../../../CLAUDE.md) | Idempotency, hardware evidence, SSH safety, propellers off, no push |
| Architect agent | [.claude/agents/architect.md](../../../.claude/agents/architect.md) | Opus; plans, delegates, reviews, owns `docs/**`/contracts; the default agent (`"agent": "architect"` in settings) |
| Developer agent | [.claude/agents/developer.md](../../../.claude/agents/developer.md) | Sonnet, effort high; implements and runs on drone1. Skills: ansible-ops, gpio-config, python-testing, systematic-debugging, verification-before-completion |
| Project settings | [.claude/settings.json](../../../.claude/settings.json) | Allowed: `make`, `ansible*`, `yamllint`, `ssh drone1.local`, `git status/diff/log/add/commit`. Ask: `git push`, other `ssh`. **`git merge` isn't allowed: the architect's ff-merge needs the user's OK each time** |
| Skills | [.claude/skills/](../../../.claude/skills/) | ansible-ops, git-workflow-and-versioning, gpio-config, python-packaging, python-testing, requesting-code-review, systematic-debugging, verification-before-completion, wdio-testing |
| Track E prompt | [Track_E_ToF_Comm_API.md](Track_E_ToF_Comm_API.md) | Paste into a developer session; ownership, safety, how to finish |
| Iteration 2 plan (binding) | [02_Iteration2_plan.md](../02_Iteration2_plan.md) | Decisions D1–D9, milestone acceptance |
| Coordination | [00_COORDINATION.md](../parallel/00_COORDINATION.md), `swarm-coord/BOARD.md`, `swarm-coord/drone1.lock`, `swarm-coord/handover/` | Lock, board, merge flow, outage rules |
| Contracts | [swarm_bus.md](../../contracts/swarm_bus.md), [esp32_uart_protocol.md](../../contracts/esp32_uart_protocol.md), [PORTS_AND_IDS.md](../../architecture/PORTS_AND_IDS.md) | Changes only through `Q:` on the board and the architect |
| Other tracks' handovers | [HANDOVER_Track_D.md](HANDOVER_Track_D.md), [HANDOVER_Track_F.md](HANDOVER_Track_F.md) | |
