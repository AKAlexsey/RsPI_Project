# G2 (U2): DW3000 driver, ESP-IDF HAL and UART v2.1, on boards without a module

Track G. **Separate terminal** (it needs the user: boards, ports, the licence answer):
`cd /home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G && claude`, paste the Track G prompt, then "Do G2".
Base: firmware `main` `7db17bf` (G1 merged; `track/G` is identical).

**Hardware:** two laptop ESP32 boards, both **without** a UWB module (step UH not done). No drone, no module, no
soldering. **Which boards, MACs and ports are used is decided by what is really plugged in** (user, 2026-12-07): the
developer discovers them, names them A and B for this task, and records the mapping in the evidence. MACs or ports
from earlier tasks are not assumptions.

Binding:
- plan §4b U2;
- [uwb_ranging.md](../../contracts/uwb_ranging.md) §2 (hardware) and §6 (UART v2.1); UART contract §12;
- [ESP32_DW3000_integration.md](../../hardware/ESP32_DW3000_integration.md) §1 and §4 (pins, reset, SPI rates);
- [G1_U1_ranging_core.md](G1_U1_ranging_core.md) §7–§9, in particular the HAL rules from G1b: `tx_stamp` exact (Q2),
  events serialised with the mesh tick (Q3), tick ≤ `slot_ms` (Q5).

## 1. Goal
The firmware contains a real DW3000 driver and the ESP-IDF implementation of `sw_uwb_hal_t`, and speaks UART v2.1.
**A board without a module behaves exactly like the release `edad59c`**: state `absent`, no `"uwb"` in `caps`, no
delay to `hello`, no reset loop. That is proven on boards A and B.

The "module present" path (init, TX/RX, timestamps) can't be run before step UH. In G2 it must compile with 0
warnings, be host-tested against a fake DW3000 where possible, and pass review. U3 runs it on real modules.

## 2. Step 0: the licence gate (first, before any driver code)
- Find the official source of Qorvo's DW3000 API (`dwt_*`, "DW3XXX API"). Read its licence: redistribution in this
  repo, modification, any restriction to Qorvo chips, attribution.
- Post the terms on the board (`Q: licence ...`, with quotes and the source URL), then **stop driver work until the
  architect's `A:`**. Tell the user in your terminal that you are waiting for it.
- Meanwhile you may do the parts that don't depend on the driver: Kconfig, the SPI/GPIO port layer, the UART v2.1
  commands and the absent path (DEV_ID only).
- If the licence doesn't allow vendoring, write a **minimal register-level driver** covering only contract §2/§3:
  reset, DEV_ID, PLL/clock init, the channel 9 config, antenna delay, delayed TX, RX window with timeout, timestamps,
  IRQ status. Write it from the DW3000 user manual, not from copied code.

## 3. Structure (`components/uwb_esp/`, Track G)
| Part | Content |
|---|---|
| Kconfig | `SW_UWB_ENABLE` (default y; a build without UWB for U3's ESP-NOW comparison), `SW_UWB_PIN_CS` 4, `SW_UWB_PIN_IRQ` 34, `SW_UWB_PIN_RST` 27, `SW_UWB_SPI_SLOW_HZ` 2 000 000, `SW_UWB_SPI_FAST_HZ` 8 000 000 (max 16 MHz) |
| SPI/GPIO port | VSPI (`SPI3_HOST`), mode 0, SCK 18 / MISO 19 / MOSI 23. Added at the slow rate; re-added at the fast rate only after DEV_ID is right. Reset: GPIO27 **open-drain only**: set level 0, then output-OD, 2 ms, back to input, ≥ 5 ms before SPI. **Never `gpio_set_level(RST, 1)`.** IRQ GPIO34: input, no pull, rising edge |
| Register layer | Pure C over a small SPI-transfer vtable, so the host tests can run it against a **fake DW3000** (right DEV_ID, `0x00000000`, `0xFFFFFFFF`, garbage) |
| DW3000 driver | Vendored (after `A:`) or minimal. Channel 9, preamble 64, PRF 64 MHz, 6.8 Mbit/s, code 9 (contract §2); antenna delay from `uwb_config`; the reference TX power for the channel. **Never a TX power boost** |
| HAL | `sw_uwb_hal_t` on the driver: `tx_at`, `tx_now`, `rx_window`, `rx_off`, `now_dw`, `tx_stamp` (**exact**: low 9 bits cleared plus the TX antenna delay), the mesh-ms ↔ DW-time mapping |

**Threading:** the engine and the bridge belong to the **mesh task** (`sw_ranging` lives inside `sw_mesh`). The ISR
only notifies the mesh task, which already sleeps in `ulTaskNotifyTake`. The task then reads and clears the DW3000
status over SPI and calls the engine's events. Nothing calls the engine from the ISR or from another task (G1b Q3).

**Boot flow** (plan §4b U2), **one attempt**:
1. reset;
2. DEV_ID at the slow rate;
3. `0xDECA0302` → init → `ready`; anything else → `absent`.

No retry loop, no `abort()`, and no `ESP_ERROR_CHECK` on a path a missing module can reach. Detection must not delay
`hello`. With `absent`: no IRQ handler installed (GPIO34 floats without the module's pull-down), and no SPI traffic
after the check.

## 4. UART v2.1 (contract §6; `components/link/` and `src/` are shared: small blocks marked `/* track G: U2 */`)
- `uwb_config`: every field optional, validated by `sw_uwb_cfg`, `bad_arg` with `field`, the reply has the effective
  values, nothing stored in NVS. With `absent`: `{"evt":"error","reason":"no_uwb"}`.
- `uwb_status` → `{"evt":"uwb_status", ...}` with the §6.3 object.
- `status` (every 5 s) gets the `uwb` object; `caps` gets `"uwb"` only once DEV_ID was right since boot.
- During an OTA, UWB is paused like the mesh.
- The `ranges` line is **U4**, not G2.
- Host tests in the style of `test/test_uart_v2.c`: the new commands, the absent path, `bad_arg` per field, and the
  worst-case `status` line with the `uwb` object still ≤ 512 B.
- The existing tools (`smoke.py`, `smoke_v2.py`, `pair_v2.py`) must pass **unchanged**. If one of them rejects the new
  field, that is a finding: report it, don't edit the tool silently.
- New tool `tools/uwb_check.py` (one board):
  - checks `caps`, `uwb_status`, `status.uwb.state`, and `uwb_config` → `no_uwb`;
  - measures boot-to-`hello` over N port-open resets, reporting the median and the maximum.
  - Add a fake-UART test for it to `make tools-test`.

## 5. Hardware procedure (boards A and B, no module)
1. Ask the user to plug in both boards. List the ports (`/dev/serial/by-path/`), check `fuser` on each, post
   `BOARDS IN USE by Track G (G2)` on the board, then read each board's MAC, firmware version and id
   (`tools/devinfo.py`). Name them A and B, and write the table (name, MAC, by-path port, firmware, id) into
   `INDEX.txt`. Port names can change on re-plug: re-check the MAC whenever a port reappears.
2. **Baseline on the release `edad59c`:** if a board runs something else, flash `edad59c` first (from
   `swarm-coord/firmware/esp32/`, `SHA256SUMS` checked). Boot-to-`hello`, 20 resets per board.
3. Flash the candidate on both boards (README "Hardware procedure", always with an explicit `--upload-port`).
4. Run the acceptance (§6).
5. **Restore** each board to what step 1 recorded: firmware (the release `edad59c` from `swarm-coord/firmware/esp32/`,
   `SHA256SUMS` checked) and id. Post `BOARDS FREE` with the devinfo output.

Never touch the drone's ESP32. Never connect a module.

## 6. Acceptance (evidence in `swarm-coord/handover/U2_<date>/` with `INDEX.txt`)
1. `make test`, `make fuzz`, `make sim-check`, `make tools-test` green; counts not lower than G1 (make test 8,443,786;
   make fuzz 31,356,268; sim-check 23 PASS). Coverage of the new pure-C parts ≥ 95 %.
2. pio `esp32dev` and `esp32dev_meshtest`: 0 warnings; RAM/flash reported against `edad59c`.
3. `smoke.py` and `smoke_v2.py` pass unchanged on each board; `pair_v2.py` passes on A+B.
4. `status.uwb.state` = `absent`, no `"uwb"` in `caps`, `uwb_config` → `no_uwb`, `uwb_status` answers.
5. Boot-to-`hello` median within **50 ms** of the `edad59c` baseline, on each board.
6. OTA X↔Y and the `--no-confirm` rollback pass (README procedure).
7. A 10-minute soak on each board: no reset (`uptime` monotonic, no new `hello`), heap stable.
8. Review checklist: `grep` shows no `gpio_set_level` of the RST pin to 1; no TX-boost setting; no `ESP_ERROR_CHECK` on
   the detection path.
9. The README "UWB ranging" section gets the driver, the pins/Kconfig, the boot flow and the threading.
10. Rebase on `main`, then `READY: track/G <sha> (G2, U2)` with one line per item.

## 7. Out of scope
Real ranging on modules (U3, U4), the `ranges` line (U4), calibration (U3), the Pi side (U5, Track E).

## 8. G2a review (architect, 2026-12-07): approved for G2b
Reviewed `track/G` `292b134` (base `7db17bf`, 8 commits). **U2 is not done:** nothing has run on an ESP32.

**Architect rerun on a clean clone:** `make test` 9,062,694 / 0 failures; `make fuzz` 31,962,386 / 0; `make sim-check`
23 PASS (the one `FAIL` line in the log belongs to the passing negative test); `make tools-test` rc 0; pio
`esp32dev` and `esp32dev_meshtest` 0 warnings (release RAM 84,180 B, flash 692,507 B). The vendored files and the
Qorvo licence text are byte-identical to `br101/dw3000-decadriver-source` `67dfbb7`.

**Read:** `uwb_esp.c`, `sw_uwb_node.c`, `sw_dw_drv.c`, Kconfig, CMake, `src/` wiring, the UART diff.
**Not read:** `sw_dw_reg.c`, `uwb_check.py`, the tests, the vendored sources (their "no unbounded wait" claim rests on
the developer's analysis and the `AUTO_PLL_CAL` guard). Coverage was not rerun.

**Blockers:** none.

**Before U3 (not before G2b):**
1. `smoke.py`, `smoke_v2.py`, `pair_v2.py` compare `caps` exactly (developer's finding): they will reject a board with
   a module.
2. TX power words and PG delay (`sw_dw_drv.h:35-37`) were checked only against a third-party mirror. Confirm against a
   Qorvo source before any module transmits.
3. The contract names no SFD; the code uses the Decawave 8-symbol one (`sw_dw_drv.c:129`). Add it to the contract.
4. A module that dies reading zeros with IRQ low is not marked `error` (`sw_dw_drv.c:243` tests only all-ones).

**Later (U4):** with a module, `status` exceeds the 320 B that the `sent` budget assumes. Accepted for G2.

**Nits:** the README "Pin plan" is stale. An absent board differs from `edad59c` electrically: one 2 ms low pulse on
GPIO27, and GPIO4/18/19/23 end with internal pull-ups. Accepted.

**Developer questions:** `deca_ull.h` under ISC: accepted, its licence text is kept.

## 9. G2b: what remains
§5 and §6 items 3–7 and 10, on `292b134`. Boot-to-`hello`: `tools/uwb_check.py --port P --baseline --boots 20` on
`edad59c`, then `--baseline-median <ms>` on the candidate. drone1's ESP32 is on the same mesh: power it off during the
board tests, or agree it with Track E.

## 10. User decision 2026-12-07: G2b in two steps (amends §5 "Never touch the drone's ESP32" and §7)
Drone1 is available over SSH. Its ESP32 may be flashed **through the Pi only** (`make flash`, `esp32ctl`). No module
anywhere. The FC (own supply), the servo with its BEC and the ToF array are connected: **no arming, no FC writes, no
servo command, no reboot.**

**Before any port or drone use:** no other agent is on an ESP32 or drone1 (ports free, lock free, board read), and
Track G posts `BOARDS IN USE` / `DRONE1 RESERVED`. The reservation is the drone lock, held for the whole step.

**Step 1, boards A/B (§5, §6).** drone1's ESP32 is on mesh channel 1 and would corrupt the results. While step 1 runs:
`swarm-comm` stopped and the ESP32 held in reset (EN, GPIO23) with a time limit, so it releases by itself. Afterwards
restore both and check `esp32ctl info` and the services.

**Step 2, drone1 (only after the architect has reviewed step 1):**
1. Record the state (`esp32ctl info`, services, `verify`).
2. `make flash HOST=drone1` with the candidate image, under the lock.
3. Check: new `fw`, no `"uwb"` cap, `status.uwb.state` = `absent`, `uwb_config` → `no_uwb`; `swarm-comm` healthy;
   mesh both ways with a laptop board on `edad59c`; `verify` 0 FAIL; `fc` and `tof` services unaffected; EN reset
   survived; the 10-minute soak.
4. **Restore `edad59c`** (the candidate is not a release) and prove it with `esp32ctl info` and `verify`.

## 11. G2b step 1 result (architect, 2026-12-07): passed
`track/G` `292b134` on boards A/B, no module. Evidence `swarm-coord/handover/U2_20261207/g2b_step1/`. §6 items 3–7 and
10 met. Boot-to-`hello` 589.6 ms against 563.4/563.8 ms on `edad59c` (+26 ms, limit 50; cause not investigated).
Boards restored to `edad59c`; drone1 restored; lock released.

Checked by the architect: image checksum, return codes, restore state on drone1, state-window frame counts against the
`edad59c` reference. The individual test logs were spot-checked, not read in full.

Accepted limits: heap was measured with the `meshtest` image, which does not start UWB (the absent path is one-shot).
Deviation: `swarm-comm` was not stopped (drone1 `sudo` needs a password; the permission system denied the Ansible
`become` route). Holding EN alone kept the ESP32 off the air.

Open: the README "UWB ranging" still says nothing has run on an ESP32. The merge into firmware `main` waits for the
user's OK.

**Step 2 image** (identical binary): `…/g2b_step1/images/firmware.bin`, `292b134`, 692,912 bytes, sha256
`37df821759339b15f6178a8cb6af43675755438703165e46a812198329a6b237`.

## 12. G2b step 2 result and U2 approval (architect, 2026-12-07): passed
`292b134` on drone1, flashed and restored by the user with `make flash`. Evidence
`swarm-coord/handover/U2_20261207/g2b_step2/`.

- **`verify`:** 118 PASS, 3 WARN (UWB, no module), 0 FAIL: before the flash, on the candidate, and after the restore.
- **On the candidate:** fw/id/MAC right, no `"uwb"` cap, `status.uwb.state` `absent`; `swarm-comm` 0 errors, 0
  restarts; mesh with board B (`edad59c`) both ways, unicast and broadcast all delivered; one EN reset recovered by
  itself; 10-minute soak, no restart, `tx_fail` 0, `uart_drops` 0; `fc` and `tof` unaffected.
- **Not testable on drone1** (`swarm-comm` owns the UART): `uwb_status`, `uwb_config` → `no_uwb` (both passed on boards
  A/B with the same image) and the running sha256 (the Pi's flash record matches the image).
- **Restored:** drone1 on `edad59c` (image sha256 `6f4e0b71…`), `inventory/collected/drone1.yml` unchanged again.

**U2 APPROVED** on `track/G` `292b134`. The module-present path is unproven until U3. **Merged** into firmware `main`
(`--ff-only`, user OK, 2026-12-07), not pushed.

**Carried to G3:** §8 items 1–4; the stale README "UWB ranging" sentence.

**Seen on drone1, not tied to this firmware, not investigated** (for tracks D and E): all five ToF sensors stale once
for under 1 s (18:53:02); FC battery `remaining_pct` 67 → 0 at about 24.9 V; PreArm "Compass 1 not healthy" and
"RC not found".
