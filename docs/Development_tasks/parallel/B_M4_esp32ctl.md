# Track B: M4 Pi side, `esp32ctl` + UART OTA host + `esp32` role (prompt)

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-B && claude --agent developer`, then paste everything below the line.

---

You are the developer on **Track B** of the swarm-pi project. Your task is the **Pi side of M4**: `esp32ctl`
(method `uart_ota`), the `esp32` Ansible role and the flash playbook. The ESP32 firmware is written in parallel by
Track C in another repo. You meet at a **contract**. Follow `docs/Development_tasks/parallel/00_COORDINATION.md`
(board, drone lock, file ownership, merge flow). Your worktree is `/home/akalexsey/AI_Projects/swarm-wt-B`, branch `track/B`.

## Read first
- **`docs/contracts/esp32_uart_protocol.md` (contract v1, binding).** Implement exactly what it says. If something is
  ambiguous or wrong, post a `Q:` in your board section and carry on with other parts. Never redefine the contract yourself.
- `CLAUDE.md`. In the spec: §1.2 (GPIO23 EN, GPIO24 reserved), §1.3.2, §1.3.7, §4.8 (all of it), §4.9 (owner refusal),
  §7.1 (`devices`), §12 row M4.
- Existing code: `app/swarm/serialline.py` (`LineReader`, `parse_json_line`), `app/swarm/devices.py`
  (`require_free`, owner lookup), `app/swarm/config.py`, `app/scripts/esp32_echo_test.py`, `app/scripts/esp32_monitor.py`,
  `inventory/group_vars/drones/main.yml` (all `esp32_*` vars), `site.yml` (commented `esp32` placeholder),
  `tests/` (style).
- **Interface from Track A:** `{{ swarm_etc }}/services.yaml` = `services: [{name, devices, enabled}]`. `esp32ctl flash`
  stops every listed service whose `devices` contain `esp32_uart` before the transfer and restarts the ones that were
  running afterwards, **even on failure** (`try/finally`). A missing file means nothing to stop.

## Phase 1: laptop only (no drone, no ESP32 needed)

1. **Package `app/swarm/esp32/`**, keeping the module boundaries clean (spec §1.3.4):
   - `protocol.py`: JSON-line encode/decode (512-byte limit, ignore non-JSON lines); the frame builder;
     zlib CRC-32 (test vector `123456789` → `0xCBF43926`).
   - `ota.py`: the host state machine from contract §5:
     - baud negotiation (switch after `ota_ready`, then wait 100 ms);
     - 1 s ACK timeout, 5 retries, `ota_abort`;
     - fall back to 115200 on any exit;
     - wait for `hello` (≤ 10 s) and compare its sha;
     - `ota_confirm` (only if the sha matches; option `--no-confirm` for rollback tests);
     - progress output (%, bytes/s).
   - `gpio.py`:
     - libgpiod **v2** (`gpiod>=2.0`, already in `app/requirements.txt`): EN pulse low for 100 ms, then release.
     - Lines are driven only while a command runs and are inputs at rest.
     - The chip and the line come from config.
     - The bootloader method (GPIO24) is a stub that exits 2 with "bootloader method not implemented yet".
   - `services.py`: reads `services.yaml`; stop/start through `systemctl`.
   - `cli.py`: `esp32ctl reset | release | info | ping | set-id <ID> | mac | flash <bin> [--force] [--no-confirm] | bootloader`
     - Options: `--port`, `--baud`, `--method`, `--no-gpio` (laptop over USB: skip GPIO and the services step), `--json`.
     - Defaults come from `/etc/swarm/drone.env` (`ESP32_PORT`) and `/etc/swarm/esp32.env` (rendered by your role).
     - Clear exit codes: 0 ok, 1 device error, 2 usage, 3 refused (port owned).
     - Before opening the port, use `devices.require_free`, the same as the scripts.
2. **`tests/fake_esp32.py`**: a device-side simulator of contract v1 behind a pty (`os.openpty`), so the real pyserial
   code path is tested.
   - Modes: normal, drop one ACK, CRC NAK, seq NAK, sha mismatch at `ota_end`, no `hello` after reboot,
     `ota_ready` at 115200 (no baud switch), silent device, banner noise.
   - **Tests** (`tests/test_esp32*.py`), covering every mode:
     - a full flash, and resend on drop/NAK;
     - abort after 5 retries;
     - sha mismatch reported;
     - the services stop/start order, **including on failure**;
     - `info`/`mac` parsing;
     - the refusal while the port is owned;
     - the CLI exit codes.
   - The pytest run must stay under ~30 s.
3. **Role `roles/esp32/`** (spec §4.8.4):
   - defaults, tasks, verify, templates;
   - render `/etc/swarm/esp32.env`;
   - install the `/usr/local/bin/esp32ctl` wrapper (venv python, `-m swarm.esp32.cli`);
   - pick the artifact by method; **skip gracefully with a visible warning if the file is missing locally**;
   - copy it to `{{ swarm_state }}/esp32/`;
   - flash only if the sha differs from `flashed.sha256` **and** from the running sha (`esp32ctl info --json`), or `esp32_force_flash`;
   - record the hash;
   - read MAC + fw, write them into `/etc/swarm/drone.yaml` and fetch to `inventory/collected/<host>.yml`.
     `drone.yaml` is rendered by `roles/common/templates/drone.yaml.j2`, which already merges collected facts. Use that
     mechanism; ask on the board before you change `common`.
   - `playbooks/esp32_flash.yml` (the Makefile `flash` target expects it; `FORCE=1`, `METHOD=`).
   - `site.yml`: uncomment the `esp32` entry in place.
   - Phase 1 check: `make lint`, `make test`, `make check HOST=drone1` (read-only, no lock needed).
4. Post on the board: `esp32ctl ready for laptop use (commit <sha>)` with the exact laptop command line for Track C, e.g.
   `.venv/bin/python -m swarm.esp32.cli --port /dev/ttyUSB0 --no-gpio info`.

## Phase 2: laptop integration with Track C (when C posts a firmware build)
- Use Track C's published build (`/home/akalexsey/AI_Projects/swarm-coord/firmware/esp32/`) and the ESP32 on the
  laptop USB (Track C owns it; agree on the board who runs which test, so you don't both open `/dev/ttyUSB0`).
- Run contract §7:
  - `info`, `ping`, `set-id`;
  - flash version X → Y;
  - a corrupted image (sha mismatch) is rejected and the old fw keeps running;
  - `--no-confirm` → rollback after 30 s;
  - all of the above at 460800, and also try 921600.
- Fix your bugs. Report firmware bugs to C on the board, with the transcript.

## Phase 3: on drone1 (user rewires the ESP32 to the Pi; ask the user first)
0. **The user** fits a jumper GPIO14↔GPIO15 on the Pi and runs (you prepare the command):
   `swarm-run esp32_echo_test.py --send loopback --count 3` (under the lock).
   It must echo, which proves Pi GPIO15 survived the earlier 3.9 V. Then the jumper comes off.
1. **The user** wires the ESP32:
   - VIN ← 5 V (never 3V3), GND common;
   - ESP32 TX0 → Pi GPIO15, ESP32 RX0 ← Pi GPIO14;
   - EN ← 1 kΩ ← Pi GPIO23;
   - **USB unplugged.**
2. Under one lock, the spec §12 M4 acceptance:
   - `esp32ctl reset` → `hello` seen;
   - `make flash HOST=drone1 FORCE=1` updates it through the Pi;
   - `esp32ctl info` shows the new fw;
   - a corrupted image is rejected (sha256) and the old fw keeps running;
   - `esp32ctl mac` matches the MAC Track C recorded;
   - a second `make flash` skips;
   - the MAC is in `inventory/collected/drone1.yml`;
   - `make setup HOST=drone1` twice → `changed=0`;
   - the services stop/start around the flash is visible in the journal.

## Rules
- Spec rules, the drone lock, and only your own files (coordination §4).
- Pure-Python OTA host; don't shell out to esptool for `uart_ota`.
- No GPIO line stays driven after a command (verify with `gpioinfo` in phase 3).

## Finish
- Commit per phase:
  - `feat(esp32): esp32ctl uart_ota host + fake device tests`
  - `feat(esp32): role, flash playbook, MAC collection`
  - fixes as needed.
- Merge only after phase 3: rebase, post `READY: track/B <sha>` and evidence on the board, and report to the user.
