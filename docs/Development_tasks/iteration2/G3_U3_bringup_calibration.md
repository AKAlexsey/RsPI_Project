# G3 (U3): UWB bring-up and calibration (Track G)

Architect task, 2026-12-08. Two parts:
- **G3a, preparation:** laptop only, **no module, no serial port needed**. It can start now.
- **G3b, bring-up:** only after the user has soldered the modules (step UH) and plugged the boards in.

Binding:
- [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4b U3 and UH;
- [uwb_ranging.md](../../contracts/uwb_ranging.md), contract v1, including the 2026-12-08 amendments in §2: the SFD
  row, and an all-zeros DEV_ID now means `error`;
- [G2_U2_dw3000_driver.md](G2_U2_dw3000_driver.md) §8 (review items 1–4) and §12;
- [Track_G_UWB.md](Track_G_UWB.md) §5 (rules);
- the hardware doc [ESP32_DW3000_integration.md](../../hardware/ESP32_DW3000_integration.md).

Base: firmware `main` `f313575` or newer (U1 + U2 merged, plus Track F's board-tolerant `smoke_v2.py` TX-power check). Worktree `/home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G`, branch
`track/G`. Start with `git rebase main`.

---

## Part A: G3a, preparation (laptop; start now)

**Goal:** when the soldered boards arrive, U3 is mostly "run the tools and read the numbers". No code is written
under time pressure on live hardware, and nothing transmits before the TX gate (A2) is closed.

### A1. Test tools accept a board with a module (G2 review item 1)
`tools/smoke.py`, `tools/smoke_v2.py` and `tools/pair_v2.py` compare `caps` exactly, so they would fail a board that
reports `"uwb"`.
- Add `--uwb {absent,present,any}`, default `absent`. With the default, today's behaviour stays exactly the same, so
  every existing run stays valid.
- `present` expects `["ota","mesh","uwb"]` and `status.uwb.state` in `ready`/`ranging`.
- Extend `make tools-test` with fake-UART cases for all three values.

### A2. TX gate: confirm the TX power and PG delay against a Qorvo source (G2 review item 2)
`components/uwb_esp/include/sw_dw_drv.h:35-37` (PG delay `0x34`, TX power `0xFEFEFEFE` ch 9 / `0xFDFDFDFD` ch 5) was
checked only against the third-party mirror `br101/dw3000-decadriver-source`.
- Find the values in an **official Qorvo source**: the DW3000 User Manual (TX power and PG delay tables), or Qorvo's
  own `DW3_QM33_SDK` release.
  - Record the document name, version, table or file, and line in `components/uwb_esp/dw3000/PROVENANCE.md` and the
    README.
  - Write down why the value is not a boost (contract §2: no boost).
- If the official file needs a Qorvo login, **stop and post a `Q:`**. The user downloads it and puts it in
  `swarm-coord/handover/G3_sources/`. Never use any other unofficial mirror as the proof.
- Add a build-time gate: a Kconfig option `SW_UWB_TX_VALUES_CONFIRMED`, **default n**, set to y only in the commit that
  records the source. While it is n, the driver **never enables TX**: RX-only bring-up still works. Test the gate on
  the host.

### A3. A dead module is reported as `error` (G2 review item 4; contract §2 amendment)
`sw_dw_drv.c:243` tests only all-ones.
- New rule:
  - `0xFFFFFFFF` → `absent`;
  - `0xDECA0302` → continue the init;
  - anything else, **including `0x00000000`**, → `error`, with `dev_id` set to the value read.
- `caps` gets no `"uwb"` in either failure state, and the mesh and UART behave as with `absent`.
- Host tests on the fake chip: all ones, all zeros, a random wrong id, the right id.
- Check that `status.uwb` and `uwb_status` show `error` + `dev_id`.

### A4. Test-only debug commands (meshtest image only, never in the release; `package.py` already refuses meshtest)
Behind the existing `esp32dev_meshtest` env, add UART commands that G3b needs and that the contract doesn't have:
- `dbg_uwb_regread {"reg": n}` → the value: DEV_ID, SYS_STATUS, temperature/voltage if the driver exposes them;
- `dbg_uwb_spi_stress {"n": 100000}` → `{"reads": n, "errors": e, "ms": t}` at the fast SPI rate (DEV_ID read back
  each time);
- `dbg_uwb_irq_test` → RX-enable with a short timeout, and report whether the IRQ line saw the RX-timeout event, plus
  the ISR-to-task latency in µs;
- `dbg_uwb_raw {"on": true}` → one line per ranging exchange **before the filter**:
  `{"evt":"dbg_uwb_raw","peer":id,"tof_dw":n,"d_m":x,"q":n,"ppm":x}`, for the calibration;
- `dbg_uwb_set {"ant_delay": n, "reply_delay_us": n, "guard_ms": n}` → apply at runtime without a rebuild.

Add host tests for the command parsing. Document all five in the README under "Test-only commands".

### A5. `tools/uwb_bringup.py --port P [--port2 Q]`
One run that produces the U3 bring-up evidence:
- `info`/`hello`: caps, fw;
- `uwb_status`: state `ready`, DEV_ID;
- a reset check: EN pulse → `ready` again;
- the IRQ test;
- SPI stress at 10⁵ reads, 0 errors;
- with `--port2`: both boards seen as UWB participants (`status.uwb.participants` = 2).

It prints PASS/FAIL per check and writes `INDEX.txt` + JSON into an evidence folder. Test it against fake UARTs in
`make tools-test`.

### A6. `tools/uwb_calibrate.py --port A --port2 B --distance 1.00 [--samples 500]`
- **Collect** `dbg_uwb_raw` lines from both boards at a known distance.
- **Report:** count, mean, σ, median, bias = mean − truth, outliers, quality and ppm statistics.
- **Fit `ant_delay`.**
  - With two boards, only the **sum** of the two delays is observable, so split the correction equally: the usual
    practice, written in the README.
  - Correction in DW units: Δ = bias / (2 · c · 15.65 ps) per board. **Check the sign and factor with a host test**
    on synthetic data with a known delay.
- **Modes:**
  - `--fit` takes 1, 3 and 5 m runs and fits by least squares;
  - `--verify` applies the result with `dbg_uwb_set` and re-measures.
- **Output:** a per-board result file (`board_A.json`, `board_B.json`: MAC, `ant_delay`, the date, the residuals at
  each distance), ready to go into the inventory later.
- **Tests** against synthetic streams: a known bias recovered within 1 DW unit; noise; outliers.

### A7. Documentation fixes
- The README "UWB ranging" paragraph still says nothing has run on an ESP32. U2 ran on boards A/B and drone1 without
  a module: say what ran and what is still unproven.
- The README "Pin plan" is stale (G2 review nit): CS 4, IRQ 34, NRSTn 27, final.
- Add a "U3 runbook" section: the order of G3b below, in short form.

### A8. Laptop acceptance (G3a)
- `make test`, `make fuzz`, `make sim-check` and `make tools-test` green, with the counts before and after.
- pio `esp32dev` and `esp32dev_meshtest` with 0 warnings.
- The release build has **no `dbg_uwb_*` commands** (prove it with a string search of the release binary) and
  `SW_UWB_TX_VALUES_CONFIRMED` set as A2 decided.
- A2: the source is recorded, or a `Q:` is posted for the user's download.
- Post `READY: track/G <sha> (G3a)`. **Stop.** G3b needs the user.

---

## Part B: G3b, bring-up and calibration (after UH; with the user)

**Preconditions:**
1. The user has posted UH done: photos, the 3.3 V reading at each AMS1117 #2 taken before attaching the module, and
   the pins as in the hardware doc.
2. A2's TX gate is closed (values confirmed).
3. Boards A and B are on the laptop's USB, and the ports are free (`fuser`).
4. **drone1's ESP32 is off the air** (it is on the same mesh channel):
   - drone1 powered off, or
   - its ESP32 held in reset through EN with a time limit, as in G2b.
5. `BOARDS IN USE` is posted on the board.

**Order:**
1. **RX-only first:** flash the meshtest image built **with TX disabled**, then run `uwb_bringup.py` on each board
   (DEV_ID, reset, IRQ, SPI stress).
2. **Then TX:** flash the meshtest image with TX enabled. Two boards 1 m apart: `ranges` appear, and the
   `status.uwb` counters go up.
3. **Calibrate** at **1.00, 3.00 and 5.00 m**:
   - tape measure, line of sight;
   - plastic stands, antennas ≥ 5 mm from metal, facing the same way;
   - `uwb_calibrate.py`, 500 samples each.
   Then `--fit`, then `--verify` at all three distances.
4. **Measure:**
   - the time-base error between A and B (this decides `guard_ms`);
   - the real exchange time (this decides `reply_delay_us`);
   - ESP-NOW loss with UWB on against UWB off (`meshtest`, same setup);
   - board current with UWB on, if the user has a USB meter.
5. **Restore** both boards to the release image (`edad59c`, or a G3b release candidate if the architect says so), and
   post `BOARDS FREE`.

**Acceptance (plan U3):**
- the bias is ≤ 10 cm and σ ≤ 5 cm at each distance, after calibration, over 500 ranges each;
- the ESP-NOW loss difference is ≤ 2 percentage points;
- DEV_ID, IRQ and SPI stress pass on both boards.

Evidence goes to `swarm-coord/handover/U3_<date>/INDEX.txt`. `READY: track/G <sha> (G3b)`. Then stop. U4 is a
separate task.

## Hard limits (both parts)
- Never transmit before A2 is closed.
- Never drive NRSTn high, never use TX boost.
- Never connect or disconnect a module while the board is powered.
- Never flash drone1's ESP32 in G3.
- Never push. Don't edit `docs/**` in the main repo or the contracts; propose changes with a `Q:`.
- Shared firmware files take small `/* track G: U3 */` blocks only.

## Review of G3a (architect, 2026-12-09): passed, one gap before G3b
User decisions 2026-12-09: TX gate on with Qorvo's reference values (API Guide v4.9 §5.2.7 accepted as the source),
README states the power follows Qorvo's recommendations; **A5 skipped**; two developers in parallel (`track/G` for
A2/A4, `track/G-tools` for A1/A6/A7), merged by rebase + fast-forward.

`track/G` **`83a664d`** (base `f313575`; `wip/G3a-A4` kept). Architect rerun on a clean clone: `make test`
9,071,410 checks / 0 failures (gate binary 22/0); `make fuzz` 31,962,386 / 0; `make sim-check` 23 PASS (the `FAIL`
line is the passing negative test); `make tools-test` all OK (120 tests); pio `esp32dev` 0 warnings (RAM 84,228 B,
flash 693,167 B), `esp32dev_meshtest` 0 warnings (RAM 78,892 B, flash 694,923 B); `SW_UWB_TX_VALUES_CONFIRMED=y` in
both generated sdkconfigs; `dbg_uwb` strings: release 0, meshtest 12.

Developer evidence: `swarm-coord/handover/U3_prep_20261209/dev1/`, `dev2/`. Not read by the architect: the
`dbg_uwb_*` code and `uwb_calibrate.py` (their tests and the developers' mutation runs were relied on).

**Should-fix before G3b:**
1. No recipe for the **RX-only meshtest image** that runbook step 1 needs: the gate is now `y` in
   `sdkconfig.defaults`, and the README explains only how to keep it on.

**Nits:** `sw_uwb_ts.h:40` comment says 0.0046901 m per unit (exact 0.0046904; code uses the constants).

**Assumptions for G3b:** `uwb_calibrate.py` assumes Qorvo's antenna-delay convention; `--verify` would show the bias
doubling if that is wrong (README: stop and report). Only the responder of a pair prints `dbg_uwb_raw` lines.

Not merged into firmware `main`: waits for the user's OK.
