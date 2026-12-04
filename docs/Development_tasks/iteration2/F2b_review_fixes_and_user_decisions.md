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
