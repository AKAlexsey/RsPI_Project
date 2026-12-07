# U5: UWB on the Pi side (Track E), laptop part first

Architect task plan, 2026-12-07 (user go-ahead). This plan is binding together with these documents:
- [uwb_ranging.md](../../contracts/uwb_ranging.md): **§5, §6, §7 and §8 are normative**;
- [esp32_uart_protocol.md](../../contracts/esp32_uart_protocol.md) §12 and v2 §8–§11;
- [swarm_bus.md](../../contracts/swarm_bus.md) §2, §8 and §10;
- [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4b U5;
- the N7 code and plan [N7_swarm_comm.md](N7_swarm_comm.md);
- the N8b API [N8b_api_esp32.md](N8b_api_esp32.md).

**Context.**
- No UWB firmware exists yet. Track G is at U2 (the driver), and U4 brings `caps` `"uwb"`.
- Part A is built and tested against fakes on the laptop.
- Part B runs on drone1 with today's firmware `edad59c` (no `"uwb"` in `caps`, no `uwb` in `status`). It proves
  backward compatibility and idempotency.
- The hardware acceptance (a module, real ranges) moves to U6.

## 1. Scope and ownership
| File | Change |
|---|---|
| `app/swarm/comm/settings.py` | `ESP32_UWB_*` knobs → a `UwbSettings` with every §5 field, range-checked like the mesh knobs, plus `guard_ms < slot_ms / 2`. Also `ESP32_UWB_REQUIRE` (bool) |
| `app/swarm/comm/service.py`, `uart.py` | Send `uwb_config`; handle the `uwb_config` reply, `ranges`, `status.uwb` and the `no_uwb` error (§2 below) |
| `app/swarm/api/types.py`, `esp32.py` | `Range`, `UwbStatus`; `drone.esp32.ranges`, `on_range`, `uwb` (§3) |
| `app/scripts/uwb_ranges.py` (new) | `swarm-run uwb_ranges.py [--seconds N]` prints the UWB state and the live ranges through `swarm.api` |
| `roles/esp32/` | A `# track E: U5` block in `defaults/main.yml` with every §5 knob as `esp32_uwb_*`, plus `esp32_uwb_require: false`. Render them into `esp32.env.j2` as `ESP32_UWB_*`. Range asserts in `tasks/main.yml` (an `esp32_uwb_ranges` map, like `esp32_mesh_ranges`). Three verify rows (§4) |
| `tests/fake_esp32.py` | A UWB mode (§5) |
| `tests/fake_services.py` | `FakeEsp32` publishes `esp32.ranges` and `esp32.status.uwb` |
| Tests | `tests/test_comm_uwb*.py`, `tests/test_api_uwb*.py`, the settings and role-default tests |

**Not touched:**
- `inventory/group_vars`. Contract §8 says "group", meaning one value for every drone. The role defaults provide it,
  and group_vars can override it later.
- `host_vars/drone1.yml`. `ant_delay` comes from calibration in U3/U6, not now.
- Track D files and the contracts. Propose any contract gap on the board instead of working around it.

## 2. `swarm-comm` behaviour
1. **When `uwb_config` is sent:**
   - It is sent after `mesh_config` is answered, on every (re)initialisation, but only if `"uwb"` is in `info.caps`. It
     carries **all** §5 fields from the settings, so every drone runs the same configuration.
   - **Late caps:** the firmware adds `"uwb"` once DEV_ID reads, which may be after `hello`. So a `status` whose
     `uwb.state` is `ready`/`ranging`, while the link has no `"uwb"` cap, triggers a new `info`. If the cap is
     now present, the service sends `uwb_config` and publishes the updated `esp32.link`. This is rate-limited to once
     per 5 s.
   - No `"uwb"` in `caps`: nothing is sent and nothing is logged as an error. Old firmware stays silent.
2. **The `uwb_config` reply:**
   - **`evt` `uwb_config`:** store the effective values and log them once at INFO;
   - **`bad_arg` with `field`:** `esp32.service` becomes `degraded`, with `uwb_config rejected (field X)` in the detail;
   - **`error`/`no_uwb`:** a WARNING log, with the UWB detail set to `absent`;
   - **no reply within 1 s:** retry once at the next tick, then mark `degraded` ("uwb_config not answered"). Never
     restart the mesh initialisation because of UWB.
3. **`ranges` → `esp32.ranges`**, one message per UART line:
   - the payload is `{"ranges": [{"peer", "distance_m", "quality", "age_ms"}...], "stale_after_ms": 3000 // report_hz}`;
   - `report_hz` is the effective value, or the setting until the reply arrives;
   - an entry with a bad type or value (`peer` not a non-empty string, `distance_m` not finite, `quality` outside
     0–100, `age_ms` < 0) is dropped, with a rate-limited log. The other entries are kept;
   - an empty `r` is published as `ranges: []`;
   - a `ranges` line during an OTA window is ignored, like the stray `peer_state`.
4. **`esp32.status`:** add `uwb`, the §6.3 object as received. When the firmware sends none, the key is **left out**
   rather than set to `null`, so old firmware publishes byte-for-byte what it did before. The API gives `uwb = None`
   either way. This deviation from the original plan was accepted in review on 2026-12-07.
5. **`esp32.service` health:**
   - UWB never makes the state `error`, and never breaks the mesh;
   - `degraded` because of UWB only when:
     - `ESP32_UWB_REQUIRE` is true and the module is `absent`/`error` (or there is no `"uwb"` cap);
     - or `uwb_config` was rejected or not answered;
   - otherwise only a `uwb: <state>` note in the detail.
6. No new bus commands. Contract §7 is read-only, so `uwb_status` stays a UART command used internally if needed.

## 3. API (contract §7)
```python
drone.esp32.ranges        # dict[str, Range]; Range(peer, distance_m, quality, age_ms, age_s, stale)
drone.esp32.on_range(cb)  # cb(Range), once per entry of every esp32.ranges message; a raising cb is contained
drone.esp32.uwb           # UwbStatus | None: state, dev_id, participants, ok, fail, outlier, sched_age_ms (+ age_s, stale)
```
- **`ranges` comes from the newest `esp32.ranges` message only.** A peer missing from it disappears from the dict.
- **`Range.age_ms`** = the entry's `age_ms` + the local age of the message.
- **`Range.stale`** is true when either:
  - that total age is over 1000 ms (the firmware's own validity window, §6.2);
  - or the message is older than `stale_after_ms`.

  Document this rule in the docstring.
- `uwb` is `None` when there is no status or the firmware sends no `uwb`. Its staleness follows `esp32.status` (15 s).
  Unknown fields go to `raw`.
- **Information only:** the docstring states that ranges never move the drone (§1).
- No-hardware import test still passes. One subscriber thread, as now.

## 4. Verify rows (`roles/esp32/tasks/verify.yml`, read from the bus like the N7 rows)
**Source:** use `bus_cmd.py esp32 snapshot` for `esp32.link` and `esp32.status`. Subscribe for ≤ 3 s for `esp32.ranges`.

**Severity:** a "miss" in the table below is **WARN** when `esp32_uwb_require: false` (the default) and **FAIL** when it
is true.

| Row | PASS | miss |
|---|---|---|
| UWB present | `"uwb"` in `caps` | no cap, or `uwb.state` `absent` |
| UWB state | `ready` or `ranging` | `init`, `error`, or no `uwb` object |
| UWB ranging | ≥ 1 fresh range | **always WARN when `participants` < 2** ("no UWB peer"). Otherwise a miss |

On today's drone1 the expected result is three WARN rows and 0 FAIL.

## 5. Fakes
**`tests/fake_esp32.py`**, `uwb=` mode:
- **`absent`** is the default. Byte-for-byte the current behaviour; every existing test must stay unchanged;
- **`present`:**
  - `caps` includes `"uwb"`, and `uwb_config` replies with the effective values;
  - an out-of-range field → `bad_arg` with `field`;
  - it sends `ranges` at `report_hz` for configured fake peers, with `status.uwb`;
- **`late`:** `hello`/`info` without `"uwb"` at first, then `status.uwb.state` `ready` and `info` with the cap;
- **`no_uwb`:** the cap is present but `uwb_config` answers `error`/`no_uwb`, which covers a contract-violating
  firmware;
- **`silent`:** the cap is present and `uwb_config` is never answered.

## 6. Unit tests (laptop)
- **Settings:**
  - the defaults match §5;
  - each range edge, and `guard_ms` ≥ `slot_ms / 2` rejected;
  - the role defaults equal the `settings.py` defaults (a test that loads `roles/esp32/defaults/main.yml`).
- **`uwb_config`:**
  - sent with all fields after `mesh_config`, and resent after a reset;
  - never sent without the cap;
  - the late-caps path;
  - `bad_arg`, `no_uwb` and `silent` → the health of §2.5;
  - the mesh keeps working in every case.
- **`esp32.ranges`:** the payload is exact, `stale_after_ms` is right, a bad entry is dropped, and `ranges` is
  ignored during an OTA.
- **`esp32.status.uwb`:** present, and `null` with the old firmware.
- **The API:**
  - `ranges`, staleness by both rules, and a peer removed;
  - `on_range` fires, and a raising callback is contained;
  - `uwb`, and `None` cases;
  - an end-to-end test of the fake ESP32 (`present`) → the real `swarm-comm` → `Drone()`.
- **Regression:** every N7/N8 test passes untouched.

## 7. Acceptance
**Part A (laptop, no lock):** `make lint` 0 and `make test` green, with the new count. Commit (conventional, the
Sonnet trailer). Then a plain `git rebase automate-setup`, lint and test again, and post
`READY: track/E <sha> (U5 part A)`.

**Part B (drone1, one lock call, `ANSIBLE_SSH_CONTROL_PATH_DIR=~/.ansible/cp-E`).** This needs the drone online with
its ESP32 (`edad59c`) and the FC. Board B is not needed.
1. `make setup HOST=drone1` twice:
   - the first run changes `esp32.env` and restarts `swarm-comm` once;
   - the second run shows **`changed=0`**.
2. `bus_cmd.py esp32 snapshot`:
   - `esp32.service` is `ok`;
   - `esp32.status` has no `uwb` key;
   - `caps` has no `"uwb"`;
   - the journal shows no `uwb_config` sent.
3. `swarm-run uwb_ranges.py --seconds 5` prints "UWB: not available" and exits 0.
4. `make verify HOST=drone1` → 0 FAIL, with three UWB rows WARN.
5. N7 non-regression: `esp32.peers`/`peer_state` are unchanged (`api_read.py` once).

Logs go under `swarm-coord/handover/U5_<timestamp>/`. Post `READY: track/E <sha> (U5 part A+B)`.

**Safety:** no flash, no FC writes, no arming, no reboot, no i2c change. The outage rules apply.

**Part A status:** done, track/E `9165616` (3 commits). The architect reviewed it and reran lint 0 and 1742 passed,
2 skipped.

**Later (U6, with Track G and the user):**
- U4 firmware on a board with a module;
- `uwb.state` `ready`/`ranging`;
- real ranges in `uwb_ranges.py` and `drone.esp32.ranges`;
- verify PASS.

## 8. Review checklist (architect)
- Payloads exactly per §7. `uwb_config` carries every §5 field from the settings, and nothing is hard-coded in the
  service.
- Old firmware: zero behaviour change, zero new errors. UWB never breaks the mesh or crash-loops the service.
- The late-caps path is rate-limited.
- The API staleness rule is documented. Information only.
- Role: idempotent, the knobs in defaults with asserts, verify severity follows `esp32_uwb_require`.
