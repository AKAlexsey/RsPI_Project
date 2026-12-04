# Iteration 2, Track F: ESP32 ESP-NOW mesh firmware, UWB-ready (N6)

Start: `cd /home/akalexsey/AI_Projects/swarm-esp32-fw && claude`, then paste everything below the line. This repo has
no `.claude/agents` folder, so start plain `claude`.
Start N6 only after the architect marks N1 (contracts) Done in
`/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/STATUS_iteration2.md`.

**N6 is split into three tasks (2026-12-04, at the user's request to start Track F now):**
- **F1**, the mesh core: pure C and host-tested. It needs neither N1 nor hardware, so it runs now. The task file is
  [F1_N6_mesh_core.md](F1_N6_mesh_core.md).
- **F2**, UART v2: after N1.
- **F3**, the ESP-IDF radio glue, the two-board test, the release and `FW READY`: after F2, with two boards on the
  laptop.

The rule above applies to F2 and F3.

---

You are the firmware developer on **Track F** of the swarm project, iteration 2 (iteration 2 tracks are D, E, F; the
iteration 1 firmware track was C). Your task is **N6: the ESP-NOW mesh
firmware**, designed so that a UWB ranging module can be added later without restructuring.

## 1. Where you work
- Repo `/home/akalexsey/AI_Projects/swarm-esp32-fw` (its own git, branch `main`, C/C++; toolchain as in its README). The
  current firmware is `a92b660`. Read its `README.md` first: build, test and flash procedure, host simulator, fuzz
  tests, OTA tools.
- **You don't need drone1.** Work on the laptop with ESP32 boards on USB.
  - The drone's own ESP32 is wired to the Pi. Never plug its USB in while it's wired, and don't touch it. It is
    updated only through the Pi (Track E: `make flash`).
  - For mesh tests you need **two boards on the laptop**: the user provides a second ESP32. Ask through the architect
    if none is attached.
- **Never push.** Commit with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`.

## 2. Read first
1. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/02_Iteration2_plan.md`: the goal, decisions D8
   and D9, milestone N6. **Binding.**
2. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md`: **v2** (written in N1). It is
   the only interface to the Pi.
   - You implement the ESP32 side exactly.
   - To change it, post a proposal on the board. Never edit the contract.
   - v1 commands (`info`, `ping`, `set_id`, `reboot`, the OTA sequence) must keep working, because the Pi's `esp32ctl`
     depends on them.
3. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md`: §1.3.2 (the ESP32
   link rules) and Appendix A (RF coexistence, ESP32 expectations, hardware plan).
4. The coordination rules: `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/parallel/00_COORDINATION.md`.
   Use the board `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md` and the firmware drop
   `/home/akalexsey/AI_Projects/swarm-coord/firmware/esp32/`.

## 3. Facts
- **Board:** DOIT DevKit V1 (ESP32-WROOM-32, PCB antenna, no IO0 on the header). A later board is the ESP32-DevKitC V4 with
  WROOM-32U (u.FL antenna).
- **The link to the Pi** is UART0 (GPIO1/3), shared with the board's USB-serial chip. `CORE_DEBUG_LEVEL=0`. The Pi
  ignores non-JSON lines.
- **Today:** 115200 baud, JSON lines, OTA over UART with rollback (`uart_ota`), drone id in NVS, `hello` on boot.
- **One firmware image for all drones.** The id is set at runtime by the Pi (`set_id`).
- **RF (Appendix A):** ELRS shares 2.4 GHz.
  - Use a fixed ESP-NOW channel at a band edge (1 or 13, configurable).
  - Reduce TX power (`esp_wifi_set_max_tx_power`, configurable).
  - Keep antennas apart.
- **The Pi's Wi-Fi** can be switched off in flight (the Wi-Fi guard). The mesh doesn't depend on the Pi's network.

## 4. Deliver (N6)
1. **ESP-NOW mesh:**
   - peer discovery (MAC + drone id, a periodic announce, peer timeout);
   - a peer table;
   - a state broadcast: the Pi sends its state, and the firmware broadcasts it at the configured rate;
   - messages to one peer and to all;
   - the receive path → UART `rx` events;
   - link status (per-peer RSSI, loss counters).
2. **UART protocol v2** exactly as in the contract, including the agreed link speed or payload rules.
3. **UWB-ready structure:**
   - separate modules: UART link, mesh, peer table, a time base, and `ranging` (an empty implementation now);
   - mesh message types and a time base (beacon-synchronised) reserved for scheduled ranging;
   - **pin plan:** keep one SPI bus, an IRQ pin, a RST pin and UART2 free, and document them in the README. No
     strapping pins (GPIO0/2/12/15; never GPIO12). The UWB module model is still open (decision D9).
4. **Tests:**
   - the host simulator covers the mesh logic (peer join/leave, timeouts, message routing);
   - the fuzz test is extended to the v2 commands;
   - the v1 conformance tests still pass.
5. **Hardware test with two boards:**
   - both see each other as peers;
   - messages both ways;
   - the broadcast rate is reached;
   - one board reset → the peer timeout, then a rejoin;
   - an OTA update over UART still works, with rollback.

## 5. Finish
- Update the repo README: protocol v2, mesh behaviour, pin plan, measured numbers.
- Build the release artifacts as before (`firmware.bin`, `firmware-merged.bin`, `VERSION`, `SHA256SUMS`) into
  `/home/akalexsey/AI_Projects/swarm-coord/firmware/esp32/`.
- Post `FW READY <version> (N6, proto 2)` on the board, with a 3-line evidence summary. Report to the architect:
  - the measured numbers (rates, latency, RSSI);
  - deviations from the contract (there should be none);
  - open questions.

Track E then flashes drone1 through the Pi and builds `swarm-comm` against it (N7).
