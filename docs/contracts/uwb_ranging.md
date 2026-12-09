# UWB ranging: contract v1

> **Status: approved by the user on 2026-12-06** (milestone U0, plan
> [02_Iteration2_plan.md](../Development_tasks/02_Iteration2_plan.md) §4b). Version 1.
> **Amended 2026-12-07 (user):** `max_range_m` range 5–60 (§5), the report keeps millimetres; every multi-byte field
> is little endian (§3.1, §4.1, §4.2); the schedule owner is the lowest MAC among nodes with working UWB (§4).
> **Binding for:** Track G (ESP32 firmware) and Track E (Pi side, U5).
> **Owner:** architect. Tracks don't edit this file; they propose changes on the board.
> **Where the rules live:**
> - §6 is the normative text of UART protocol **v2.1** ([esp32_uart_protocol.md](esp32_uart_protocol.md) §12 points here);
> - §7 is the normative text of the bus `esp32.ranges` additions ([swarm_bus.md](swarm_bus.md) §8 points here).
>
> Hardware source: [ESP32_DW3000_integration.md](../hardware/ESP32_DW3000_integration.md) (user, 2026-12-06).

## 1. Scope

- Every drone carries one **UWB3000F00 (Qorvo DW3000)** module on its ESP32, over SPI.
- The ESP32 measures the **distance to every other drone** with double-sided two-way ranging (DS-TWR). It reports
  the results to the Pi.
- **Information only.** In iteration 2, no service uses UWB distances to move the drone or to change the FC's
  behaviour. Relative positioning and collision avoidance from UWB come in later stages.
- Out of scope:
  - angle of arrival (PDoA);
  - anchors or a fixed infrastructure;
  - positions;
  - UWB data transfer.

## 2. Hardware

| Item | Value |
|---|---|
| Module | UWB3000F00 (DW3000), 3.3 V from its **own AMS1117 #2**, about 100 mA peak, 10 µF + 100 nF at VCC |
| SPI | VSPI, mode 0. **≤ 2 MHz until DEV_ID reads correctly**, then the fast rate (default 8 MHz, maximum 16 MHz) |
| DEV_ID | `0xDECA0302` (DW3000, non-PDoA). All ones (`0xFFFFFFFF`, MISO pulled up: nothing there) → state `absent`. **Any other value, including all zeros** (something drives MISO but doesn't answer) → state `error`, `dev_id` = the value read (§6.3; amendment 2026-12-08, G2 review item 4) |
| SCK / MISO / MOSI | ESP32 GPIO18 / 19 / 23. **ESP32** GPIO23, not to be confused with **Pi** GPIO23 (ESP32 EN) |
| CS | ESP32 **GPIO4**, active low (decision G-P1, §2.1) |
| IRQ | ESP32 **GPIO34**, input-only, active high, rising edge. The module's 100 kΩ pull-down holds it low (no internal pull on GPIO34) |
| NRSTn | ESP32 GPIO27, **open-drain only**: drive low for 2 ms, release (input), wait 5 ms before SPI. **Never drive high** |
| WAKEUP / EXTON | WAKEUP tied to GND, EXTON not connected. The firmware never uses DW3000 sleep in iteration 2 |
| UWB channel | **9** (≈ 7.99 GHz, 499 MHz bandwidth). Channel 5 is allowed through config |
| Preamble / data rate | 64 symbols, PRF 64 MHz, 6.8 Mbit/s, preamble code 9. Same on every drone; changeable only by a contract change |
| SFD | **Decawave 8-symbol SFD** (`DWT_SFD_DW_8`, as in Qorvo's examples), PAC 8, no STS. Same on every drone; changeable only by a contract change (added 2026-12-08, user OK: the code already used it, G2 review item 3) |
| TX power | The Qorvo reference value for the channel. **No boost** (EU limits for generic UWB, indoor use) |

### 2.1 Decision G-P1: CS and IRQ pins (**decided 2026-12-06 by the user: option A**, CS GPIO4, IRQ GPIO34)

The approved pin registry, the UART contract §10, the firmware README and `sw_ranging.h` reserve **CS = GPIO4,
IRQ = GPIO34**. The pinout document uses **CS = GPIO5, IRQ = GPIO4**.

| Option | CS | IRQ | For | Against |
|---|---|---|---|---|
| **A (recommended)** | GPIO4 | GPIO34 | Matches every approved document and the common ESP32 + DW3000 reference layout. No strapping pin. GPIO34 is input-only with no internal pull, which suits the module's own 100 kΩ pull-down | GPIO34 can't be an output (it never needs to be) |
| B (pinout document) | GPIO5 | GPIO4 | Already drawn | GPIO5 is a strapping pin (SDIO timing). It is harmless in practice, because the module's CSn is an input, but it breaks the project rule "never a strapping pin". The registry, the contract §10 and the README must change |

The firmware still takes both pins from Kconfig (`CONFIG_SW_UWB_PIN_CS`, `CONFIG_SW_UWB_PIN_IRQ`); the defaults are 4
and 34.

## 3. Ranging method: DS-TWR, 3 messages, over UWB

```
initiator I                               responder R
  POLL   ── t1 (tx) ───────────────► t2 (rx)
         t4 (rx) ◄─────────────── t3 (tx) ── RESP
  FINAL  ── t5 (tx), carries t1,t4,t5 ─► t6 (rx)
                                     R computes the distance
  ◄──────── RANGE_REPORT over ESP-NOW (broadcast) ─────────
```

- Round and reply times: `Ra = t4 − t1`, `Da = t5 − t4`, `Rb = t6 − t3`, `Db = t3 − t2`.
- **Time of flight:** `ToF = (Ra·Rb − Da·Db) / (Ra + Rb + Da + Db)`, in DW3000 time units
  (1 unit = 1 / (128 · 499.2 MHz) ≈ 15.65 ps).
- **Distance:** `d = ToF · c`, with `c = 299 702 547 m/s` (air).
  - The antenna delay is subtracted inside the timestamps, through the DW3000 TX/RX antenna delay registers.
  - `d < −0.5 m` or `d > max_range_m` (default 60 m) → the exchange is **invalid**.
- **Timestamps** are 40-bit. Every difference is computed modulo 2⁴⁰. This one formula covers wrap-around and a clock
  offset of ±20 ppm between the boards; no other drift correction is needed.
- **Quality** (0–100), from:
  - the first-path power against the total RX power;
  - the clock offset read from the DW3000 carrier integrator.

  The exact formula is Track G's choice, documented in the firmware README.
- **Filter** per peer: the median of the last `filter_n` valid ranges (default 5), plus a gate. A sample more than
  `gate_m` (default 1.0 m) from the median is dropped and counted as `outlier`. The reported value is the filtered one.

### 3.1 UWB frame (on the DW3000, not ESP-NOW)

An IEEE 802.15.4 data frame. Frame control `0x8841`: data, PAN ID compression, 16-bit short addresses.
**Every multi-byte field (here, in §4.1 and in §4.2) is little endian**, the low byte first, as in IEEE 802.15.4,
the DW3000 and the ESP-NOW air frame (UART contract §10). Then:

| Bytes | Field |
|---|---|
| 1 | `seq` (802.15.4 sequence number) |
| 2 | PAN ID `0x5357` ("SW") |
| 2 | dst short address = the responder's or initiator's **slot index** (§4) in the low byte, `0x00` in the high byte |
| 2 | src short address, the same encoding |
| 1 | `type`: `0x01` POLL, `0x02` RESP, `0x03` FINAL |
| 2 | `cycle` (low 16 bits of the schedule cycle counter, §4) |
| 15 | FINAL only: `t1`, `t4`, `t5`, each 40-bit little-endian |
| 2 | CRC (added by the DW3000) |

- A frame with another PAN ID, another `cycle`, an unknown `type` or the wrong length is ignored and counted.
- Frames are sent with **delayed TX**: RESP at `t2 + reply_delay`, FINAL at `t4 + reply_delay`. `reply_delay` defaults
  to 1.5 ms. U3 tunes it to the ESP32's SPI and IRQ latency.

## 4. Schedule (TDMA on the mesh time base)

- **Participants:** the peers whose ANNOUNCE has the capability bit `SW_AIR_CAP_RANGING` set, plus this node, sorted
  by MAC. A node sets the bit only while its UWB state is `ready` or `ranging`.
- **The schedule owner** is the node with the **lowest MAC among the participants**, i.e. the live nodes with working
  UWB (user, 2026-12-07). It need not be the mesh time-base reference: a node without UWB (module absent or
  broken, or older firmware) can be the time-base reference but never owns the schedule. Followers accept
  `RANGE_SCHED` from any sender; the slot times still use the shared mesh time base.
  - It broadcasts `RANGE_SCHED` (ESP-NOW type `0x14`) every `sched_ms` (default 1000) and on every participant
    change.
  - The other nodes follow the **newest** `RANGE_SCHED` they've received. A node that isn't in the list, or that has
    had no `RANGE_SCHED` for 3 × `sched_ms`, **sends no UWB frames**.
- **Slots:** one slot per **unordered pair** (i < j by slot index), in lexicographic order. The node with the lower
  index is the initiator.
  - With n participants there are `n(n−1)/2` slots per cycle.
  - Cycle time = slots × `slot_ms`. Example: 5 drones = 10 slots × 10 ms = 100 ms, so every pair is ranged at 10 Hz.
- **Slot timing on the mesh clock:** `slot_start = epoch_ms + (cycle · slots + k) · slot_ms`.
  - The initiator sends POLL at `slot_start + guard_ms` (default 2 ms).
  - The responder enables its receiver from `slot_start` to `slot_start + slot_ms − 1`.
  - Neither node touches the UWB radio outside its own slots.
- **Requirement:** time-base error < `guard_ms`. U3 measures the real error. If it's larger, the fix is a larger
  `guard_ms`/`slot_ms` (a config change), not a protocol change.

### 4.1 `RANGE_SCHED` payload (ESP-NOW type 0x14, inside the existing air frame)

| Bytes | Field |
|---|---|
| 1 | `version` = 1 |
| 4 | `epoch_ms` (mesh time of cycle 0, slot 0) |
| 2 | `slot_ms` |
| 1 | `guard_ms` |
| 1 | `n` (participants, 2–8) |
| 6 · n | participant MACs, in slot-index order |

### 4.2 `RANGE_REPORT` payload (ESP-NOW type 0x13, broadcast by the responder after each exchange)

| Bytes | Field |
|---|---|
| 1 | `version` = 1 |
| 2 | `cycle` |
| 1 | initiator slot index |
| 1 | responder slot index |
| 2 | distance in **mm** (unsigned, filtered on the responder; `0xFFFF` = invalid) |
| 1 | quality (0–100) |

- The initiator takes its own range to the responder from this report.
- Every other node may keep it for the later distance matrix (not reported to the Pi in iteration 2).
- ESP-NOW types `0x10`–`0x12` (POLL/RESP/FINAL over ESP-NOW) stay reserved and **unused**: those messages travel over
  UWB (§3.1).

## 5. Configuration (all values in `uwb_config`, §6.1)

| Field | Default | Range | Notes |
|---|---|---|---|
| `enable` | `true` | bool | `false` = module idle, capability bit cleared |
| `channel` | 9 | 5, 9 | All drones must match |
| `slot_ms` | 10 | 5–50 | |
| `guard_ms` | 2 | 1–10 | Must be < `slot_ms / 2` |
| `sched_ms` | 1000 | 200–5000 | Schedule owner only |
| `reply_delay_us` | 1500 | 500–5000 | |
| `ant_delay` | 16385 | 15000–17500 | DW3000 time units, the same value for TX and RX. **Per board**, from calibration (U3) |
| `filter_n` | 5 | 1–15 | 1 = no median |
| `gate_m` | 1.0 | 0.1–10 | |
| `max_range_m` | 60 | 5–60 | A reading above it is a measurement error and is dropped. The upper limit stays below what `RANGE_REPORT` can carry (uint16 mm, 65.534 m), so a long range is always reported as an error, never cut off by the field size (user, 2026-12-07). The modules' real range is expected to be a few tens of metres |
| `report_hz` | 5 | 1–5 | Rate of the `ranges` UART line. **≤ 5 while the link is at 115200** (§6.4) |

## 6. UART additions (become UART contract v2.1; additive, `proto` stays 2)

### 6.1 Pi → ESP32
| Command | Fields | Reply |
|---|---|---|
| `uwb_config` | any field of §5, all optional | `{"evt":"uwb_config", ...the effective values}`. Out of range or inconsistent → `bad_arg` with `field`. **Not stored in NVS:** `swarm-comm` sends it after every `hello`, as it does `mesh_config` |
| `uwb_status` | – | `{"evt":"uwb_status", ...§6.3}` |

### 6.2 ESP32 → Pi (unsolicited)
| Event | Fields | When |
|---|---|---|
| `ranges` | `t` (mesh ms), `r`: list of `{"peer": id, "distance_m": float (3 decimals), "quality": int, "age_ms": int}` | every 1/`report_hz` s while ranging, with one entry per peer that has a valid range younger than 1 s. **Droppable** in the same way as `peer_state` |
| `range` | (the reserved name from v2 §8.2) | **not used.** Batching replaces it (§6.4) |

### 6.3 Status
- `caps` (in `hello`/`info`) contains `"uwb"` once DEV_ID has read correctly **since boot**.
- `status` (every 5 s) gets the field `uwb`:
  `{"state": "absent"|"init"|"ready"|"ranging"|"error", "dev_id": "0xDECA0302"|null, "participants": n, "ok": n, "fail": n, "outlier": n, "sched_age_ms": n}`.
- **Only in state `error`** (amendment 2026-12-09, G3a A4-diag; additive, receivers keep unknown fields in `raw`), two
  more fields say why:
  - `"err"`: the step that failed: `"dev_id"` (wrong DEV_ID, §2), `"idle_rc"` (the chip never reached IDLE_RC after the
    reset), `"spi"` (DEV_ID read back wrong, or the rate change was refused, at the fast SPI rate), `"probe"` (the
    vendored driver did not recognise the chip), `"config"` (`dwt_configure` failed: receiver calibration), `"pll"` (the
    PLL is not locked after the configuration; `config`/`pll` also after a failed re-configuration at run time), `"run"`
    (any other run-time failure after a good start-up);
  - `"err_val"`: `"0x…"` (8 hex digits) or null, the raw register behind `err`: `dev_id` and `spi` → the DEV_ID value read;
    `idle_rc`, `probe`, `config`, `pll` → SYS_STATUS, read once at the slow SPI rate just before the bus is released
    (null if that read was refused); `run` → null. Diagnosis only: no receiver may act on these values.
  Both fields are absent in every other state.
- **A missing or dead module never stops the mesh or the UART link.** State `absent`: no `"uwb"` in `caps`,
  `uwb_config` replies `{"evt":"error","reason":"no_uwb"}`. Everything from v2 works unchanged.
- While an OTA runs, UWB is paused like the mesh (v2 §8.2a).

### 6.4 Link budget at 115200 (adds to v2 §9)
- A `ranges` line with 4 peers is about 300 B. At 5 Hz that's ≈ 1.5 KB/s.
- With `peer_state` (5.2 KB/s), the total is ≈ 6.7 KB/s, or 58 % of the link. That's under the 70 % rule.
- 10 Hz needs the reserved `link_baud` switch first (v2 §9).

## 7. Bus additions (become bus contract v1.x; namespace `esp32`, decision D2)

| Topic | Rate | Payload |
|---|---|---|
| `esp32.ranges` | per UART `ranges` line | `ranges`: list of `{"peer", "distance_m", "quality", "age_ms"}`; `stale_after_ms` = 3000 / `report_hz` |
| `esp32.status` | (exists) | adds the `uwb` object of §6.3 |
| `esp32.link` | (exists) | `caps` may contain `"uwb"` |

**API (N8 extension):**
- `drone.esp32.ranges`: dict peer id → `Range(distance_m, quality, age_ms, stale)`;
- `drone.esp32.on_range(cb)`;
- `drone.esp32.uwb`: the status object.

Read-only: no lease is needed.

## 8. Inventory (Ansible)
- `esp32_uwb_enable: true` (group);
- `esp32_uwb_channel: 9` (group);
- `esp32_uwb_ant_delay: 16385`, per drone in `host_vars`, after calibration;
- `esp32_uwb_require: false`. When false, a missing module is WARN in `make verify`, not FAIL.

`swarm-comm` renders `uwb_config` from these values (Track E, U5).

## 9. Decisions (user, 2026-12-06)
1. ~~G-P1 pins (§2.1).~~ **Decided:** option A (user, 2026-12-06).
2. Ranging only between drones, no anchors (§1): **agreed**.
3. ~~`report_hz` ≤ 5 until `link_baud` exists (§6.4).~~ **Agreed** (user, 2026-12-06). Information only (§1): **agreed**.
4. Pairwise slots (§4): **agreed.**
   - A one-to-many exchange (one POLL, the RESPs one after another, one FINAL) needs about 40 % fewer UWB frames
     for 5 drones.
   - It is a later optimisation. It changes only §3.1/§4 (firmware-internal), not §6/§7, so the Pi side never notices.
5. Contract approved as a whole: **yes** (user, 2026-12-06).
