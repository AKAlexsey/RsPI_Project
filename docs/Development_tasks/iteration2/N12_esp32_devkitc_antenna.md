# N12: ESP32-DevKitC with external antenna, and flashing through the ROM bootloader

> **Status 2026-12-09: E3 DONE, merged into `RON_GEHECNC` `372ca0c`** (not pushed). drone1's ESP32 is **U1**
> (`90:15:06:94:C4:BC`, id `DRONE_1`); **U2** (`90:15:06:94:C0:C4`, id `SMOKE_U2`) stays on the laptop.
> Phase 2 evidence (`swarm-coord/handover/E3_20261208/rerun_*`):
> - ROM-bootloader flash from the Pi (about 40 s), the next flash run skipped;
> - erase recovery: the id came back empty, and the role restored `DRONE_1`;
> - `uart_ota` works on the board;
> - mesh both ways with U2;
> - setup 2nd run `changed=0`; verify 119 PASS / 3 WARN (UWB) / 0 FAIL.
>
> Step 5: a power-on of Pi + ESP32 (2026-12-09) booted the ESP32 into its app (`link up` 1 s after `swarm-comm`
> started); GPIO23/24 are inputs, high. The `gpio=24=ip,pu` fallback is **not needed**. A warm `sudo reboot` doesn't
> reset the ESP32, so the power-on is the stronger case. Open items are in README "Known Issues".

Architect plan, 2026-12-08. Binding:
- plan [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N12;
- spec [01_Ansible_automation.md](../01_Ansible_automation.md) §1.1, §1.2, §4.8 (`esp32ctl`, the flash sequence), and
  §12 M4 ("repeat with the bootloader method once the DevKitC boards are installed");
- the UART contract [esp32_uart_protocol.md](../../contracts/esp32_uart_protocol.md) §1 and §4.

## 1. What changes, and what doesn't

| | Today (drone1) | After N12 |
|---|---|---|
| Board | DOIT DevKit V1, ESP32-WROOM-32, PCB antenna, **no IO0 pin** | **ESP32-DevKitC with WROOM-32U/32UE**, u.FL connector + 2.4 GHz external antenna, **IO0 on the header** |
| Pi wiring | TX/RX (GPIO14/15), EN ← GPIO23 via 1 kΩ, GND, power | the same **plus IO0 ← Pi GPIO24 (pin 18) via 1 kΩ** |
| Firmware | `edad59c` | **the same image.** No board-specific firmware: same chip, and the antenna needs no software switch |
| Flashing through the Pi | `uart_ota` only. A blank or broken ESP32 needs the laptop USB first | **`bootloader` method:** the Pi drives IO0 and EN and runs `esptool` against the ROM bootloader. A blank or broken ESP32 is recovered **from the Pi**. `uart_ota` keeps working as the second method |
| UWB | not affected | the same pins (CS 4, IRQ 34, NRSTn 27, SPI 18/19/23). Future UWB modules can go on these boards |

**Code state** (checked 2026-12-08): the `bootloader` method is only scaffolded. These exist:
- `esp32_flash_method`, `esp32_boot_gpio: 24` and `METHOD=` in the Makefile;
- `app/swarm/esp32/settings.py` `METHODS`;
- `gpio.reset(..., boot_line=...)`;
- the role default for the merged image.

But `esp32ctl bootloader`, and `flash`/`mac` with this method, stop with "bootloader method not implemented yet"
(`app/swarm/esp32/cli.py:35, 203-206`). The `esp32` role doesn't write it either.

**Names:** the user has **3 new boards** (2026-12-08): **U1, U2, U3** ("board U" below means any of them).
- **U1** goes into drone1 (H2).
- **U2** stays on the laptop as the external-antenna mesh peer.
- **U3** is a spare: for the second Pi (drone2), or a UWB board.

Mark each board physically with its name and record its MAC in F4a. The old drone1 board becomes laptop **board C**
after the swap.

## 2. Parts, owners and when they can run

| Part | Owner | Needs | Can start |
|---|---|---|---|
| **E3 phase 1:** bootloader method in `esp32ctl` + role, tests | Track E (`swarm-wt-E`, `track/E`) | laptop only | **now** |
| **F4a:** U1 and U2 acceptance on the laptop | Track F (`swarm-esp32-fw`, `main`) | **H1** (user) | after H1 |
| **F4b:** RF survey: external antenna against PCB antenna | Track F | H1, board A, a power bank or a long USB cable | after F4a; any time later |
| **H1:** antenna on board U, then board U to laptop USB | **user** | – | whenever you like |
| **H2:** swap drone1's ESP32 for board U + the IO0 wire | **user** | F4a passed, E3 phase 1 approved, drone1 lock free | after both |
| **E3 phase 2:** bootloader method on drone1 | Track E + user (`sudo`) | H2 | after H2 |

**In parallel with the other work:**
- **D4** (Track D): independent code. Its phase 2 and E3 phase 2 both need drone1, so book them in different slots
  with the lock. **Don't do H2 while D4 phase 2 is running.**
- **G3a** (Track G): laptop only, no conflict. It changes `tools/smoke*.py`/`pair_v2.py` (the `--uwb` flag) on
  `track/G`. F4 uses those tools as they are on `main`, and **writes only new tools** (`tools/rf_survey.py`).
- **G3b** (Track G): needs boards A/B and drone1's ESP32 off the air. That rule applies to board U once it's on
  drone1. Book laptop ports on the board (`BOARDS IN USE`); board U has its own by-path port.

## 3. User steps

### H1: U1 and U2 on the laptop (any time before F4a; no track needs them before that)
1. **Screw the antennas on first.** Never power a board U without its antenna: transmitting into an open u.FL
   connector can damage the radio.
2. Plug **U1 and U2** into the laptop USB (a hub is fine), plus **board A** (a PCB-antenna reference for F4b). U3
   stays in the box.
3. Tell the architect, or post on the board: `H1 done`, with the printed model (e.g. "ESP32-DevKitC-32UE").

### H2: swap drone1's ESP32 (only after F4a passed and E3 phase 1 is approved; not during D4 phase 2)
1. Power drone1 **off**: battery and any supply.
2. Unplug board U from the laptop. **Never connect its USB while it is wired to the Pi** (contract §1).
3. Remove the old board (the DOIT, later board C). Wire board U exactly like it: Pi TX GPIO14 → ESP32 RX0 (GPIO3),
   Pi RX GPIO15 ← ESP32 TX0 (GPIO1), Pi GPIO23 → 1 kΩ → EN, GND, and the same power as before.
4. **New wire:** Pi **GPIO24 (pin 18) → 1 kΩ → ESP32 IO0.**
5. Antenna on, mounted away from the ELRS antenna (≥ 10–15 cm, not parallel; spec Appendix A).
6. Power on. Tell the architect: `H2 done`. E3 phase 2 starts.

The old board goes back on the laptop as **board C**, a spare mesh peer. It's also a candidate for your second-Pi
idea.

## 4. Prompt: E3 (Track E), the bootloader flash method

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-E && claude --agent developer`, then paste from here to the end of §4.

---
You are Track E's developer (iteration 2). Task **E3**: implement the ESP32 `bootloader` flash method. The working
branch is **`RON_GEHECNC`**: run `git fetch . RON_GEHECNC:RON_GEHECNC 2>/dev/null; git rebase RON_GEHECNC` first.
Then `make lint && make test`, and record the counts.

**Read:**
- this file;
- `Track_E_ToF_Comm_API.md` (your files and rules);
- spec §4.8 and §12 M4;
- `app/swarm/esp32/` (`cli.py`, `gpio.py`, `settings.py`, the `uart_ota` flash path);
- `roles/esp32/`, `playbooks/esp32_flash.yml`, `docs/INSTALL.md` §1.

**Phase 1 (laptop only):**
1. **`esp32ctl bootloader`:**
   - IO0 low → EN low 100 ms → EN high → wait 50 ms → **keep IO0 low until the command exits** → release both
     (inputs);
   - prove the ROM is listening with `esptool --before no-reset --after no-reset chip-id`.
2. **`esp32ctl mac`** (method `bootloader`): enter the bootloader → `esptool … read-mac` → release → EN pulse → print
   the MAC.
3. **`esp32ctl flash <merged.bin>`** (method `bootloader`):
   - stop every service with `esp32_uart` in `devices`;
   - enter the bootloader, then run
     `esptool --chip esp32 --port {{ esp32_uart_device }} --baud {{ esp32_flash_baud }} --before no-reset --after no-reset write-flash 0x0 <merged.bin>`
     (spec §4.8);
   - release IO0 → EN pulse → wait for `hello` → check `info` (`fw`);
   - restart the services **in a `finally`**, even on failure;
   - if the high baud fails, retry **once at 115200**;
   - exit non-zero with a clear message.
4. **`esp32ctl flash --erase <merged.bin>`:** `erase-flash` first. This is for a blank or bricked board. Without
   `--erase`, NVS survives, and with it the drone id.
5. **Role `esp32`:**
   - method `bootloader` uses `esp32_merged_firmware_local` and the same sha256 skip (`flashed.sha256`);
   - it collects the MAC into `inventory/collected/<host>.yml`;
   - **it sets the NVS id to `drone_id` when `info.id` differs** (a new board starts with an empty id), idempotently.
     If the role already does this for `uart_ota`, reuse it.
   - `uart_ota` behaviour stays byte-for-byte the same (regression tests).
6. **At rest both lines are released.** Add a `verify.yml` row that is read-only: GPIO23/24 not requested by any
   process (`gpioinfo`), or the equivalent libgpiod v2 call.
7. **Tests (fake GPIO + fake `esptool` subprocess):**
   - the exact line timeline and timings;
   - the exact `esptool` argv;
   - the retry at 115200;
   - services restarted on every failure path;
   - `--erase`;
   - id set only when it differs;
   - the `uart_ota` regression;
   - `bootloader` method on a board without IO0 wired → a clear "no ROM response" error, not a hang.
8. `make lint` 0, `make test` green (counts before and after). Post `STATUS: E3 phase 1 done (laptop)`. **Stop.**

**Phase 2 (drone1, after the user's `H2 done`; one `flock`, `DRONE1 RESERVED`, the user runs `sudo` steps):**
1. `inventory/host_vars/drone1.yml`: add `esp32_flash_method: bootloader` in a `# track E: N12` block.
2. **Flash and identity:**
   - `make flash HOST=drone1 FORCE=1`: flashed through the ROM;
   - `esptool` shows a new MAC; `info` shows `fw edad59c`, id `DRONE_1`;
   - the MAC is in `collected/drone1.yml`.
3. A second `make flash HOST=drone1` → skipped (sha unchanged).
4. **Recovery proof:** `esp32ctl flash --erase` with the release image → the board comes back; the role resets the id.
5. **Pi reboot** (the user runs `sudo reboot`) → the ESP32 runs the app, not the ROM: `hello` arrives and
   `swarm-comm` is healthy. This proves GPIO24 doesn't hold IO0 low at Pi boot.
   - **Why it can fail:** at Pi boot GPIO24 defaults to an input with the **internal pull-down** (BCM 9–27). Through
     the 1 kΩ wire it fights the DevKitC's IO0 pull-up. Also measure IO0 at rest with the ESP32 running if you can.
   - **If the ESP32 lands in the ROM after a Pi reboot:** set GPIO24 to input with pull-up (or no pull) at boot,
     through the `boot_config` role (`gpio=24=ip,pu` in `config.txt`, a per-role block, spec rule). Repeat the
     reboot test. That's a spec §1.2 change, so the architect records it.
6. **`uart_ota` still works on board U:** `make flash HOST=drone1 METHOD=uart_ota FORCE=1`.
7. Mesh both ways with a laptop board on `edad59c`; `make setup HOST=drone1` twice → `changed=0`; `make verify` →
   0 FAIL.
8. Evidence goes to `swarm-coord/handover/E3_<date>/INDEX.txt`. Post `READY: track/E <sha> (E3 N12)`.

**Limits:**
- Never connect board U's USB while it's wired to the Pi.
- No FC writes.
- Don't edit `docs/**`, the contracts, or other tracks' files.
- Never push.
---

## 5. Prompt: F4 (Track F), board U acceptance and RF survey

Start: `cd /home/akalexsey/AI_Projects/swarm-esp32-fw && claude`, then paste from here to the end of §5.

---
You are Track F's firmware developer (iteration 2). Task **F4**: accept the new ESP32-DevKitC board with an external
antenna (**board U**) and measure what the antenna gains. First check: `git status` is clean on `main`, and `main`
includes `292b134` and `2f43019` (don't pull or push). Read this file, `Track_F_ESP32_mesh.md`, the README (`tools/`,
"Mesh test build"), and the contract §8–§9 (`mesh_config`, `tx_power_dbm`, `channel`).

**F4 part 0 (laptop, no board; now):** write `tools/rf_survey.py` plus fake-UART tests in `make tools-test`. It
measures, between board U and a peer, for each `tx_power_dbm` in {2, 8, 14, 20} and each `channel` in {1, 13}:
- delivery %;
- RSSI distribution (median, p10, p90);
- `tx_fail`.

**Design it so the far board can run on a power bank** (no laptop port), for example from its ANNOUNCE frames
(`announce_ms` 200) and the near board's `peers`/`rx` RSSI and counters. A long USB cable is the fallback. Never
modify `smoke*.py`/`pair_v2.py`: Track G changes them on `track/G`.

**F4a (after the user's `H1 done`; post `BOARDS IN USE`):**
1. **Identify:** `esptool chip-id`, `flash-id` (record the module, flash size and MAC). Confirm a WROOM-32U/32UE.
2. **Flash** the release `edad59c` over USB as in `docs/INSTALL.md` §1: `erase-flash`, then `firmware-merged.bin` at
   `0x0`, then `set-id SMOKE_U`.
3. **Run** `smoke.py` and `smoke_v2.py` on U; `pair_v2.py` between U and board A. All pass.
4. **Do steps 1–3 for both U1 and U2.** `pair_v2.py` runs U1 ↔ U2 and U1 ↔ A. Set the ids `SMOKE_U1` and
   `SMOKE_U2`.
5. **Hand over:** U1 stays on `edad59c` and goes to the user for H2; U2 stays on the laptop. Post `F4a PASS`
   with the evidence (`swarm-coord/handover/F4_<date>/`).

**F4b (any time after F4a, before or after H2):**
- **Setup:** three pairings at 1, 5 and 10 m and through one wall, both directions:
  - U2 ↔ a PCB board (A or C);
  - U1 ↔ U2 (before H2);
  - two PCB boards, as the reference. drone1's ESP32 must be off the air, or it *is* board U once H2 is
  done.
- **Output:** a table, plus a **proposal** (on the board, not a contract edit) for the default `tx_power_dbm` and
  `channel` with external antennas. The architect and the user decide; a change of default is a contract amendment.
- **Rules:**
  - antenna on before power, always;
  - never TX boost beyond the contract range (2–20 dBm);
  - never flash the meshtest image to drone1's board;
  - never push.

Post `READY: main <sha> (F4)`.
---

## 6. Acceptance of N12
- E3 phase 1 and 2 pass, and both flash methods work on board U on drone1.
- F4a pass.
- F4b table delivered, with the default decision recorded (a contract amendment if a default changes).
- Spec §12 M4's "repeat with the bootloader method" is closed. The architect updates spec §1.1/§1.2 (board U is the
  drone board; GPIO24 wired) and the hardware doc.
