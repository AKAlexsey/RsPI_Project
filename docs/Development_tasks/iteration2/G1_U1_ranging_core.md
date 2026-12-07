# G1 (U1): UWB ranging core, pure C, host-tested

Track G. Laptop only: **no serial port, no board, no flash.** Base: firmware `main` at `edad59c` or newer.
Binding:
- plan §4b U1;
- [uwb_ranging.md](../../contracts/uwb_ranging.md) §3–§5 (contract v1, approved 2026-12-06).
  Post any gap you find on the board.

## 1. Goal
All the ranging **logic** exists and is proven in simulation, so that U2 only has to add the DW3000 driver behind a
HAL and U3 only has to tune numbers.

**Only 2 UWB modules exist** (user, 2026-12-06). The simulator is the **only** proof of 3–5-node behaviour until
more modules arrive, so S3, S4 and S6 are release-blocking, not nice-to-have.

## 2. Modules (new `components/uwb/`, pure C (C11, like `components/mesh`), no ESP-IDF headers, no malloc after init)

| Module | Content |
|---|---|
| `sw_uwb_ts.h` | 40-bit timestamp type, `sw_ts_diff(a, b)` modulo 2⁴⁰, conversions between units and seconds/metres (contract §3) |
| `sw_twr` | `sw_twr_tof(t1..t6)` → ToF in units, using the asymmetric DS-TWR formula. It must not overflow: use 64-bit intermediates, or scale, and show the bound in a comment. Also `sw_twr_distance_m()`, and validity against `max_range_m` and −0.5 m |
| `sw_uwb_frame` | Encode/decode the §3.1 UWB frame (POLL/RESP/FINAL), with strict length, PAN ID and type checks. The CRC is out of scope: the DW3000 adds and checks it |
| `sw_uwb_sched` | Build the schedule from a participant MAC list (sorted, 2–8): the pair list, `n(n−1)/2` slots, `slot_start()`, "which role am I in slot k". Encode/decode the `RANGE_SCHED` (§4.1) and `RANGE_REPORT` (§4.2) payloads here, in `components/uwb/`, not in `sw_air` (the UWB core never depends on the mesh). Rules: the owner = the lowest MAC among the participants (live nodes with working UWB, contract §4); follow the newest schedule; go silent after 3 × `sched_ms` without one |
| `sw_rfilter` | Per-peer median of `filter_n` plus the `gate_m` outlier gate, with counters (`ok`, `outlier`) |
| `sw_uwb_engine` | The state machine per slot, behind `sw_uwb_hal_t`. As initiator: POLL at `slot_start + guard`, RX RESP, delayed FINAL. As responder: RX window, delayed RESP, RX FINAL, compute, emit `RANGE_REPORT`. Timeouts end the slot cleanly. It is driven only by `tick(mesh_now)` and HAL events |
| `sw_uwb_cfg` | The §5 config, defaults, ranges and `validate()` (including `guard_ms < slot_ms/2`), the same style as `sw_mesh_cfg` |

**HAL vtable `sw_uwb_hal_t`** (what U2 implements on the DW3000):
- `tx_at(frame, len, dw_time)` (delayed TX), `tx_now(frame, len)`;
- `rx_window(open_dw_time, timeout_us)`, `rx_off()`;
- `now_dw()`;
- the events `on_tx_done(ts)`, `on_rx(frame, len, ts, quality_inputs)`, `on_rx_timeout()`, `on_rx_error()`;
- the mapping between mesh ms and DW time (the engine asks the HAL for it).

**Bridge:** `components/mesh/sw_ranging.{c,h}` becomes the glue between the mesh and the engine:
- it hands `RANGE_SCHED`/`RANGE_REPORT` frames to and from the engine;
- `sw_ranging_caps()` returns `SW_AIR_CAP_RANGING` only while the engine reports `ready`/`ranging`;
- its existing counters stay.

**Without a HAL attached, its behaviour is exactly today's.** Prove it: every existing mesh test passes unchanged.

## 3. Simulator (`test/uwb_sim.{c,h}`, used by `test/mesh_sim.c`)
A virtual UWB channel:
- node positions in metres;
- a per-node clock offset, in ppm, plus an arbitrary start offset;
- per-timestamp Gaussian noise σ (seeded);
- frame loss probability;
- the speed of light;
- the per-node mesh time-base error (taken from the existing simulator, plus an injected extra).

Two frames that overlap in air time at one receiver = **collision**: both are lost, and the simulator counts it.

## 4. Tests (all in `make test`; fuzzers in `make fuzz`)
1. `sw_twr`:
   - hand-computed vectors;
   - wrap-around at 2⁴⁰ for each of the four intervals;
   - ±20 ppm offsets give an error < 1 mm for distances from 0.1 m to 60 m, plus the common-clock scale term
     (both clocks fast or slow by the same ppm stretch every interval: ≤ 20 ppm × d, 1.2 mm at 60 m; not correctable
     by the formula; architect 2026-12-07, G1a Q1);
   - negative and over-range distances are rejected.
2. Frame codec:
   - round trip of every type;
   - every truncation and every extra byte is rejected;
   - a wrong PAN ID or type is rejected.
3. Schedule:
   - 2–8 participants: slot count, pair order and roles;
   - `slot_start` across cycle boundaries;
   - an owner handover when the lowest MAC leaves;
   - silence after 3 × `sched_ms`;
   - a stale (older) `RANGE_SCHED` is ignored.
4. Filter: median for odd and even `n`, outlier counting, `filter_n = 1`.
5. Simulation scenarios (deterministic seeds, each prints a one-line summary):
   - **S1:** 5 nodes, noise 0, ±20 ppm → every pair within ±1 cm.
   - **S2:** 5 nodes, σ = 10 cm → filtered RMS error ≤ 5 cm.
   - **S3:** time-base error up to `guard_ms − 0.5` → 0 collisions in 10 000 cycles.
   - **S4:** a node joins and another leaves mid-run, and the reference hands over → 0 collisions, and the
     schedule converges within 3 × `sched_ms`.
   - **S5:** 20 % frame loss → the slot always ends cleanly, and the ranges stay within the S2 limit.
   - **S6:** a node without UWB (caps bit 0) in a 5-node mesh → it is never scheduled, and its mesh behaviour is
     unchanged.
6. Fuzzers: the UWB frame decoder, the `RANGE_SCHED` decoder and the `RANGE_REPORT` decoder, 10⁶ iterations each.

## 5. Acceptance (post the evidence on the board, section Track G)
- `make test`, `make fuzz`, `make sim-check` and `make tools-test` are green, with check counts shown. The **existing**
  counts are unchanged or higher.
- S1–S6 summaries are printed and meet their limits.
- Line coverage ≥ 95 % on `components/uwb/*`.
- `pio run -e esp32dev` and `-e esp32dev_meshtest` have 0 warnings. The UWB code is linked but has no HAL, so the
  firmware's behaviour is unchanged (U2 proves this on boards).
- The README gets a "UWB ranging" section: the modules, the HAL, the simulator scenarios, and the quality formula you
  chose (contract §3).
- Commits: one per module group, conventional, no push. Then `READY: track/G <sha>`.

## 6. Out of scope for G1
- the DW3000 driver, SPI, GPIO, ISR;
- the UART commands and events (contract §6, after U0);
- the Pi side;
- calibration.

## 7. Architect decisions during G1 (2026-12-07, G1a review)
- **Q1:** the ±20 ppm requirement is "< 1 mm + 20 ppm × d" (common-clock scale term), see §4 item 1.
- **Q2 (user, 2026-12-07):** every multi-byte field in the UWB frame, `RANGE_SCHED` and `RANGE_REPORT` is **little
  endian**; contract §3.1 and the project-wide rule in UART contract §10.
- **Q3:** "newest" = later `epoch_ms` (signed 32-bit difference) with the lowest-MAC tie-break: accepted. A new
  schedule's epoch comes from `sw_uwb_follow_next_epoch`. The **switch-over** must be collision-free (G1b).
- **Q4:** filter resync after 5 consecutive outliers: accepted (otherwise a real jump, or `filter_n = 1`, locks a
  peer out). README documents it.
- **Q5 (user, 2026-12-07):** `max_range_m` range is **5–60** (contract §5 amended), default 60; `RANGE_REPORT` keeps
  millimetres. `sw_uwb_cfg` validation must follow (G1c).
- **Q6:** extra decoder rejections (non-ascending MACs, slot index ≥ 8, src == dst): accepted.

## 8. Architect decisions after G1b (2026-12-07)
- **Switch-over:** future epoch + burst, and silence when the held schedule disagrees with the node's own view:
  accepted. The residual case (a node misses the whole burst **and** still sees the old participant set, i.e. an
  asymmetric link) is accepted as documented, bounded by `sched_ms`. S4 in G1c must show 0 collisions with the whole
  burst lost at one node (symmetric visibility) and must **report** the asymmetric case's collision count.
- **Owner (G1b Q1, user 2026-12-07):** the lowest MAC among the participants (live nodes with working UWB); contract §4
  amended. Code comments and the README must say so (the G1a header of `sw_uwb_sched.h` still calls the owner "the
  time-base reference": fix in G1c).
- **G1b Q2–Q7** (`tx_stamp` exactness, events serialised with the tick, slot fit, tick ≤ `slot_ms`, report queue,
  no schedule without time sync): accepted; U2 must honour Q2, Q3 and Q5 on the ESP32.
- **Coverage targets must fail when a test fails.** `./run_cov | tail -N` hides the exit code; that is how 168 G1a
  failures in `coverage-uwb` went unnoticed by the developer and the architect. Fix `coverage-uwb` in G1c.

## 9. G1 result (architect review, 2026-12-07): APPROVED on `track/G` `d77f891`
- Architect rerun: make test 8,443,786 checks 0 failures (S1–S6 inside); make fuzz 31,356,268 0 failures;
  coverage-uwb 528,264 0 failures, ≥ 99.08 % per file; sim-check 23 PASS; tools-test rc 0; pio esp32dev and
  esp32dev_meshtest 0 warnings (RAM 81,292 B, +720 B vs `edad59c`).
- **S4 convergence** is measured from the first node that notices the change. A leave can't be seen before
  `peer_timeout`, and the leaving node is silent anyway, so this is safe: accepted.
- **S4 residual** (asymmetric visibility): 11 collisions in 1.5 s, then the victim goes silent: accepted (§8).
- **S3:** with slot grids 3 ms apart only 70 % of slots range (collisions 0). U3 measures the real time-base error;
  if it is large, `guard_ms`/`slot_ms` grow (contract §4), which matters for U4's ≥ 95 % valid-slot criterion.
- **Carried to G2:** the `sw_uwb_sched.h` OWNER comment still says "time-base reference" (nit).
- **For Track F (info):** `make coverage`/`coverage-link` hide test failures (`| tail`); `sim-check` OTA/smoke cases
  fail under heavy machine load (also on `f1fa29f`, so not G1's doing).
