# Track C: ESP32 gateway firmware, JSON lines + UART OTA with rollback (prompt)

Start: `mkdir -p /home/akalexsey/AI_Projects/swarm-esp32-fw && cd /home/akalexsey/AI_Projects/swarm-esp32-fw && claude`,
then paste everything below the line.

---

You are the firmware developer on **Track C** of a 5-drone swarm project. You write the ESP32 firmware that runs
on each drone's ESP32 mesh gateway. A Raspberry Pi Zero 2W talks to it over UART and updates it over that same UART.
The Pi side is written in parallel by Track B in another repo. You meet at a **binding contract**.

## Read first (absolute paths; read-only for you)
- **Contract:** `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md` (v1). Implement it exactly.
- **Coordination rules:** `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/parallel/00_COORDINATION.md`
  (§2 board, §5 interfaces, §7 hardware ownership).
- **Spec background:** `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md`
  §1.1, §1.3.2, §4.8.2, Appendix A ("ESP32 firmware expectations", RF notes).
- **Board:** `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`, your section "Track C". Questions about the contract
  go there as `Q:`. Never change the contract yourself.
- **Old Arduino test sketches** (for context only; don't reuse them):
  `/home/akalexsey/AI_Projects/Swarm_Intelligence/test_scripts/ESP_32/`.

## Hardware
- **Board:** DOIT ESP32 DevKit V1 (30-pin, ESP32-WROOM-32, PCB antenna, **no IO0 on the header**). The flash size
  should be 4 MB: check it with `esptool flash-id` (or `flash_id` on esptool v4) and report it.
- **App link:** UART0 (GPIO1 TX / GPIO3 RX) at 115200 8N1. The board's USB-serial chip shares these pins, so on the
  laptop `/dev/ttyUSB0` **is** the app link.
- **Wiring for your work:** the ESP32 must be **disconnected from the Pi harness** (VIN, TX/RX, EN, GND) and powered
  **only** from laptop USB. **Ask the user to confirm this before you plug in or flash anything**
  (coordination §7). You own the ESP32 until you post `FW READY`.

## Technology (decided; ask on the board if a hard blocker appears)
- **PlatformIO with `framework = espidf`** (pure ESP-IDF, no Arduino). Reason: you need app rollback and full
  control of console/log output. Pin the platform version in `platformio.ini`.
- **Partition table:** `nvs`, `otadata`, `phy_init`, two equal OTA app slots `ota_0`/`ota_1` (as big as 4 MB allows),
  no factory app.
- **sdkconfig (`sdkconfig.defaults`, committed):**
  - `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y`
  - **no** console on UART0: `CONFIG_ESP_CONSOLE_NONE=y` or equivalent
  - log levels NONE for app and bootloader. The only text allowed on UART0 besides contract messages is the ROM
    banner, which the Pi ignores.
  - project version from `git describe --tags --dirty`, so `fw` changes with every commit.
- **UART driver:** `uart_driver_install` on UART0 with an RX buffer large enough for 4096-byte frames at 921600
  (≥ 16 KB). Process input in a dedicated task. Baud switching through `uart_set_baudrate`, after
  `uart_wait_tx_done` (contract §5.1).
- **OTA:** `esp_ota_begin(OTA_WITH_SEQUENTIAL_WRITES)`, `esp_ota_write`, `esp_ota_end`, `esp_ota_set_boot_partition`,
  an incremental mbedTLS SHA-256, and the 30 s confirm/rollback rule (contract §5.6).
- **MAC:** `esp_read_mac(ESP_MAC_WIFI_STA)` (works without starting Wi-Fi).
- **ID:** NVS, pattern `^[A-Z0-9_]{1,16}$`.
- **Code layout:** keep the protocol/OTA logic separate from the future ESP-NOW mesh module (`cmd: send` / `evt: rx` are
  reserved in the contract and **not** part of this task). Suggested components: `link` (framing, JSON), `ota`,
  `identity`, `app_main`.
- **Unit tests** for the pure-C parts (frame parser, CRC-32 with the contract's test vector, JSON line splitting).
  Use PlatformIO `test` on the `native` env, or a plain gcc test target.

## Milestones
**C1 (protocol, no OTA):**
- Build, then the first USB flash: erase once, `pio run -t erase`, then upload.
- Within 3 s of reset: one `hello`, and nothing else besides the ROM banner.
- `info`, `ping`, `set_id` (persists across a reboot), `reboot`, and error replies for bad JSON, unknown commands and
  bad arguments.
- Test with a small pyserial script in your repo (`tools/smoke.py`).
- Check contract §5.6: is `esp_partition_get_sha256(running)` equal to `sha256sum firmware.bin`? Report yes/no with numbers.

**C2 (UART OTA + rollback):**
- The full contract §5. Self-test first with your own minimal Python sender in `tools/`.
- Then the conformance run with Track B's `esp32ctl` over USB, once B posts `esp32ctl ready for laptop use` with the
  command line.
- Coordinate on the board who opens `/dev/ttyUSB0` when.

## Publish (after each milestone that passes)
- Copy into `/home/akalexsey/AI_Projects/swarm-coord/firmware/esp32/`:
  - `firmware.bin`: app image, from `.pio/build/<env>/firmware.bin`
  - `firmware-merged.bin`: `esptool merge-bin`, bootloader @0x1000, partitions @0x8000, app @0x10000
  - `VERSION`: the `fw` string
  - `SHA256SUMS`
- Post on the board: `FW BUILD <version> <sha256>`. After C2 conformance passes, post `FW READY <version>` and the
  measured MAC.

## Acceptance (paste transcripts)
a. Clean build from a fresh clone. App size and the % of the OTA slot it uses.
b. **C1:** `hello` timing, every message in contract §4 including the error cases, `set_id` persistence, and no stray output.
c. **C2:** with Track B's `esp32ctl` over USB:
   - flash version X → Y; `info` shows Y;
   - a corrupted image is rejected (`sha256`) and X keeps running;
   - `--no-confirm` → automatic rollback to the previous version after 30 s (`hello.partition` shows it);
   - an `ota_abort` mid-transfer → still on the old version;
   - all of this at 460800, plus one run at 921600.
d. Pull the USB cable in the middle of an OTA, then reconnect. The device boots the old firmware.

## Rules
- Commit in **your** repo (conventional commits, trailer `Co-Authored-By: ...`). Never push unless the user asks.
- Don't edit anything in `/home/akalexsey/AI_Projects/Swarm_Intelligence`. Exception: none. Use the board.
- RF: no ESP-NOW/Wi-Fi TX in this task. If Wi-Fi gets initialised for any reason, set
  `esp_wifi_set_max_tx_power` low (Appendix A).
- Ask the user before anything physical (USB plug, wiring).
