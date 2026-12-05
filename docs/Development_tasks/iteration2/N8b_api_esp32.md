# N8b: API `drone.esp32` (Track E), laptop only

Architect task plan, 2026-12-05 (user go-ahead). Binding: [swarm_bus.md](../../contracts/swarm_bus.md) §6, **§8, §8.1**,
§10; the N8a code and plan [N8a_api_core_fc_tof.md](N8a_api_core_fc_tof.md). Track context:
[Track_E_ToF_Comm_API.md](Track_E_ToF_Comm_API.md).

**No drone work in N8b.** drone1's `swarm-comm` is still the stub (namespace `comm`), so the real `esp32.*` topics only
exist after N7 (which waits for Track F `FW READY`). The hardware acceptance of `drone.esp32` is part of N7.

## 1. Scope
| File | Content |
|---|---|
| `app/swarm/api/esp32.py` | `Esp32Namespace` |
| `app/swarm/api/types.py` | Types for `esp32.link`, `esp32.peers` (with `Peer`), `esp32.rx` (`Message`), `esp32.peer_state` (`PeerState` with the drone state v1, §8.1), `esp32.tx` (`TxResult`), `esp32.status` |
| `app/swarm/api/core.py`, `__init__.py` | Wire the `esp32` namespace into `Drone` (the same subscriber thread, snapshot at start) |
| `app/scripts/api_read.py` | Print the `esp32` values too |
| `tests/fake_services.py` | `FakeEsp32` with `send`/`peers` per §8; it publishes `esp32.tx` after a `send` |
| `tests/test_api_esp32.py` (+ updates) | Unit tests |

## 2. Interface (contract §10)
```python
drone.esp32.link                   # Link | None: connected, proto, fw, id, mac, caps, uptime_s (+ age_s, stale)
drone.esp32.peers                  # list[Peer]: id, mac, rssi_dbm, last_seen_s, state ("active"|"lost"),
                                   #   state_v1 = the peer's latest drone state v1 (PeerState | None), merged from esp32.peer_state
drone.esp32.peer("DRONE_2")        # Peer | None
drone.esp32.on_message(cb)         # cb(Message): from, mac, rssi_dbm, seq, data  (esp32.rx)
drone.esp32.on_peer_state(cb)      # cb(PeerState): from, mac, rssi_dbm, age_ms, data (state v1: sv, id, fc, armed, mode, guided, alt_m, bat_pct)
seq = drone.esp32.send("DRONE_2", {"hello": 1})   # -> int seq when queued; "*" = broadcast; raises BadArg etc.
drone.esp32.broadcast({"hello": 1})               # = send("*", ...)
drone.esp32.wait_tx(seq, timeout_s=1.0)           # -> TxResult (ok, reason) from esp32.tx, or raises CommandTimeout
drone.esp32.status                 # Status counters | None
```

**Rules:**
1. **`send` checks the data on the client side before anything goes out:**
   - `data` must be a JSON object;
   - its compact JSON must be ≤ **180 bytes** (contract §8), otherwise `BadArg`, with nothing sent;
   - `to` must be a non-empty string.
2. Messages from other drones are **information only** (contract §8). The API never turns them into commands, and its
   docstring says so.
3. `state_v1` fields can be `null` (§8.1); the types allow `None`. Unknown fields are ignored, and a new `sv` is kept in
   `raw`.
4. A peer's `state_v1` goes stale based on `age_ms` plus the local age of the message. Document the rule:
   `stale` = older than 1 s, which is 5 periods at the 5 Hz `state_hz`.
5. The staleness of `link`, `peers` and `status` follows contract §2 (3 × the period, at least 1 s): `link` and `status`
   are every 5 s, so 15 s; `peers` is 1 Hz, so 3 s.

## 3. Carried over from the N8a review
1. **should-fix:** `FcStatus` must accept `null` `armed`/`mode`/`guided` when `connected` is `false`, with
   `guided=False`. A "disconnected" status is never dropped. When `connected` is `true`, nulls stay a dropped message.
   Add tests for both.

## 4. Tests (laptop)
- Every `esp32` topic parses. A `peer_state` merges into the matching `peers` entry. A peer that appears only in
  `peer_state` is still reachable through `peer()`.
- `send`, `broadcast` and `wait_tx` against `FakeEsp32`. A 181-byte `data` → `BadArg` with nothing sent (the fake
  counts the requests). `wait_tx` times out.
- `on_message` and `on_peer_state` callbacks fire. A raising callback is contained.
- `esp32` service down → `None` and `[]`, with no exception. The other namespaces keep working.
- The §3 regression tests. The no-hardware import test still passes.

## 5. Acceptance
`make lint` 0, `make test` green (the new count), commit (conventional, Sonnet trailer), rebase, then lint and test
again, then `READY: track/E <sha> (N8b, laptop)` on the board. **No drone, no lock.** The hardware check comes with N7.
