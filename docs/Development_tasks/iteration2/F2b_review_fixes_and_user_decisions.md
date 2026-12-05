# Track F, task F2b: the F2a review blocker and two user decisions

Part of N6. Written by the architect on 2026-12-04, after reviewing F2a (`ee11aac`). Laptop only.

## 1. Blocker: `make sim-check` fails deterministically
The architect ran `make sim-check` on `ee11aac` three times in a row, and it **exited 2 every time**. The failing
step is the same in all three runs:

```
FAIL  ota_send then smoke + smoke_v2 on the same device (mesh resumes after a full OTA reboot)
      ... smoke_v2 ... 363 checks, 3 failures
```

`test/sim_check.sh` line 55–56: `hostsim --id DRONE_1` with 120 s, then `ota_send.py` (921600/4096), then
`smoke.py --reset none`, then `smoke_v2.py --reset none --sim-peers2`. The F2a report called sim-check green and
mentioned one unexplained failure. That failure is real.

**Do:**
- reproduce the step alone, with the full output, and name the 3 failing checks;
- find the root cause with the `systematic-debugging` approach. Suspects:
  - the new 1500 ms `hello` wait for the mesh bring-up after the OTA reboot;
  - the simulated peers not being re-seen after the reboot;
  - a test timing assumption.
- **Fix the cause, not the test**, unless the test's expectation is wrong against the contract. If so, explain it.
- Then run `make sim-check` **3 times in a row, all with exit 0**, and paste the result line of each.

## 1b. Blocker found while resuming (architect, 2026-12-05): a lost send status silences a destination forever
**Root cause of the §1 failure (found by the F2b developer, not committed):** a fixture bug. hostsim's `boot()` set
`nair = 0`, which threw away the *peers'* frames in flight and their send statuses as well. The engine allows one
outstanding frame per destination and never ages a marker out (`pend_expire` in `sw_mesh.c`: "A permanently missing
callback needs a radio/engine reset"), so that peer went silent for good. The WIP fix, `air_device_reboot()`, keeps the
frames that don't involve the device. **Keep it:** it models reality, because peers don't reboot with the device.

**The same mechanism exists on the real ESP32.** In `mesh_esp.c`, `on_sent` puts send statuses into the **same 16-slot
queue** (`s_rxq`) as received frames. When that queue is full, the status is dropped (`txs_q_drops++`), and from then
on the engine refuses every frame to that destination until a reboot. For the broadcast destination, that means the
drone stops announcing and broadcasting its state and is lost to every peer, permanently. A receive burst while the
mesh task is busy is enough. This blocks N6.

**Do both:**
1. **A lossless status path, by construction.** Send statuses get their own static queue, separate from received
   frames, with a depth of at least `SW_CFG_PENDING_MAX` (add a `_Static_assert`). The engine never has more than
   `SW_CFG_PENDING_MAX` frames outstanding, so a status can never be dropped. Keep the `txs_q_drops` counter, which
   must stay 0, and report it in the meshtest telemetry.
2. **Recovery in the engine (defence in depth).** A marker that expired and still has no status after
   `SW_CFG_STATUS_LOST_MS` (proposal: 1000 ms; ESP-NOW reports within milliseconds) is removed and counted as a new
   counter, `tx_status_lost`. Because the engine sent nothing to that destination while it was blocked, no later
   status can be attributed to the wrong frame. A status that arrives after the removal is counted
   (`tx_status_unknown`) and attributed to nothing. Put the constant in `sw_mesh_cfg.h` and justify it in the README.
3. **Tests:**
   - an engine test: drop one broadcast status, then announces and state resume after `SW_CFG_STATUS_LOST_MS`, the
     counter is 1, and a late status is not mis-attributed;
   - the same for a unicast destination, where the API `send` gets `sent` `ok:false` as today;
   - a hostsim or simulator test that injects a lost status and shows that the peer recovers.

Commit 1b separately from the §1 fixture fix.

## 2. User decision: `peers` is split into numbered parts (replaces `"more":true`)
The user wants every line of the split to carry its position, so a lost line can be detected. `"more":true` can't
show that. The shape (the architect turned the user's `"1/4"` idea into integers, which are easier to parse):

```
{"evt":"peers","part":1,"parts":3,"peers":[...],"rid":N}
{"evt":"peers","part":2,"parts":3,"peers":[...],"rid":N}
{"evt":"peers","part":3,"parts":3,"peers":[...],"rid":N}
```

- **Every** `peers` reply carries `part` and `parts`, including a table that fits in one line (`"part":1,"parts":1`).
  The Pi then has one rule. An empty table is a single line with `"part":1,"parts":1,"peers":[]`.
- All parts of one reply come from **one snapshot** of the peer table, taken when the command is handled, and are
  written back-to-back. They carry the same `rid` when one was given.
- The order stays: active peers first, then lost peers, most recently seen first.
- Remove `"more"` completely.
- Worst-case tests: 0, 1, 5 and 16 peers with 16-char ids; every line ≤ 512 B, and the parts numbered 1..N without
  gaps.
- Update `tools/smoke_v2.py`: check `part`/`parts`, reassemble the parts, and detect a missing or duplicated part
  (with a tool test).

## 3. User decision: `rx` says whether a message was sent to this drone alone or to everyone
Add `"to"` to the `rx` event, with the same meaning as in `send`:
- `"to":"*"` for a broadcast;
- `"to":"<our own id>"` for a message sent only to this drone.

The air frame already carries the UNICAST flag, and the sink already gets `unicast`. Order the fields as
`evt, from, to, mac, rssi, seq, data`. Update the worst-case size test (≤ 512 B), `smoke_v2.py`, the hostsim peers and
the README.

## 4. F2a open point: `sent` ≤ 100 ms at the wire (contract §6)
F2a bounds `sent` to 100 ms until it's **queued**. The link task then adds up to 20 ms (its UART read wait) plus
about 7 ms of write time, so the Pi can see it up to about 127 ms after `send`. Contract §6 is measured at the Pi.
**Make the wire bound hold:** wake the link task as soon as a reply is queued (a task notification or a shorter read
timeout while replies are pending, your choice), and budget the write time. Prove it with a host test at the bound,
and state the new worst case.

## 5. The contract
§2 and §3 are user-approved firmware behaviour. The architect posts the exact contract text on the board for the
contract's owner. **Track F still never edits `docs/contracts/*`.**

## 6. Rules and report
- Same as F2: the `HANDOVER_Track_F.md` §7 rules.
  - Laptop only. No serial port: boards A and B are on `ttyUSB0`/`ttyUSB1`, don't open them.
  - `components/ota` and `components/identity` stay unchanged.
  - All checks green: `make test`, `make fuzz`, `make sim-check` 3×, `make tools-test`, both coverage targets, and
    both pio builds with 0 warnings.
  - Commit after each item, with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`. Never push.
- Board: post `STATUS: swarm-esp32-fw main <sha> F2b done (laptop)` in `## Track F`.
- Report:
  - the commits;
  - the root cause of §1 and the 3 failing checks by name;
  - the 3 sim-check result lines;
  - the evidence tails;
  - the new worst-case line sizes (`peers`, `rx`);
  - the new `sent` wire bound;
  - any deviations.
