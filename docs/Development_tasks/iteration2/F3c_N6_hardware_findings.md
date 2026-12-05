# Track F, task F3c: fixes from the hardware acceptance, then a short hardware re-check

Part of N6. Written by the architect on 2026-12-05, after reviewing the F3b hardware evidence
(`swarm-coord/handover/F3b_20261205/`, firmware `255b210`, tools `97af8cd`).

**F3b verdict: PASS with findings.**
- Every F3b §1/§2 and F3a §4.2 item passed, except two: RSSI at 1 m (the boards are a few cm apart) and the
  lost-peer replacement, which needs a third MAC and is covered by the simulator.
- Some measurements: discovery ≤ 1.15 s, state 4.83–4.91 Hz against 5 Hz, loss about 1.1 %, `tx_fail` 0, `sent`
  median 21 ms (max 41 ms), OTA within 5 % of the baseline, rollback 30.47 s.
- The 10-minute soak shows no reboot, a stable heap (minimum 161,760 B), 0 dropped statuses and a 12 ms maximum tick
  gap.

Before the release, fix these:

## 1. The `set_id` race (firmware, should-fix before release)
`src/hal_esp.c` `set_id` stores the id in NVS, then calls `(void)mesh_esp_set_id(id)`. While the mesh isn't running
yet, `mesh_esp_set_id()` returns false. `start_mesh()` read the NVS id once, before the bring-up. So an id set during
the bring-up reaches neither the engine nor the announce, and the board stays **silent on the mesh until the next
reboot**.
- Evidence: `75_freshid_set_id_at_hello.log`, `73_*`, `failed_first_attempt/71_*`.
- In the release build it's mostly shielded, because the link task reads the UART only after
  `mesh_esp_start_done()`. It's still open when the bring-up exceeds the 1.5 s `hello` cap, or when the command
  queue is full.

**Fix:** the mesh must always end up with the NVS id.
- After `s_running = true`, the mesh task re-reads the id (`identity`) and applies it, if it differs, with
  `sw_mesh_set_id`.
- A `set_id` whose mesh post fails is never silently dropped. The mesh task picks the id up on its next pass
  (for example a "pending id" flag checked every cycle).
- Keep the v1 reply unchanged: `{"evt":"id",...}` after the NVS write.
- Tests: a host or session test where `set_id` arrives before the mesh runs and the announce carries the new id once
  it's up. Also a hardware check (§5).

## 2. `tools/ota_send.py` on a freshly opened USB port (tool)
Opening the CH340 port resets the board. The radio build sends `hello` at about 0.56 s, but the tool sends its first
`info` at 0.2 s, and that `info` is lost.
- **Fix:** after opening, wait for `hello` (up to 3 s, contract §6), or retry `info` the way `esp32ctl` does. Then
  start.
- Add a tool test against the fake device or hostsim with a delayed `hello`.
- Note it in the README "Hardware procedure".
- The harness shims in the evidence folder (`ota_send_wait.py`, `ota_send_post.py`) show what's needed. Don't commit
  them.

## 3. TX power expectations (tool + README; the contract note depends on the user)
- The driver quantises differently from the IDF header table. Measured in quarter-dBm: 8–12→2, 16–20→14, 24→22,
  28–36→28, 40–44→38, 48→46, 52→50, 56→54, 60–64→60, 68→66, 72–84→72.
- Through `mesh_config` in whole dBm, 2 and 3 read back 0, and 19 and 20 read back 18.
- Replace the `levels` table in `tools/smoke_v2.py` and the README quantisation list with the **measured** table, and
  say which ESP-IDF version it applies to. `smoke_v2.py` must then pass 425/425 on a fresh board.
- Don't change the accepted range in the firmware. The contract question goes to the user (§6).

## 4. `tools/meshtest.py` (tool)
Wait for the first `dbg_status` (the mesh running) before sending `set_id`, so the tool doesn't trip over §1.

## 5. Short hardware re-check (the user's go of 16:45 covers it)
On boards A/B (F3b §0, MAC check before every flash), with the release image built from the **final clean HEAD**:
- `smoke.py` and `smoke_v2.py` on a fresh board (425/425);
- `pair_v2.py` full on both boards;
- the §1 scenario: NVS erased, then `set_id` immediately after `hello` and also earlier, then the peer is announced
  within 2 × `announce_ms`;
- one full OTA at 921600 with the fixed `ota_send.py` straight after opening, with no shim, plus `--no-confirm`
  rollback.

Afterwards the release image is on both boards and the ports are free. Save the evidence in
`swarm-coord/handover/F3c_20261205/`.

## 6. For the user (the architect asks them; not part of this task)
- **TX power range in the contract** (`mesh_config.tx_power_dbm` 2–20). Either:
  - (a) keep 2–20 and add one sentence: "the reply and `status` report the effective (driver-quantised) value; on
    ESP32/IDF 5.5 2–3 → 0 and 19–20 → 18"; or
  - (b) narrow the range to the values reachable as requested.

  The architect recommends (a).
- **RSSI at ≥ 1 m:** the boards need to be ≥ 1 m apart for a valid RSSI and TX power measurement. That takes about
  3 minutes with `meshtest.py --only power`, with a 10 s settling time after each change. It doesn't block `FW READY`.
- **Tell Track E (board):** one `peer_state` line can arrive between `ota_begin` and `ota_ready`. It's a line the
  firmware had already started writing; the pause itself holds. The Pi ignores it.

## 7. Rules and report
- `HANDOVER_Track_F.md` §7.
  - `components/ota` and `components/identity` stay unchanged, unless the §1 fix needs a read-only accessor; if so,
    explain it.
  - Everything green before each commit, including `make sim-check` 3× before the report and both builds with 0
    warnings.
  - Commit after each item, with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`. Never push.
  - No `make package` and no publish.
- Board: post `STATUS: F3c done <sha>` in `## Track F`, and that the boards are free.
- Report:
  - the commits;
  - the §1 root-cause confirmation and the fix;
  - the evidence tails;
  - the §5 hardware table;
  - the final state of the boards.
