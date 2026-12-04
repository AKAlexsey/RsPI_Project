# Track F, tasks F1b and F2: align the mesh with the contract, then UART protocol v2

Part of N6. Written by the architect on 2026-12-04, after the user said the N1 contract was ready.

| Task | What | Waits for |
|---|---|---|
| **F1b** | Align the pure-C mesh engine with the contract (§10 and the engine-side rules of §8) | F3a's code is committed |
| **F2** | UART protocol v2 in the firmware: `proto` 2, the mesh commands and events, the UART TX queue, host simulator, fuzzing | F1b |
| F3b | Two-board test through UART v2, OTA regression, release, `FW READY` | F2 + two boards |

**Binding source:** `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/contracts/esp32_uart_protocol.md`, §1–§11.
It's the only interface to the Pi.
- Implement it exactly.
- Never edit it. A gap or a contradiction goes on the board as a `Q:` in the Track F section, then you continue with
  the firmware choice given in §4 of this file.
- The `F1_N6_mesh_core.md` §9 table compared F1 against an earlier draft. Use the contract text, not that table.

Each task is one developer pass. Run F1b first, commit it, then F2.

---

## Common rules (both tasks)
- Repo `/home/akalexsey/AI_Projects/swarm-esp32-fw`, branch `main`. Read `README.md`, the contract, and the F1 and F3a
  task files in `/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/iteration2/`.
- Laptop only. No serial port, no flashing, no drone1, no lock. The hardware is F3b.
- Pure C in `components/link/` and `components/mesh/`, with static buffers, under `-Werror` with ASan/UBSan. The
  ESP-IDF code stays in `components/mesh_esp/`, `src/`, `components/ota/` and `components/identity/`.
- Every v1 behaviour stays the same (contract §4–§5, §11). `make test`, `make fuzz` and `make sim-check` stay green,
  and both PlatformIO envs build with 0 warnings.
- Commits are atomic and conventional, with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`.
  Commit each step as soon as its checks pass. Never push. Don't run `make package` for a release and don't publish.
- Board: write only in the `## Track F` section, and re-read it right before you edit.

## F1b: align the engine with the contract

1. **Config** (`sw_mesh_cfg.h` stays the only place for the numbers):
   - the defaults and ranges of contract §8.1:

     | Field | Default | Range |
     |---|---|---|
     | `channel` | 1 | 1–13 |
     | `tx_power_dbm` | 8 | 2–20 |
     | `state_hz` | 5 | 1–10 |
     | `state_max_age_ms` | 500 | 100–5000 |
     | `peer_timeout_ms` | 3000 | 1000–10000 |
     | `announce_ms` | 1000 | 200–5000 |

   - TX power is stored in **dBm**. The `mesh_esp` glue converts it (×4) for `esp_wifi_set_max_tx_power`. Adjust it.
   - Keep the cross-check `peer_timeout_ms ≥ 2 × announce_ms`. It's reported as its own error, and §4 Q2 gives the
     reason.
   - The internal-only tunables (RSSI smoothing, seq windows, time base) keep their own ranges.
2. **The sender id in every frame header** (§10). Bump the air version to 2.
   - `STATE` plus 180 bytes of `data` must still fit in 250 bytes. Prove it with a test at the exact limit.
   - The id in `ANNOUNCE` becomes redundant: remove it or document why it stays.
3. **Empty id = silence** (§8.3). `tx_requires_id` defaults to true. With `id == ""` nothing is sent. `send`,
   `broadcast` and `set_state` return `SW_MESH_E_NO_ID`. `set_state` returns an `sw_mesh_err_t`.
4. **`dup_id`** (§8.3). A frame from another MAC that carries the id of an **active** peer, or our own id, is
   **ignored**: no join, no delivery. It's reported once per (MAC, id), as F3a did.
   - A new MAC that carries the id of a **lost** peer replaces that entry. That's a board swap, not a duplicate.
   - Test both cases.
5. **Lost peers stay in the table** with state `active`/`lost`. A frame from a lost peer makes it active again (join).
   - A full table reuses the **oldest lost** entry. An active peer is never evicted.
   - The read API gives all entries with their state, plus an active count.
6. **`peer_state` rate gate** (§8.2): `on_state` fires at most `state_hz` times per peer (our own config), and the
   newest wins.
   - A newer state that arrives inside the gate replaces the held one.
   - The held one is delivered when the gate opens, at a tick.
   - Test it with a peer sending at 3× our rate.
7. **Send results for `sent`** (§8.1: unicast `ok` = MAC ACK; broadcast `ok` = transmitted, within 100 ms):
   - The engine tags every frame handed to the radio, internal frames included, in a FIFO per destination.
   - `on_send_status(dst, ok)` resolves the oldest entry for that destination. ESP-NOW reports in send order.
   - A new sink callback, `on_sent(seq, unicast, ok, reason)`, fires only for API sends. The reasons are `tx_fail`,
     `queue_full` (the pending FIFO is full) and a timeout, reported as `tx_fail` after 100 ms without a status.
   - Test it in the multi-node simulator, including a lost ACK.
8. **Time:** expose `time_offset_ms` for `status` (§10).
9. **Tests:** update the codec, peer, engine, simulator and fuzz tests for all of the above. Keep coverage of
   `components/mesh` at 90 % or more.

## F2: UART protocol v2

1. **Identity:** `proto` 2 and `caps` `["ota","mesh"]` in `hello` and `info`, exactly per §3/§4.
2. **Commands** (§8.1), with the exact field validation and `bad_arg` field names, and `rid` echoed as for v1:
   - `mesh_config`: applied live, not stored; the reply carries the effective values. `channel` and `tx_power_dbm`
     go to the radio through the mesh task;
   - `send`: `to` is an id or `"*"`;
   - `set_state`: no reply, only errors;
   - `peers`;
   - `status`.
3. **`data` is opaque and forwarded as it is** (§8.2):
   - **Pi → air:** take the raw bytes of the `data` JSON object out of the line (≤ 180 bytes serialized, otherwise
     `too_big`). It must be a JSON object, otherwise `bad_arg` `data`.
   - **Air → Pi:** before embedding received bytes into an `rx` or `peer_state` line, **validate them again** as one
     JSON object with the existing strict parser. If they fail, drop the frame and count it.
     **A rogue or corrupt radio frame must never inject text into the Pi's line stream.** The fuzz test covers this.
4. **Events** (§8.2):
   - `rx`;
   - `peer_state`, through the F1b gate;
   - `peer` with `joined`/`lost`;
   - `status` every 5 s, with `state_stale`, `uart_drops` and `time_offset_ms`;
   - `error` with `reason: "dup_id"`, carrying the `id` and the `mac`.

   Prove the worst-case size of every event line (the longest id, the longest MAC, a negative RSSI, 180 bytes of
   `data`) is 512 bytes or less, with a test per event.
5. **UART TX path** (§9):
   - **One writer owns UART0.** Mesh events from the mesh task go into a static line queue, and the link task writes
     them.
   - Over 75 % full: drop the **oldest `peer_state`** lines first and count them in `uart_drops`. **Never drop `rx`
     or `sent`.** Size the queue so they fit at 115200 for the §9 budget, and say what happens beyond it.
   - The direct replies to commands keep their v1 timing (§6).
6. **During an OTA**, from `ota_begin` until `ota_end`, `ota_abort`, `ota_error` or the reboot: the mesh is **paused**
   (§4 Q1). The radio sends nothing, received frames are dropped and counted, no mesh event goes to the UART, and the
   F2 commands answer `error` `busy`. That keeps the OTA timing exactly as it is in v1. The mesh resumes after an
   abort or an error. Test it in the session and the host simulator.
7. **Host simulator:** `hostsim` gets two simulated peers on a simulated air, with a switch to make one silent, plus
   v2 coverage in `make sim-check`: a new `tools/smoke_v2.py` or a v2 section in `smoke.py`. It must cover:
   - `mesh_config`;
   - `send` to a peer and to `"*"`, and the `sent` replies, including `no_peer`;
   - `set_state` with the staleness rule;
   - `peers` showing a `lost` peer;
   - `status` every 5 s;
   - `dup_id`;
   - the empty-id silence;
   - an OTA with the mesh running: the existing `ota_send.py` flows still pass.
8. **Pi-side compatibility (laptop):** if it runs without changes to the Pi repo, run
   `/home/akalexsey/AI_Projects/Swarm_Intelligence`'s `esp32ctl --port <hostsim pty> --no-gpio` for `info`, `ping`,
   `set-id` and `flash` against `hostsim` with mesh traffic on. Report the result. **Don't edit the Pi repo.** If it
   can't run against a pty, say why.
9. **Fuzz:** the session fuzz grows to the v2 commands, plus random air frames into the rx path. Every transmitted
   line must be a valid JSON object of 512 bytes or less.
10. **README:** protocol v2 support, the TX queue policy, the OTA pause, and the measured queue sizes.
11. **Effective TX power:** the driver quantises TX power. F3a measured that the configured 8 dBm reads back as 7 dBm
    (28 quarter-dBm). The `mesh_config` reply and `status` report the **read-back** value, as an integer in dBm, in
    the contract's units.
12. **Remove or keep the F3a test-only `dbg_*` commands:** decide and say why. F3b may use UART v2 itself.

When you're done, post on the board `STATUS: swarm-esp32-fw main <sha> F2 UART v2 done (laptop), hardware pending
(F3b)` with three lines of evidence.

## 4. Open points (posted as `Q:` on the board; firmware choice until answered)
- **Q1, the mesh during an OTA:** the contract is silent. Firmware choice: pause the mesh (F2 point 6). It's
  reversible.
- **Q2, `peer_timeout_ms` < 2 × `announce_ms`:** each value is in range, but together they make peers flap. Firmware
  choice: `bad_arg` with `field: "peer_timeout_ms"`.
- **Q3, `dup_id` against a lost peer:** firmware choice: a board swap replaces the lost entry (F1b point 4).
- **Q4, the `peer_state` gate:** "at most `state_hz` per peer" is read as the receiver's own `state_hz`.

## 5. Report back to the architect (after each task)
- The commits.
- The evidence tails (`make test`, `make fuzz`, `make sim-check`, both pio builds with sizes).
- Coverage.
- The new air frame byte table (F1b).
- The worst-case line sizes and the queue sizing (F2).
- The `esp32ctl` result (F2).
- Deviations, and any `Q:` you posted.
