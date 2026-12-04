# Track F, task F3a: ESP-IDF radio glue + two-board radio test (no UART v2)

Part of N6. Written by the architect on 2026-12-04.

## Where F3a fits

| Task | What | Waits for |
|---|---|---|
| F1 | The mesh core in pure C, host-tested | – (running) |
| **F3a** (this task) | The ESP-IDF glue that runs the F1 engine on the real radio, an OTA regression with the radio on, and a two-board radio test through a test-only build | F1 committed. Two ESP32 boards on the laptop for the hardware part |
| F1b | Align F1 with the approved N1 contract | N1 approved |
| F2 | UART protocol v2 | N1 approved |
| F3b | The two-board test through UART v2, the release, `FW READY` | F2 |

F3a doesn't depend on the N1 contract. It sends no new message on UART0 in the release build, and it takes every
tunable from the F1 config struct, so F1b's changes to defaults or units don't touch it.

---

You are the firmware developer on **Track F** (iteration 2). Your task is **F3a: run the F1 mesh engine on the ESP32
radio**, prove that OTA still works with the radio on, and test the mesh on two real boards. Read this whole file before
you start.

## 1. Where you work
- Repo `/home/akalexsey/AI_Projects/swarm-esp32-fw`, branch `main`, on top of the F1 commits.
- Read these first:
  - `README.md`, including the F1 sections and the "Hardware procedure";
  - `components/mesh/include/*.h`;
  - `src/main.c` and `src/hal_esp.c`;
  - `sdkconfig.defaults`;
  - `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/iteration2/F1_N6_mesh_core.md` §1–§8;
  - `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md` Appendix A.
- **Never push.** Commits are atomic and conventional, with the trailer
  `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`. Commit each step as soon as its checks pass.
- **Don't read, write or act on the N1 contract drafts** (`docs/contracts/*` v2, `swarm_bus.md`). They're another
  agent's work and aren't approved. F3a is defined without them.

## 2. Hard boundaries
- **No new UART0 output in the release build** (`env:esp32dev`). Every v1 behaviour stays the same. F2 adds the mesh
  messages later.
- `components/link/`, `components/ota/` and `components/identity/` keep their behaviour. `src/main.c` may start the
  mesh task. If OTA needs a change to work with the radio on, stop and report with evidence before changing it.
- The mesh engine (`components/mesh/`) stays pure C. All ESP-IDF code goes in a new component,
  `components/mesh_esp/`. If the engine needs an API change, keep it small, keep the F1 host tests green and explain
  it.
- **Hardware safety:**
  - Only boards on the **laptop's USB**. The drone's ESP32 stays wired to the Pi, and you never touch it.
  - Before the first hardware command, **ask the user (through your report, then wait) which ports the two boards are
    on** and confirm that neither is connected to a Pi harness.
  - Always pass `--port` explicitly. Check `fuser <port>` first.
- Don't run `make package` and don't publish to `swarm-coord/firmware/esp32/`. F3a isn't a release.

## 3. Deliver

### 3.1 `components/mesh_esp/`: the ESP-IDF glue
- **Radio bring-up**, in this order:
  - `esp_netif` and the default event loop only as far as Wi-Fi needs them;
  - `esp_wifi_init`, `WIFI_MODE_STA`, `esp_wifi_start`. Never connect to an AP;
  - `esp_wifi_set_ps(WIFI_PS_NONE)`;
  - the **country** set so that channels 1–13 are allowed (for example `"DE"`/EU, configurable). The default world
    setting only allows 1–11, and channel 13 must work;
  - `esp_wifi_set_channel(cfg.channel)`;
  - `esp_wifi_set_max_tx_power()` from the config, converted at this boundary;
  - `esp_now_init`;
  - the broadcast peer `FF:FF:FF:FF:FF:FF`.

  Read the channel and TX power back (`esp_wifi_get_channel`, `esp_wifi_get_max_tx_power`) and keep the values for
  the test build. NVS is already initialised by `identity_init()`.
- **Threading:**
  - The ESP-NOW receive and send-status callbacks run in the Wi-Fi task. They only copy into a fixed-depth FreeRTOS
    queue (static storage) and return. A full queue drops the frame and increments a counter.
  - A **mesh task** owns the `sw_mesh` instance. It consumes the queue, calls `on_radio_rx` / `on_send_status`, and
    runs `tick()` at least every 50 ms. Nothing else touches the engine.
  - Calls from other tasks (`set_id`, `set_state`, `send`, `broadcast`) go through a command queue into the mesh task.
    F2 needs this API from the link task.
- **Unicast peers:** ESP-NOW needs `esp_now_add_peer` before a unicast. Add on join (or lazily on first send) and
  remove on leave, staying below the ESP-NOW peer limit. A full peer list is a counted error, never a crash.
- **RSSI** comes from `esp_now_recv_info_t->rx_ctrl->rssi`.
- **Drone id:** the mesh starts with the NVS id from `identity`, and a `set_id` over UART (v1) updates it through the
  command queue. This is the only link-layer hook allowed; keep it minimal.
- **Event sink in the release build:** it counts events and drops them. F2 replaces it.
- Size the stacks and queues deliberately. Report the free heap and the minimum free heap after 10 minutes of running.

### 3.2 `sdkconfig.defaults`
Only what Wi-Fi and ESP-NOW need. UART0 must stay silent: no Wi-Fi driver logs (the log level is NONE already, so
check it), and the `UART_ISR_IN_IRAM` behaviour stays. Comment every new line. Remember the README rule: delete
`sdkconfig.esp32dev` after editing the defaults.

### 3.3 The test-only build, `env:esp32dev_meshtest`
- A second PlatformIO env with one compile-time flag (for example `SW_MESHTEST=1`). Its event sink also writes debug
  JSON lines to UART0, each prefixed `{"evt":"dbg_...`, plus a 1 Hz `dbg_status` line with the peer table, RSSI, loss
  counters, the channel and TX power read back, and the free heap.
- It may also accept two test-only commands, `dbg_send` and `dbg_state` (exact shape: your choice, documented in the
  README as **test-only, not part of any contract**).
- Safety guards:
  - `tools/package.py` must **refuse** a meshtest image (check the flag or the env name, and add a test);
  - the `fw` string carries a `-meshtest` suffix, so such an image can never be mistaken for a release;
  - the README says it must never be flashed to a drone.
- `tools/meshtest.py --port A --port B`: drives both boards and prints the measurements in §4.

### 3.4 Follow-ups from the F1 review (do these first, as their own commit)
1. **should-fix:** in `sw_mesh.c`, the rx path for `ANNOUNCE` calls `on_dup_id` on every announce from the duplicate,
   about 2 per second, and F2 would turn each one into a UART line. Report a duplicate **once per (MAC, id)** until
   the id changes or the peer leaves. Add a host test.
2. **nit:** in `sw_mesh_cfg.h`, the comment on the `tx_requires_id` field says "Default true", but the macro is
   `false`. Fix the comment.

Before running `make test`, check that no `test/sim_check.sh` from the F1 run is still going (`pgrep -af sim_check`).
If one is, wait for it to finish.

## 4. Acceptance

### 4.1 Laptop, no hardware
- `make test` is green (F1 tests included), and so is `make sim-check`.
- `.venv/bin/pio run -e esp32dev` and `-e esp32dev_meshtest` both build with 0 warnings. Report the sizes against F1.
- `tools/package.py` refuses the meshtest image (test output).

### 4.2 Hardware, two laptop boards (after the user names the ports)
1. **Release build, v1 regression with the radio on.** Flash `esp32dev` on board A:
   - `tools/smoke.py` passes;
   - UART0 shows no extra output (the strict smoke banner check).
2. **OTA with the radio on**, at 460800 and 921600:
   - a full `tools/ota_send.py` transfer, then the confirm;
   - the fault modes `corrupt`, `bad-crc`, `dup`, `skip`, `abort` and `silence`;
   - `--no-confirm`, which rolls back about 30 s later.

   Report the transfer times against the F1-era numbers in the README. Any slowdown above 20 %, or any NAK storm, gets
   explained.
3. **Mesh, `esp32dev_meshtest` on both boards** (`tools/meshtest.py`):
   - both see each other as peers within `2 × announce_ms` of the second boot;
   - unicast both ways, with MAC-level ACKs counted;
   - broadcast received;
   - the state broadcast rate measured at the receiver over 60 s, against the configured rate;
   - RSSI at about 1 m, and the loss counters over 60 s;
   - board B reset → A reports the leave after `peer_timeout_ms` (±1 announce period), then the re-join. Measure both
     times;
   - channel 1 and channel 13 both work, with the read-back value printed;
   - TX power read back at the default and at one other value;
   - a 10-minute soak: no reboot (`uptime_ms` keeps growing), and the minimum free heap is stable.
4. Afterwards, **put the release build back** on both boards (`esp32dev`, `smoke.py` passes), so no meshtest image is
   left on a board.

## 5. Report back to the architect
- The commits, one line each.
- The evidence from §4: command output tails, and the measurements in a table.
- Sizes, heap, stack high-water marks.
- Any deviation and why, including any engine API change.
- Open questions. If no boards are attached, finish §3 and §4.1, commit, and report `F3a code done, hardware pending`
  with the exact commands for §4.2.

Stop and report instead of guessing if OTA misbehaves with the radio on, UART0 shows unexpected output, or the scope
doesn't fit.
