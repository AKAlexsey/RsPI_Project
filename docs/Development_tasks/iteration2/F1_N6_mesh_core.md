# Track F, task F1: ESP-NOW mesh core (pure C, host-tested)

Part 1 of N6. Written by the architect on 2026-12-04.

## Why N6 is split

| Task | What | Waits for |
|---|---|---|
| **F1** (this task) | The mesh logic in pure C: air frame codec, peer table, mesh engine, time base, empty `ranging` module. Host tests, a multi-node simulator and fuzzing | Nothing. It doesn't touch the Pi wire format, and it needs no hardware |
| F2 | UART protocol v2: the mesh events and commands on UART0 | N1 (`esp32_uart_protocol.md` v2 approved) |
| F3 | ESP-IDF glue (Wi-Fi/ESP-NOW init, channel, TX power, receive queue), the two-board hardware test, OTA regression, release, `FW READY` | F1, F2, and two ESP32 boards on the laptop |

On 2026-12-04 the user asked to start Track F before N1. F1 can run now because it stays independent of the contract.

---

You are the firmware developer on **Track F** (iteration 2). Your task is **F1: the ESP-NOW mesh core**, pure C and
host-tested. Read this whole file before you start.

## 1. Where you work
- Repo `/home/akalexsey/AI_Projects/swarm-esp32-fw`, branch `main`, starting at `a92b660`. It's a separate git repo,
  not the Ansible project.
- Read `README.md` first. It covers the layout, the toolchain (`.venv/bin/pio`), `make test`, `make sim-check` and the
  design notes. Then read `components/link/include/sw_session.h`, `src/main.c` and `test/Makefile`. Copy their style:
  - pure C11 behind a HAL vtable;
  - static buffers, no `malloc`;
  - `-Wall -Wextra -Werror -Wconversion` under ASan/UBSan.
- **No hardware in F1.** Don't open any serial port and don't flash anything. Leave the drone's ESP32 alone.
- **Never push.** Use conventional commits, one per finished step. End each commit with the trailer
  `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`.

## 2. Binding inputs
1. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/02_Iteration2_plan.md`, in particular §4 N6
   and decisions D8 and D9 (UWB later, on the ESP32).
2. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/iteration2/Track_F_ESP32_mesh.md`, the full
   N6 scope. F1 is the subset described here.
3. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md`, Appendix A (RF
   coexistence: a fixed channel at a band edge, reduced TX power).
4. `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md` v1. The v1 behaviour must
   stay exactly as it is.

## 3. Hard boundaries
- **Don't change the UART behaviour.** `components/link/`, `components/ota/`, `components/identity/` and `src/` keep
  their behaviour. The only exception is a `REQUIRES mesh` line so the new component compiles in the ESP-IDF build.
  If you think the link layer needs a change, stop and report.
- **No Wi-Fi or ESP-NOW initialisation and no ESP-IDF calls in the mesh.** That is F3. `components/mesh/` must compile
  with plain gcc, the same way `components/link/` does.
- **No UART v2 message shapes.** The mesh reports through an event-sink vtable and is driven through a C API. F2 will
  map those to JSON once the contract exists. Don't invent JSON for it.
- Don't edit anything in `Swarm_Intelligence`. The only thing you write in `swarm-coord` is your section of the
  board (§7).

## 4. What to build: `components/mesh/` (pure C, no ESP-IDF)

Use the prefix `sw_` like the link layer. Each module gets its own `.c` and `.h`. Every tunable lives in one config
struct with documented defaults and a `*_config_validate()` function, so F2 can set them at runtime. No magic numbers
in the logic.

### 4.1 `sw_air`: the air frame codec (ESP-NOW payload, firmware ↔ firmware)
This is the firmware's own protocol, not the Pi contract. Document it in the README ("Air protocol").
- The whole frame is at most **250 bytes** (the ESP-NOW v1 limit). Keep the header compact (about 12 bytes or less)
  and expose `SW_AIR_PAYLOAD_MAX`.
- The header has:
  - a **swarm/network id** (16 bits, configurable). Frames from another swarm are dropped and counted;
  - an **air version** byte. Unknown versions are dropped and counted;
  - a **type** byte;
  - flags;
  - a **sequence number**: u16, per sender, over the **broadcast stream** only (announce, state, broadcast msg), so
    gaps mean lost frames.
- The sender is identified by the ESP-NOW source MAC, which the radio provides. It isn't repeated in the header.
- Types:
  - `ANNOUNCE`: drone id (≤ 16 chars, may be empty), the sender's mesh time (§4.4), and capability flags (bit 0 =
    "ranging capable", 0 for now);
  - `STATE`: opaque state blob from the Pi, up to the payload limit;
  - `MSG`: opaque app payload, either unicast or broadcast (a flag or a separate type, your choice);
  - **reserved:** a range of type values for ranging (`RANGE_POLL`/`RESP`/`FINAL`/`REPORT`) and for a ranging
    schedule/slot frame. Give them names and numbers now. They're decoded as "reserved" and passed to `sw_ranging`.
- Byte order and packing are explicit. Use encode/decode functions, never casts of a packed struct onto the buffer.
  Decoding has to be total: any input of 0 to 250 bytes gives either a valid frame or an error code, and never reads
  out of bounds.

### 4.2 `sw_peers`: the peer table
- The capacity is a compile-time constant, **16**. That covers 5 drones, laptop boards and spares, and stays below the
  ESP-NOW limit of 20 unencrypted peers.
- Each entry holds:
  - MAC and drone id;
  - first-seen and last-seen times;
  - the last RSSI and a smoothed RSSI;
  - rx frame count and lost frames (from the broadcast-stream seq gaps; handle u16 wrap and a sender reboot that
    restarts its seq);
  - unicast tx ok/fail counts, fed by the radio's send-status callback in F3, through an API now.
- Events go to the sink: **join** (first frame from a new MAC), **leave** (no frame for `peer_timeout_ms`), and **id
  changed** (same MAC, new id).
- A full table means the new MAC is ignored and a counter goes up. Never evict a live peer.
- Frames from our own MAC are ignored.

### 4.3 `sw_mesh`: the engine
- Drive it through a HAL vtable (`sw_mesh_hal_t`) with:
  - `radio_send(dst_mac | broadcast, buf, len)` → bool;
  - `now_ms`;
  - `own_mac`.

  Results go to an event-sink vtable (`sw_mesh_sink_t`): peer join/leave/id-changed, rx MSG (src, unicast or
  broadcast, payload, rssi), rx STATE (src, payload, rssi).
- Entry points:
  - `init(cfg, hal, sink)`;
  - `on_radio_rx(src_mac, rssi, buf, len)`;
  - `on_send_status(dst_mac, ok)`;
  - `tick()`, which must be safe to call at any cadence of 100 ms or faster;
  - `set_id(id)`: the next announce carries it;
  - `set_state(blob, len)`;
  - `send(dst_mac, payload)`, which fails cleanly for an unknown or left peer;
  - `broadcast(payload)`;
  - the peer-table read API;
  - the counters.
- Behaviour:
  - **announce** every `announce_ms`;
  - **state broadcast** at `state_rate_hz` while the last `set_state` is newer than `state_max_age_ms`. A stale state
    is **not** re-broadcast, and a counter goes up, so a drone whose Pi died doesn't keep advertising an old
    position;
  - any valid frame from a peer refreshes its last-seen time;
  - leave after `peer_timeout_ms`; a later frame means a re-join.
- Config fields and starting defaults. Justify each in the README; F3 tunes them on hardware:

  | Field | Default |
  |---|---|
  | `channel` | 1 (valid 1–13; the plan says 1 or 13 at the band edges) |
  | `tx_power_qdbm` | 32 (8 dBm, in the units of `esp_wifi_set_max_tx_power`; valid 8–84) |
  | `announce_ms` | 500 |
  | `peer_timeout_ms` | 2000 |
  | `state_rate_hz` | 10 |
  | `state_max_age_ms` | 500 |
  | `swarm_id` | your choice, documented |

  `channel` and `tx_power_qdbm` are only stored and validated in F1. F3 applies them to the radio.

### 4.4 `sw_timebase`: the mesh time base (reserved for scheduled ranging)
- Mesh time = local ms + offset. The **reference** is the node with the lowest MAC among itself and the live peers.
  Everyone else takes their offset from the reference's `ANNOUNCE` mesh time. A simple update is enough; smoothing is
  optional.
- When the reference leaves, the next lowest MAC takes over without a jump of more than one announce period.
- API: `now()`, `is_synced()`, `reference_mac()`. Nothing uses it for scheduling yet.

### 4.5 `sw_ranging`: empty module, final interface
- `init`, `on_frame(type, src, payload)`, and `tick` as a no-op. It counts the reserved frames it receives, and the
  capability bit stays 0.
- The header comment states what a UWB implementation will plug in: the SPI/IRQ/RST pins from §5 and the slot
  schedule from the time base. No hardware code.

## 5. Pin plan (README only, no code)
Add a "Pin plan (UWB-ready)" section. Check every pin against the **DOIT DevKit V1 30-pin** header and the
**ESP32-DevKitC V4** header:
- keep free: one SPI bus (VSPI: SCK 18, MISO 19, MOSI 23), a CS pin, an IRQ pin, a RST pin, and UART2 (TX/RX);
- **never use a strapping pin** (GPIO0, 2, 5, 12, 15; note that VSPI's default CS, GPIO5, is a strapping pin, so
  CS moves elsewhere);
- don't use the flash pins (6–11) or UART0 (1/3);
- avoid GPIO14, which outputs a signal at boot;
- GPIO34–39 are input-only and have no internal pull. They're fine for IRQ, but the pull has to be external.

My starting proposal, which you check:

| Signal | GPIO |
|---|---|
| CS | 4 |
| IRQ | 35 (external pull) |
| RST | 27 |
| UART2 TX/RX | 17 / 16 (WROOM: free) |

Give a table and the reason for each choice. If a pin doesn't work on either board, propose another one.

## 6. Tests (in `test/`, the same Makefile, gcc + ASan/UBSan, `-Werror`)
1. **Codec:** round trip of every type; the size limits (exactly 250 bytes, 251 rejected); a truncated header; a bad
   swarm id, version or type; the reserved types decoded as reserved.
2. **Peer table:** join, refresh, leave at the timeout boundary (±1 ms), re-join, id change, a full table, our own
   MAC ignored, seq loss counting (gap, u16 wrap, sender reboot), RSSI smoothing.
3. **Mesh, multi-node simulator.** An in-process "air" connects N engines, with a simulated clock and loss and delay
   injection, all deterministic (seeded). It covers:
   - 5 nodes discover each other within `2 × announce_ms`;
   - unicast reaches only its target;
   - broadcast reaches everyone;
   - the state rate is 10 Hz ± 1 over 10 s;
   - a stale state stops being broadcast;
   - a node "reset" (engine re-init, seq restart) gives leave on the others after the timeout, then re-join;
   - 20 % random loss shows up in the loss counters within ±5 percentage points;
   - the time base converges, and the reference hands over when the lowest MAC leaves.
4. **Fuzz:** the decoder and `on_radio_rx` on random and mutated valid frames (≥ 200 000 iterations, fixed seed,
   inside `make test` or a `make fuzz` target that runs in under 30 s). Mutations: bit flips, truncation, extension.
5. **No regressions:** the existing `make test` and `make sim-check` still pass unchanged (v1 conformance).
6. **Coverage:** run gcov/gcovr on `components/mesh/` and report it. The target is ≥ 90 % of lines. Explain anything
   below that.

## 7. Done means (evidence in your report)
- `make test` passes: the full output tail and the test counts before and after.
- The fuzz run: iterations and time.
- `make sim-check` passes.
- `.venv/bin/pio run` builds with the mesh component compiled in, with 0 warnings. Report the image size before and
  after. `firmware.bin` will change; that's expected.
- Coverage numbers.
- `git diff --stat a92b660..HEAD -- components/link components/ota components/identity src` shows only the
  `REQUIRES` line, or nothing.
- README updated: the layout table, "Air protocol", "Mesh behaviour and defaults", "Pin plan (UWB-ready)", and the
  F2/F3 open items.
- Atomic commits on `main`, no push. **Don't** run `make package` and **don't** publish anything to
  `swarm-coord/firmware/esp32/` (F1 isn't a release).
- Add a `## Track F (ESP32 mesh firmware, iteration 2) — repo swarm-esp32-fw` section to
  `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`, right above `## Architect`, if it isn't there yet. Post
  `READY: swarm-esp32-fw main <sha> (F1 mesh core)` with a three-line evidence summary.

## 8. Report back to the architect
- The commits, with one line each.
- The evidence from §7.
- The air frame layout: a byte table.
- Any deviation from this file, and why.
- **Inputs for N1**, the UART v2 contract the architect writes next:
  - the payload sizes you settled on for STATE and MSG, and the resulting UART bandwidth for 5 drones × 10 Hz state
    at 115200 against 460800 baud;
  - which mesh events and counters the Pi will need;
  - anything in the mesh API that would be awkward to express as JSON lines of 512 bytes or less.
- Open questions.

Stop and report instead of guessing if the scope doesn't fit, an existing test breaks for a reason you can't explain,
or the build needs a change outside §3.

## 9. Alignment with the N1 draft (added 2026-12-04, after F1 started)

The N1 draft of `esp32_uart_protocol.md` v2 (`f0c7409`, written by another agent) came out after this file. **N1 isn't
approved yet, so F1 does NOT apply this table.** F1 is built to §1–§8 above. Once the user approves N1, the approved
contract wins wherever it differs, and the changes become the follow-up task **F1b**, laptop only, under the same
rules. The table below lists the differences against the draft, to be re-checked against the approved text.

| # | This file said | The N1 draft (§ in the contract) | Change |
|---|---|---|---|
| 1 | Defaults: `announce_ms` 500, `peer_timeout_ms` 2000, `state_rate_hz` 10 | §8.1: `announce_ms` 1000 (200–5000), `peer_timeout_ms` 3000 (1000–10000), `state_hz` 5 (1–10) | Use the contract's defaults and ranges in `*_config_validate()` |
| 2 | `tx_power_qdbm` 32 (8–84) | §8.1: `tx_power_dbm` 8 (2–20) | Store dBm; F3 converts to quarter-dBm for `esp_wifi_set_max_tx_power` |
| 3 | The sender is identified by MAC only; the id goes in `ANNOUNCE` | §10: every frame carries magic/version, type, **sender id** and seq | Put the sender id in every frame header (fixed 16 bytes, or a compact form you justify). Keep the 180-byte `data` limit in mind: the header plus 180 bytes of payload must fit in 250 |
| 4 | An empty id may announce | §8.3: with `id == ""` the mesh **sends nothing**, and `send`/`set_state` fail with a distinct error that F2 maps to `bad_arg` `id` | Implement this and test it |
| 5 | Not covered | §8.3: a second MAC announcing an id that's already known → a `dup_id` event to the sink, and its frames are ignored | Add the event and test it |
| 6 | "Leave" event; table entries not specified | §8.1 `peers` lists `active` and `lost` | Keep lost entries with `state = lost`. When the table is full, a new MAC may reuse the **oldest lost** entry; a live peer is never evicted |
| 7 | Reserved ranging type numbers: your choice | §10: **0x10–0x1F** reserved for UWB (schedule, request/response, report) | Use 0x10–0x1F |
| 8 | Payload up to `SW_AIR_PAYLOAD_MAX` | §8.1/§9: `data` ≤ 180 bytes | `SW_AIR_PAYLOAD_MAX` ≥ 180; the engine rejects a larger payload with a `too_big` result |
| 9 | Not covered | §8.2: `peer_state` reaches the Pi at most `state_hz` per peer, and the newest wins | Expose this in the engine (a per-peer latest-state slot plus a rate gate), or leave it to F2 and say so |
| 10 | Pin plan IRQ = GPIO35 | §10: IRQ = GPIO34 | Either is fine (both are input-only). Pick one, justify it, and the registry records it |
| 11 | Stale state: stop broadcasting after `state_max_age_ms` | §8.1: "broadcasts the latest state every 1/`state_hz` s"; no staleness rule | **Keep the stale stop.** The architect proposes it for the contract on the board (a drone whose Pi died shouldn't keep advertising an old position). If the proposal is rejected, it becomes a config switch |
