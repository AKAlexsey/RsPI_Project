# Iteration 2, Track E: ToF, ESP32 link, API (E0, N4, N8, N7)

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-E && claude --agent developer` (create the worktree first, see §1), then paste everything below the line.
The architect gives one milestone at a time. Check `docs/STATUS_iteration2.md` for the one that's next.

---

You are the developer on **Track E (ToF sensors, ESP32 link, API library)** of the swarm-pi project, iteration 2.

## 1. Where you work
- Worktree `/home/akalexsey/AI_Projects/swarm-wt-E`, branch `track/E`. (Iteration 2 tracks are D, E, F; A, B, C were
  iteration 1.)
- If the worktree doesn't exist yet, create it from the main tree:
  `git -C /home/akalexsey/AI_Projects/Swarm_Intelligence worktree add /home/akalexsey/AI_Projects/swarm-wt-E -b track/E automate-setup`.
- Before each milestone: `git fetch . automate-setup:automate-setup 2>/dev/null; git rebase automate-setup`.
- The untracked `inventory/group_vars/drones/vault.yml` and the `firmware/esp32/*` artifacts must be present in the
  worktree. Copy them from the main tree `/home/akalexsey/AI_Projects/Swarm_Intelligence` if they're missing.
  **Never commit, print or decrypt `vault.yml`.**
- The test drone is `drone1` (`drone1.local`, user `akalexsey`, key auth; sudo needs the vault password, so use Ansible
  for anything privileged).
- Commands: `make lint | test | setup | deploy | services | flash | verify | check` with `HOST=drone1`.

## 2. Read first (in this order)
1. `CLAUDE.md`, then `docs/Development_tasks/02_Iteration2_plan.md`. **The plan is binding.** It has the goal, the
   decisions D1–D9 and the milestone acceptance.
2. `docs/Development_tasks/parallel/00_COORDINATION.md`: the drone lock, the board, the merge flow, escalation.
3. The contracts: `docs/contracts/swarm_bus.md` (bus v1) and `docs/contracts/esp32_uart_protocol.md` (v2). Both are
   written in N1.
4. The iteration 1 spec, `docs/Development_tasks/01_Ansible_automation.md`: §1.3, §4.4, §4.8, §7, §10. Also
   `docs/ADDING_A_ROLE.md` and `docs/CONFIGURATION.md`.
5. Existing code:
   - `app/swarm/bus.py`, `runtime.py`, `devices.py`, `i2c.py`, `tofstatus.py`;
   - `app/swarm/esp32/` (link, protocol, cli);
   - `app/scripts/tof_read.py`, `tof_web.py`, `i2c_scan.py`, `esp32_*.py`;
   - `tests/fake_esp32.py`;
   - `roles/esp32/`, `roles/i2c/`, `roles/wifi_guard/`, `roles/verify/`.

## 3. Facts (2026-12-04)
- **ToF:**
  - a TCA9548A mux at `0x70` on `/dev/i2c-1` (400 kHz today);
  - VL53L5CX at `0x29` behind channels 0–4. Channel 5 is missing;
  - 5 sensors run at about 9.6 Hz each in 4×4 mode; the target is 15 Hz;
  - `vl53l5cx_ctypes` must be **initialised in the main thread** (a worker-thread init segfaults on aarch64);
  - channels 0 and 1 read 0–7 mm on half the grid (maybe lens film).
- **ESP32:**
  - DOIT DevKit V1 on `/dev/serial0` (`ttyAMA0`) at 115200, JSON lines;
  - EN on GPIO23 via `esp32ctl`;
  - firmware `a92b660` (UART protocol v1), id `DRONE_1`;
  - updates through the Pi (`make flash`, `uart_ota`);
  - `esp32ctl flash` stops the services whose `devices` contain `esp32_uart`.
- **Services:** `swarm-comm` and `swarm-tof` are stubs today (`python -m swarm.comm` / `swarm.tof`, a heartbeat every
  10 s, PUB on `ipc:///run/swarm/<name>.sock`). They run as `akalexsey` with `drone.env`.
- **The one-owner rule:**
  - `swarm-tof` owns `/dev/i2c-1`;
  - `swarm-comm` owns `/dev/serial0`;
  - the test scripts refuse to run while a service holds the device (`swarm.devices.require_free`).
- `mavlink_link.py` belongs to Track D. The iteration 1 task B4 (spec §1.3.9) was the last change there from another track.
- `roles/wifi_guard/` (M7, built in iteration 1) is yours from now on.

## 4. Files you own (plan §5)
- `app/swarm/{bus,runtime}.py`, `app/swarm/tof/` (a package replacing `tof.py`), `app/swarm/comm/` (a package replacing
  `comm.py`), `app/swarm/api/`, `app/swarm/esp32/`;
- `app/scripts/{tof_*,i2c_scan,esp32_*}.py`;
- `roles/{i2c,esp32,wifi_guard,verify}/`, `playbooks/{verify,esp32_flash}.yml`;
- your tests.

`python -m swarm.tof` and `python -m swarm.comm` must keep working (the service exec lines).

**Shared files**, in small `# track E: Nn` blocks only: `site.yml`, `inventory/group_vars/drones/main.yml` (for
example the ToF sensor list: channel and mounting yaw), `Makefile`, `app/requirements.txt`.

**Never:** `docs/**`, `README.md`, `CLAUDE.md`, the contracts, or Track D/F files. To change a contract, post a `Q:` on
the board.

## 5. Your milestones (in order; details and acceptance in the plan §4)

### E0: bus command channel
- Request/reply helpers in `swarm.bus` per the bus contract (server, client, timeouts, error replies).
- Unit tests, including a timeout and a server restart.
- **Track D's N3 waits for this. Do it first, and post READY early.**

### N4: `swarm-tof` real service
- The sensor list comes from the inventory (channel, mounting yaw).
- It publishes frames, obstacles per sector and health.
- Measure the rates at 400 kHz against 1 MHz, and 4×4 against 8×8. Report them before you change `i2c_baudrate`
  (shared, needs one reboot).
- It survives an unplugged sensor.
- `tof_web.py` may become a bus subscriber (optional, if cheap).

### N8: API library `swarm.api`
- `Drone()` with the namespaces `fc`, `tof` and `esp32`, built per the contract.
- Typed state with staleness. Sync calls with timeouts.
- **No hardware access:** only the bus and the command channel.
- Build the `fc` and `tof` namespaces first: Track D's N9/N10 need them. `esp32` follows with N7.
- Unit tests against fake services.

### N7: `swarm-comm` real service (after Track F posts `FW READY` for N6)
- Flash the new firmware with `make flash HOST=drone1`.
- UART v2 client: hello/info, peers, `rx`, status → `esp32.*` on the bus; `send`/`broadcast` through the command channel.
- **Drone state broadcast (bus contract §8.1):** build state v1 from this drone's `fc.*` topics and send it with UART
  `set_state` every 200 ms. Peers appear with their state in `esp32.peer_state` and `drone.esp32.peers`.
- An ESP32 reset is handled, and `esp32ctl flash` still works.
- **The test needs a second ESP32 on the laptop's USB,** with Track F's firmware. The user provides the board; ask
  through the architect.

## 6. Safety (binding)
- Never make drone1 unreachable over SSH. The Wi-Fi guard stays at the inventory mode `off`; `enforce` only with the user
  (M7 stage 3, iteration 1).
- **Don't arm the FC.** Your API write calls to `fc` are tested with the FC disarmed, and must be refused outside `GUIDED`.
- Never hold the ESP32 or I2C devices from a script while the services run. Use `swarm-stop` first, and `swarm-start` after.
- If drone1 becomes unreachable:
  1. Stop and release the lock.
  2. Run `getent hosts drone1.local drone1-2.local; ping -c3 drone1.local`.
  3. Post `OUTAGE` on the board and report.

  No power-cycles, no retry loops.

## 7. How to finish each milestone
1. Every drone run goes under the lock: `flock -w 3600 /home/akalexsey/AI_Projects/swarm-coord/drone1.lock …`. Use
   your own `ANSIBLE_SSH_CONTROL_PATH_DIR`. Run the setup pair under ONE lock; the second run must show `changed=0`.
2. Run `make lint && make test` clean, plus `make verify HOST=drone1` with 0 FAIL.
3. Commit in conventional commits, with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`. Never push or merge.
4. Rebase onto `automate-setup`, then run lint and test again.
5. Post `READY: track/E <sha> (<milestone>)` and a 3-line evidence summary at the end of
   `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`.
6. Report to the architect:
   - the PLAY RECAP lines verbatim;
   - the acceptance outputs (trimmed);
   - deviations, with the reasons;
   - doc suggestions. Don't edit docs.
