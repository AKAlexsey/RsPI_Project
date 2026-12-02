# ESP32 ↔ Pi UART protocol — contract v1

**Binding for:** Track B (Pi side: `esp32ctl`, `swarm.comm`) and Track C (ESP32 firmware).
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
| `proto` | Protocol version, integer. This document = **1**. |
| `fw` | Firmware version string, ≤ 32 chars. Comes from `esp_app_get_description()->version`; use `git describe --tags --dirty`. |
| `sha256` | SHA-256 of the **running app image**, 64 hex chars. Must equal `sha256sum firmware.bin` of the file that was flashed (see §5.6). |
| `id` | Drone ID, e.g. `"DRONE_1"`, stored in NVS. Pattern `^[A-Z0-9_]{1,16}$`; empty string `""` if never set. |
| `mac` | Wi-Fi STA MAC |
| `partition` | Label of the running partition: `"ota_0"` or `"ota_1"` |
| `ota_pending` | `true` if the running image hasn't been confirmed yet (`ESP_OTA_IMG_PENDING_VERIFY`) |

## 4. Messages (minimum set for M4)

| Direction | Message | Reply / notes |
|---|---|---|
| ESP→Pi | `{"evt":"hello","proto":1,"fw":..,"sha256":..,"id":..,"mac":..,"partition":..,"ota_pending":bool,"reset":"<reason>"}` | Sent **once**, ≤ 3 s after reset, at 115200. `reset` comes from `esp_reset_reason()`, e.g. `"poweron"`, `"sw"`, `"panic"`, `"wdt"`, `"brownout"`, `"ext"`. |
| Pi→ESP | `{"cmd":"info"}` | `{"evt":"info","proto":1,"fw":..,"sha256":..,"id":..,"mac":..,"partition":..,"ota_pending":bool,"uptime_ms":N}` within 500 ms |
| Pi→ESP | `{"cmd":"ping"}` | `{"evt":"pong","uptime_ms":N}` within 200 ms |
| Pi→ESP | `{"cmd":"set_id","id":"DRONE_1"}` | Persists to NVS, then `{"evt":"id","id":"DRONE_1"}`. Invalid → `bad_arg`. |
| Pi→ESP | `{"cmd":"reboot"}` | `{"evt":"rebooting"}`, then `esp_restart()` after the TX buffer drains |
| Pi→ESP | `ota_*` | §5 |

**Reserved for later (not in v1):** mesh traffic `{"cmd":"send",...}` / `{"evt":"rx",...}`, `{"evt":"status",...}`.
Until then, the only unsolicited line the ESP32 sends is `hello` (and the OTA events during an OTA).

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

## 7. Conformance

- **Track B** ships `tests/fake_esp32.py`, a device-side simulator of this contract (including NAK/timeout/sha mismatch
  modes) for pytest, and `esp32ctl` with `--port` and `--no-gpio`, so it runs on the laptop against a real ESP32 over USB.
- **Track C** proves conformance by running Track B's `esp32ctl` from the laptop over USB (`--no-gpio`):
  `info`, `ping`, `set_id`, a full `flash`, a corrupted image (rejected with `sha256`, the old fw keeps running), and an
  unconfirmed image (rolled back after 30 s).
- **Integration point (laptop, no Pi):** C's firmware + B's `esp32ctl` over USB. Then track A wires the `esp32` role on drone1.
