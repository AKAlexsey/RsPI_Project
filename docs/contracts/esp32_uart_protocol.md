# ESP32 ↔ Pi UART protocol: contract v2

**Status:** v1 (§1–§7) is implemented and verified (firmware `a92b660`). **v2 (§8–§11) was approved by the user on
2026-12-04** (N1). v2 = v1 + mesh; every v1 message stays as it is.
**Amended 2026-12-04 (user decisions, before any `proto` 2 firmware was released, so `proto` stays 2):** `peers` is
split into numbered parts (§8.1, §8.1a), and `rx` has `to` (§8.2). 2026-12-06: the TX power note (§8.1), wording only. 2026-12-08: the TX power mapping is board-specific (§8.1), wording only.
**v2.1 (user, 2026-12-06):** UWB ranging, §12. It is additive and gated by `caps` `"uwb"`, so `proto` stays 2.
**Binding for:** iteration 2 Track E (Pi side: `esp32ctl`, `swarm-comm`) and Track F (ESP32 firmware). In iteration 1
these were Tracks B and C.
**Owner:** architect. Tracks don't edit this file. To change it, post a proposal in the coordination
board (`/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`). An agreed change bumps `proto`.
**Source:** spec `docs/Development_tasks/01_Ansible_automation.md` §1.3.2, §4.8.1–4.8.2, Appendix A. This file
makes those sections precise. If the two disagree, this file wins for wire-level details.

---

## 1. Physical link

| Item | Value |
|---|---|
| ESP32 side | UART0, GPIO1 (TX0) / GPIO3 (RX0). The same pins as the board's USB-serial chip. |
| Pi side | `/dev/serial0` → `ttyAMA0` (PL011), GPIO14 TX / GPIO15 RX |
| Normal speed | 115200 baud, 8N1, no flow control |
| OTA speed | Negotiated (§5): 115200, 230400, 460800 or 921600 |
| Reset | Pi GPIO23 → 1 kΩ → ESP32 EN. Pulse low for 100 ms. At rest the line is an input (high-Z). |

**Laptop testing:** the DOIT board's USB port reaches the same UART0, so the whole protocol, OTA included, can be
tested from the laptop on `/dev/ttyUSB0`. The only difference is that reset comes from the USB chip (DTR/RTS)
instead of GPIO23. Never connect USB while the ESP32 is wired to the Pi (spec §1.3.2).

## 2. Framing (control messages)

- One JSON **object** per line, UTF-8, ending in `\n`. The firmware may send `\r\n`; the Pi strips it.
- Max line length: **512 bytes**, terminator included. The receiver drops longer lines (firmware: `bad_line` error).
- **Pi → ESP32** messages carry `"cmd"`. **ESP32 → Pi** messages carry `"evt"`.
- Optional `"rid"` (int, 0..2^31−1) in any `cmd`. The ESP32 copies it into the direct reply. Only for correlation;
  never required.
- **The Pi ignores every line that isn't a JSON object** (ROM boot banner, stray output). The firmware is built with
  `CORE_DEBUG_LEVEL=0` and logs nothing else to UART0.
- The ESP32 answers bad input with an error. It never crashes or reboots because of it:
  - Not JSON: `{"evt":"error","reason":"bad_json"}`
  - Unknown command: `{"evt":"error","reason":"unknown_cmd","cmd":"<name>"}`
  - Missing or invalid field: `{"evt":"error","reason":"bad_arg","cmd":"<name>","field":"<field>"}`
- Field names are `snake_case`. MAC format: `"AA:BB:CC:DD:EE:FF"` (upper case, the Wi-Fi STA MAC).
  Hashes: lower-case hex.

## 3. Identity and versions

| Field | Meaning |
|---|---|
| `proto` | Protocol version, integer. Firmware `a92b660` = **1**; the mesh firmware (N6) = **2**. |
| `caps` | **v2 only:** a list of capability strings, e.g. `["ota","mesh"]`; later also `"uwb"`. Missing (v1) = `["ota"]`. |
| `fw` | Firmware version string, ≤ 32 chars. Comes from `esp_app_get_description()->version`; use `git describe --tags --dirty`. |
| `sha256` | SHA-256 of the **running app image**, 64 hex chars. Must equal `sha256sum firmware.bin` of the file that was flashed (see §5.6). |
| `id` | Drone ID, e.g. `"DRONE_1"`, stored in NVS. Pattern `^[A-Z0-9_]{1,16}$`; empty string `""` if never set. |
| `mac` | Wi-Fi STA MAC |
| `partition` | Label of the running partition: `"ota_0"` or `"ota_1"` |
| `ota_pending` | `true` if the running image hasn't been confirmed yet (`ESP_OTA_IMG_PENDING_VERIFY`) |

## 4. Messages (minimum set for M4)

| Direction | Message | Reply / notes |
|---|---|---|
| ESP→Pi | `{"evt":"hello","proto":1|2,"caps":[..] (v2),"fw":..,"sha256":..,"id":..,"mac":..,"partition":..,"ota_pending":bool,"reset":"<reason>"}` | Sent **once**, ≤ 3 s after reset, at 115200. `reset` comes from `esp_reset_reason()`, e.g. `"poweron"`, `"sw"`, `"panic"`, `"wdt"`, `"brownout"`, `"ext"`. |
| Pi→ESP | `{"cmd":"info"}` | `{"evt":"info","proto":1|2,"caps":[..] (v2),"fw":..,"sha256":..,"id":..,"mac":..,"partition":..,"ota_pending":bool,"uptime_ms":N}` within 500 ms |
| Pi→ESP | `{"cmd":"ping"}` | `{"evt":"pong","uptime_ms":N}` within 200 ms |
| Pi→ESP | `{"cmd":"set_id","id":"DRONE_1"}` | Persists to NVS, then `{"evt":"id","id":"DRONE_1"}`. Invalid → `bad_arg`. |
| Pi→ESP | `{"cmd":"reboot"}` | `{"evt":"rebooting"}`, then `esp_restart()` after the TX buffer drains |
| Pi→ESP | `ota_*` | §5 |

In **v1** the only unsolicited line the ESP32 sends is `hello` (and the OTA events during an OTA). **v2** adds the mesh
messages and events in §8.

## 5. Firmware update over UART (`uart_ota`)

### 5.1 Sequence
```
Pi                                             ESP32
{"cmd":"ota_begin","size":S,"sha256":H,"baud":B,"chunk":C}   (at 115200)
                                     ←  {"evt":"ota_ready","baud":B',"chunk":C'}  (at 115200, ≤ 2 s)
                                        or {"evt":"ota_error","reason":...}
-- ESP waits for its TX FIFO to drain (uart_wait_tx_done), then switches to B'
-- Pi switches to B' after reading ota_ready, waits 100 ms
frame seq=0 ................................→
                                     ←  {"evt":"ota_ack","seq":0}
frame seq=1 ...
...
{"cmd":"ota_end"}                                                   (at B')
                                     ←  {"evt":"ota_ok"}              (at B'), then reboot
                                        or {"evt":"ota_error","reason":"sha256"|"size"|"write"}
-- Pi switches to 115200 and waits ≤ 10 s for hello
                                     ←  {"evt":"hello",...,"sha256":H,"ota_pending":true}
{"cmd":"ota_confirm"}                →
                                     ←  {"evt":"ota_confirmed"}
```

### 5.2 `ota_begin` rules (ESP32 side)
- `size`: 1 .. size of the target OTA partition. Otherwise `ota_error` `"size"`.
- `chunk` (C): requested 256..4096. The ESP32 answers with C' ≤ C (it may lower it). Every frame then carries C' bytes,
  except the last one.
- `baud` (B): requested. The ESP32 answers with B' ∈ {115200, 230400, 460800, 921600}, B' ≤ B. B' = 115200 means
  "no switch".
- Use `esp_ota_begin(..., OTA_WITH_SEQUENTIAL_WRITES, ...)` so that `ota_ready` arrives fast (no full partition erase).
- If an OTA is already running: `ota_error` `"busy"`.

### 5.3 Binary frame
```
0xA5 | seq: u32 LE | len: u16 LE | data[len] | crc32: u32 LE
```
- `crc32` is computed over `seq | len | data` (all bytes after 0xA5, before the CRC). It's **zlib-compatible CRC-32**
  (poly 0xEDB88320 reflected, init 0xFFFFFFFF, final XOR 0xFFFFFFFF). Test vector: `crc32(b"123456789") = 0xCBF43926`.
  Python: `zlib.crc32`.
- `seq` starts at 0 and goes up by 1. `1 ≤ len ≤ C'`. Data for `seq` goes to offset `seq × C'`.
- **ESP32 parser:**
  - It hunts for 0xA5. A header with `len` of 0 or > C' is invalid: it drops that byte and hunts again.
  - A gap of more than 200 ms inside a frame resets the parser.
- **ESP32 replies:**
  - Good frame, `seq` = expected: write it, then `{"evt":"ota_ack","seq":n}`.
  - `seq` = expected − 1 (the Pi missed our ACK): ACK again, **don't** write again.
  - Any other `seq`: `{"evt":"ota_nak","seq":n,"reason":"seq","expect":m}`.
  - Bad CRC: `{"evt":"ota_nak","seq":n,"reason":"crc"}` (only if the header was readable).
  - Flash write error: `{"evt":"ota_nak","seq":n,"reason":"write"}`.
- **Pi:** after each frame it waits up to **1 s** for the ACK. It resends on NAK or timeout. After **5** failed tries
  of the same `seq` it aborts (§5.5).

### 5.4 `ota_end`
- The ESP32 checks the total byte count and the SHA-256 it computed incrementally over the received data against `size`/`sha256`.
- If both match: `esp_ota_end`, then `esp_ota_set_boot_partition`, store the hash (§5.6), send `{"evt":"ota_ok"}`,
  drain TX, restart.
- If they don't match: `ota_error` `"size"` or `"sha256"`. The ESP32 keeps running the current firmware and drops back to 115200.

### 5.5 Abort and timeouts
- **Pi abort:** the Pi sends `{"cmd":"ota_abort"}` at the current baud. The ESP32 calls `esp_ota_abort`, replies
  `{"evt":"ota_aborted"}`, and drops back to 115200. The Pi drops back to 115200 as well. If nothing answers at 115200 within 3 s, the Pi runs `esp32ctl reset`.
- **ESP32 timeout:** if no byte arrives for **10 s** during an OTA, the ESP32 aborts by itself, drops back to 115200
  and sends `{"evt":"ota_error","reason":"timeout"}`.
- **Error reasons:** `busy`, `size`, `begin`, `write`, `sha256`, `timeout`, `aborted`, `baud`.

### 5.6 Confirmation, rollback and the reported hash
- The bootloader is built with `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y`.
- **After an OTA boot** the image is `PENDING_VERIFY`, so `hello` has `"ota_pending":true`.
  - The Pi compares `hello.sha256` with the image it sent. If they match, it sends `ota_confirm`. The ESP32 then calls
    `esp_ota_mark_app_valid_cancel_rollback()` and replies `{"evt":"ota_confirmed"}`.
  - **30 s rule:** if no `ota_confirm` arrives within **30 s** of boot, the ESP32 calls
    `esp_ota_mark_app_invalid_rollback_and_reboot()`, and the bootloader starts the previous image.
  - Sending `ota_confirm` when nothing is pending is harmless: the reply is `{"evt":"ota_confirmed"}`.
- **How `sha256` is reported:**
  - After a successful OTA, the firmware stores the incrementally computed hash in NVS for that partition label.
  - `hello`/`info` report the stored hash for the running partition.
  - If nothing is stored (an image flashed over USB), the firmware reports `esp_partition_get_sha256()` of the running
    partition. Track C must check that this equals `sha256sum firmware.bin` and report the result. If it doesn't
    match, it reports `"sha256":""` instead, and the Pi then always flashes.

## 6. Timing summary

| Item | Value |
|---|---|
| `hello` after reset | ≤ 3 s |
| `info` reply | ≤ 500 ms |
| `ping` reply | ≤ 200 ms |
| `ota_ready` after `ota_begin` | ≤ 2 s |
| Pi switch delay after `ota_ready` | 100 ms |
| ACK timeout (Pi) / retries | 1 s / 5 |
| Gap inside a frame (ESP32) | 200 ms |
| Silence during OTA (ESP32 abort) | 10 s |
| `hello` after `ota_ok` (Pi waits) | ≤ 10 s |
| `ota_confirm` deadline (ESP32) | 30 s after boot |
| v2: `sent` after `send` | ≤ 100 ms (unicast: after the MAC ACK or its failure) |
| v2: `peers`, `status`, `mesh_config` reply | ≤ 200 ms |
| v2: unsolicited `status` | every 5 s |
| v2: peer `lost` | after `peer_timeout_ms` without any frame from it |

## 7. Conformance

- **Track B** ships `tests/fake_esp32.py`, a device-side simulator of this contract (including NAK/timeout/sha mismatch
  modes) for pytest, and `esp32ctl` with `--port` and `--no-gpio`, so it runs on the laptop against a real ESP32 over USB.
- **Track C** proves conformance by running Track B's `esp32ctl` from the laptop over USB (`--no-gpio`):
  `info`, `ping`, `set_id`, a full `flash`, a corrupted image (rejected with `sha256`, the old fw keeps running), and an
  unconfirmed image (rolled back after 30 s).
- **Integration point (laptop, no Pi):** C's firmware + B's `esp32ctl` over USB. Then track A wires the `esp32` role on drone1.

---

## 8. Mesh (v2)

### 8.1 Pi → ESP32

| Command | Fields | Reply |
|---|---|---|
| `mesh_config` | `channel` (1–13), `tx_power_dbm` (2–20), `state_hz` (1–10), `state_max_age_ms` (100–5000), `peer_timeout_ms` (1000–10000), `announce_ms` (200–5000). Every field optional | `{"evt":"mesh_config", ...the effective values}`. **Not stored in NVS**: `swarm-comm` sends it after every `hello`. Out of range → `bad_arg` |
| `send` | `to` (peer id, or `"*"` = all), `data` (JSON object, serialized ≤ **180 bytes**), `rid` (optional) | `{"evt":"sent","rid":..,"seq":S,"ok":true|false,"reason":null|"no_peer"|"tx_fail"|"too_big"|"queue_full"}`. A unicast `ok` = MAC-level ACK; a broadcast `ok` = transmitted |
| `set_state` | `data` (JSON object, ≤ 180 bytes) | **No reply** (it may come at 5–10 Hz). Errors only (`bad_arg` / `too_big`). The firmware broadcasts the latest state every `1/state_hz` s; with no `set_state` yet, it broadcasts nothing. **Staleness rule:** when the last `set_state` is older than `state_max_age_ms`, the firmware **stops broadcasting** the state until the next `set_state`, and counts each skipped broadcast in `status.state_stale`. So if the Pi or `swarm-comm` dies, peers never keep receiving an old state as if it were current. The Pi must therefore repeat `set_state` faster than `state_max_age_ms` |
| `peers` | – | One or more lines: `{"evt":"peers","part":P,"parts":N,"peers":[{"id":..,"mac":..,"rssi":..,"last_seen_ms":..,"state":"active"|"lost"}],"rid":..}`. Every reply is numbered: `part` 1..N and `parts` N, **including a table that fits in one line** (`"part":1,"parts":1`; an empty table: `"peers":[]`). See §8.1a |
| `status` | – | the same as the unsolicited `status` below |

**Firmware defaults** (used until `mesh_config`, and when no Pi is attached):
`channel` 1, `tx_power_dbm` 8, `state_hz` 5, `state_max_age_ms` 500, `peer_timeout_ms` 3000, `announce_ms` 1000.

**TX power is quantised by the radio driver (user decision, 2026-12-06).**
- `tx_power_dbm` 2–20 is the accepted *request*. The `mesh_config` reply and `status.tx_power_dbm` report the
  **effective** value, read back from the driver as whole dBm.
- **The mapping depends on the board** (module and RF calibration), not only on the firmware. Measured with ESP-IDF
  5.5.3, request → effective in dBm:

  | Request | DOIT DevKit V1, WROOM-32, PCB antenna (boards A/B, 2026-12-05) | ESP32-DevKitC, WROOM-32U(E), external antenna (boards U1/U2, 2026-12-08) |
  |---|---|---|
  | 2 | 0 | 2 |
  | 8 (default) | 7 | 7 |
  | 16 | 15 | 15 |
  | 20 | 18 | 19 |

  The firmware README and the F4a evidence have the full tables. Other boards may round differently again.
- The Pi uses the reported value, never the requested one.

### 8.1a `peers` in several lines (user decision, 2026-12-04)
The peer table holds up to 16 entries of about 100 bytes each, so one line of 512 bytes or less (§2) holds only about 4 of
them. The reply is therefore split into parts:
- Every line has `part` (1..N) and `parts` (N). The ESP32 fills each line with as many peers as fit.
- All the parts come from **one snapshot** of the table, taken when the command is handled. They are sent back-to-back,
  in order, and each carries the request's `rid` when one was given.
- Order: active peers first, then lost peers, most recently seen first.
- **The Pi** collects `part` 1..N for one `rid`. A missing, duplicated or out-of-range part means the reply is
  incomplete. The Pi then discards it and asks again.

### 8.2 ESP32 → Pi (unsolicited)

| Event | Fields | When |
|---|---|---|
| `rx` | `from` (peer id), `to` (`"*"` = a broadcast, or our own id = sent only to us; the same meaning as `send.to`), `mac`, `rssi`, `seq`, `data` | each message received from a peer (unicast to us, or broadcast) |
| `peer_state` | `from`, `mac`, `rssi`, `age_ms` (time since the peer sent it), `data` | each state broadcast received, **at most `state_hz` per peer** (the newest wins; older ones are dropped) |
| `peer` | `from`, `mac`, `state` (`"joined"`\|`"lost"`) | a peer appears, or isn't heard for `peer_timeout_ms` |
| `status` | `peers` (count), `tx_ok`, `tx_fail`, `rx`, `uart_drops`, `state_stale`, `channel`, `tx_power_dbm`, `uptime_ms`; optional `time_offset_ms` (the mesh time base, once implemented); v2.1: `uwb` (§12) | every 5 s |
| `range` | **not used.** v2.1 sends the batched `ranges` instead (§12) | – |

- Every field in §8 uses the v1 framing rules (§2): one JSON object per line, ≤ 512 bytes, `snake_case`.
- `data` is opaque to the firmware: it is forwarded as it is.

### 8.2a Clarifications (Track F questions, answered 2026-12-04)
- **The mesh during an OTA:** from `ota_begin` until `ota_ok`/`ota_error`/`ota_aborted`, the mesh is **paused**. There
  is no radio TX and there are no mesh UART events, and every §8.1 command gets `{"evt":"error","reason":"busy","cmd":..}`.
  After `ota_error` or `ota_aborted` the mesh resumes; after `ota_ok` the ESP32 reboots anyway.
- **`mesh_config` consistency:** `peer_timeout_ms` must be ≥ 2 × `announce_ms`. Otherwise peers flap, and the reply is
  `bad_arg` with `field: "peer_timeout_ms"`. Nothing is changed in that case.
- **`peer_state` gate:** "at most `state_hz` per peer" uses the **receiver's own** `state_hz`.

### 8.3 Identity in the mesh
- A peer's id is its NVS `id` (`set_id`, v1). **The mesh sends nothing until the id is set:** a drone with `id: ""`
  doesn't announce, and `send`/`set_state` return `bad_arg` with `field: "id"`.
- Ids must be unique in the swarm (`DRONE_1` … `DRONE_5`, from the inventory). A second peer announcing an id that's
  already known **and active**, from another MAC, is reported as an `error` event (`reason: "dup_id"`), and its frames
  are ignored. If the known peer with that id is **`lost`**, the new MAC **replaces** it (a board swap): a `peer`
  `joined` event with the new `mac`, and no `dup_id`.

## 9. Link budget (why v2 stays at 115200)
- 115200 baud ≈ 11.5 KB/s in each direction.
- **Budget for iteration 2** (5 drones, ≤ 4 peers):
  - `peer_state` 4 peers × 5 Hz × about 260 B per line ≈ 5.2 KB/s;
  - plus messages, `status` and replies: well under 70 % of the link.
- So **v2 keeps 115200**, which keeps `esp32ctl`, OTA and recovery unchanged.
- **Rules that keep it safe:**
  - `data` ≤ 180 bytes;
  - `state_hz` ≤ 10 (default 5);
  - the firmware drops older `peer_state` lines when its UART TX queue is over 75 % full and counts them in `uart_drops`. It
    **never drops `rx` or `sent`**.
- **Reserved for later** (10–20 Hz swarm awareness, spec Appendix A): a session baud switch,
  `{"cmd":"link_baud","baud":460800}` → `{"evt":"link_ready","baud":B'}`, with the same handshake as `ota_begin`. The
  ESP32 drops back to 115200 after 3 s without a valid line from the Pi, so `esp32ctl` always finds it at 115200. Not
  implemented in v2.

## 10. Firmware-internal requirements (not on the UART, binding for Track F)
- **The ESP-NOW frame** carries a magic or version byte, a message type, the sender id and a sequence number. Frames
  from other firmware are ignored.
- **Byte order (project-wide rule, user 2026-12-07):** every multi-byte field in every binary format of the swarm is
  **little endian**, the low byte first: the OTA frame (§5.3), the ESP-NOW air frame and its payloads, and the UWB
  frames and payloads ([uwb_ranging.md](uwb_ranging.md) §3.1, §4). New binary formats follow the same rule.
- **Message types 0x10–0x1F are reserved for UWB:**
  - a ranging schedule (time slots);
  - a ranging request/response;
  - a range report.
- **A time base:** the peers share a clock (beacon or announce based). It's needed later for scheduled ranging and is
  reported in `status` once implemented (an optional `time_offset_ms`).
- **Separate modules:** the UART link, the mesh, the peer table, the time base, and `ranging` (an empty implementation in
  v2). *(Superseded by v2.1, §12: UWB uses `uwb_config`, `uwb_status`, the batched `ranges` event and `status.uwb`; `range` stays unused.)* The original proposal was a `range` event (§8.2) with proposed fields `peer`, `distance_m`,
  `quality`, `ts_ms`.
- **ESP32 pins for the UWB module** (final since 2026-12-06: UWB contract §2, decision G-P1; the registry is
  `docs/architecture/PORTS_AND_IDS.md`):
  - one SPI bus (VSPI: GPIO18 SCK, GPIO19 MISO, GPIO23 MOSI, GPIO4 CS);
  - IRQ on GPIO34 (input-only is fine);
  - RST on GPIO27;
  - UART2 on GPIO16/17.

  Never a strapping pin (GPIO0/2/5/12/15).
- **RF** (spec Appendix A): a fixed channel at a band edge (default 1) and reduced TX power (default 8 dBm). Both are
  configurable through `mesh_config`.
- **No ESP-NOW encryption in v2.** It is a later option (the PMK/LMK peer limits apply).

## 11. Compatibility and conformance (v2)
- **Pi side (`swarm-comm`, `esp32ctl`):**
  - accept `proto` 1 and 2;
  - with `proto` 1 or without `"mesh"` in `caps`, `swarm-comm` reports `degraded` ("firmware without mesh") and
    serves no mesh commands;
  - `esp32ctl` uses only v1 messages.
- **Firmware v2** answers every v1 command exactly as in §4–§5. Track F's v1 conformance tests must still pass.
- **Conformance for v2:**
  - Track E extends `tests/fake_esp32.py` with §8 (two fake peers, `rx` with `to`, `peer_state`, `lost`, `sent` failures, `uart_drops`, `peers` in numbered parts, including a lost part);
  - Track F proves the firmware against the host simulator (§8 logic) and on two real boards (plan N6 acceptance).

## 12. UWB ranging (v2.1)

- **The normative text is [uwb_ranging.md](uwb_ranging.md) §6.** This section only summarises it.
- `caps` contains `"uwb"` once the DW3000 has answered with the right DEV_ID since boot.
- **Pi → ESP32:**
  - `uwb_config` (not stored in NVS; `swarm-comm` sends it after every `hello`);
  - `uwb_status`.
- **ESP32 → Pi:**
  - `ranges`, a batched line at `report_hz` ≤ 5. It is droppable, like `peer_state`;
  - `status` gets a `uwb` object.
- **Without a module** (`state: absent`), every v2 behaviour is unchanged, and `uwb_config` replies `error`/`no_uwb`.
- During an OTA, UWB is paused like the mesh (§8.2a).
- **Link budget** (adds to §9): about 1.5 KB/s at 5 Hz with 4 peers, about 58 % of the link in total.
