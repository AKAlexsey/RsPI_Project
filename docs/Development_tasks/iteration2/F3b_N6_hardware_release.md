# Track F, F3b: UART v2 hardware acceptance and release

Part of N6, after F1b and F2 laptop review. The binding interface is
[UART protocol v2](../../contracts/esp32_uart_protocol.md); do not edit the contract.
Apply the project developer role, firmware adaptation and verification rules in
[the handover](HANDOVER_Track_F.md). Never push.

## Ownership and prerequisites

- Firmware: `/home/akalexsey/AI_Projects/swarm-esp32-fw`, branch `main`.
- No SSH, drone lock or drone ESP32: another agent is using the drone. The connected spare is independent of it.
- The user connected one spare and requested inspection. It is `/dev/ttyUSB0`, by-id
  `usb-1a86_USB_Serial-if00-port0`: ESP32-D0WD-V3 rev 3.1, MAC `8C:94:DF:8F:36:08`, 4 MB flash.
- Check `fuser` before opening each port; always pass the port explicitly. Stop if it is held or the chip differs.
- A second board requires the user to identify it and confirm no Pi harness is attached. Never substitute the drone
  while another agent owns it. Do not connect board USB and a Pi UART harness simultaneously.
- Run only reviewed sources. Save image version, SHA-256, test commands, exit codes and timestamped output in
  `swarm-coord/handover/F3b_20261204/`. Keep successful and failed evidence.

## 0. Test boards (identified by the architect, 2026-12-04 at 20:02, read-only `esptool flash_id`)

| Board | Port now | Stable path (use this) | Chip | MAC | Flash |
|---|---|---|---|---|---|
| **A** | `/dev/ttyUSB0` | `/dev/serial/by-path/pci-0000:00:14.0-usb-0:5:1.0-port0` | ESP32-D0WD-V3 rev 3.1 | `8C:94:DF:8F:36:08` | 4 MB |
| **B** | `/dev/ttyUSB1` | `/dev/serial/by-path/pci-0000:00:14.0-usb-0:2:1.0-port0` | ESP32-D0WD-V3 rev 3.1 | `8C:94:DF:8F:48:24` | 4 MB |

- Both have a CH340 (`1a86:7523`) with **no USB serial number**, so `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0`
  points to only one of them: the last one plugged in, B since 20:00. **Don't use the by-id path.** Use the by-path
  names, which follow the laptop's USB socket.
- `ttyUSB0`/`ttyUSB1` can swap after a replug. Before any flash, run `flash_id` and check the MAC.
- Neither is the drone's ESP32. That one is `8C:94:DF:60:CD:A4`, wired to drone1 and never touched by Track F.
- The user confirmed both boards are on laptop USB only, with no Pi harness.
- Both boards are now available, so §1 (single board) and the two-board mesh acceptance can both run after the F2
  review.

**Re-check 2026-12-05 at 16:45 (architect, `flash_id`):** same MACs, same sockets, ports free. The `ttyUSB` numbers
**swapped**: A is now `ttyUSB1` and B is `ttyUSB0`. Always use the by-path names.

## 1. Single spare: UART and OTA acceptance

This work is useful with one board; it does not complete the two-board requirement.

1. Build the release environment from a clean committed tree. Preserve two valid app images with distinct firmware
   versions for OTA and rollback; a documentation-only commit may distinguish otherwise equivalent images.
   Record image metadata with `tools/image_info.py`. Do not package or publish a release yet.
2. Flash the release build using the README hardware procedure, including the correct `otadata` handling.
   Run `tools/smoke.py`: v1 commands and timing, NVS ID persistence, JSON-only UART after the permitted ROM banner.
3. Check `proto: 2`, `caps: ["ota","mesh"]`, all mesh command validation, `rid` correlation, unknown-peer failure,
   successful broadcast transmission, state staleness and periodic status. Validate every received line as one JSON
   object, at most 512 bytes including its terminator.
4. Apply channel 13, then restore 1; read effective values back. Check default TX power and a second configured
   value against driver read-back, allowing the documented quantisation (8 dBm request can read back as 7 dBm).
5. Run full OTA transfers at 460800/1024-byte chunks and 921600/4096-byte chunks, alternating the two versions.
   Confirm the stored file hash equals the transmitted image hash after reboot and confirmation.
6. Exercise `tools/ota_send.py` faults `corrupt`, `bad-crc`, `dup`, `skip`, `abort`, `silence`, then `--no-confirm`.
   Prove rollback at approximately 30 seconds; retain the serial connection while awaiting confirmation or rollback.
   Verify OTA pauses radio and mesh UART events and resumes them after abort/error; mesh commands during OTA get
   `busy`. Measure transfer time per frame and explain slowdown above 20% against the README baseline.
7. Leave the reviewed release image running, confirmed and responsive to `info`/`ping`. Re-run smoke after recovery.

## 2. Two spare boards: radio and UART v2 acceptance

Use the F3a hardware procedure for radio measurements and UART v2 commands/events for the F3b end-to-end checks.
The host simulator cannot replace these measurements.

1. Record the second board's port, chip/MAC/flash size and absence of Pi wiring; check both ports are free.
2. Set distinct IDs. Both boards discover one another within twice `announce_ms` after the second starts.
3. Unicast in both directions: match `sent` with MAC ACK outcome and remote `rx`, preserving opaque JSON data.
   Broadcast must produce `sent` and remote `rx`. Check maximum 180-byte data and reject 181-byte data.
4. Sustain state updates for 60 seconds; measure receiver rate, RSSI and loss, including newest-wins gating and state
   staleness. Run on channels 1 and 13, then restore channel 1 and reduced TX power.
5. Make one peer silent for longer than `peer_timeout_ms` (channel isolation is reversible), verify `lost` remains
   in `peers`, restore the channel and verify `joined`. Also test a quick reset and sequence resynchronisation.
6. Exercise duplicate IDs and restore unique IDs. A conflicting active peer is ignored and reported once per
   `(MAC,id)`; replacing a lost peer is allowed.
7. Run OTA with the second board transmitting. Verify no mesh UART events during OTA and recovery after abort/error.
8. Complete a ten-minute soak: no reboot, stable minimum free heap and adequate task stack headroom. The protected
   test build may supply heap/stack telemetry; its evidence does not replace release-build UART v2 checks.
9. Put the release build back on both boards and pass smoke on each. Leave neither board on a meshtest image.

## 3. Release gate

The architect reviews source and evidence. N6 remains pending until both boards pass, including OTA regression.
If the second board is unavailable, record the single-board results and exact remaining work; do not post `FW READY`.

After approval, with a clean committed tree:

1. Re-run the required laptop checks and both firmware builds with zero warnings.
2. Run `make package`; it must reject dirty, stale and meshtest images.
3. Verify `dist/SHA256SUMS`, image version and the tested source revision. Copy `firmware.bin`,
   `firmware-merged.bin`, `VERSION`, `SHA256SUMS` to `swarm-coord/firmware/esp32/` only now.
4. Re-read the board and post `FW READY <version> (N6, proto 2)` in `## Track F` with three lines of evidence.
   Update `STATUS_iteration2.md` and the handover. Track E owns flashing the drone through the Pi.
