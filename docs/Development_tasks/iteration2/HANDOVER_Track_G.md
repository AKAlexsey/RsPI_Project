# Handover: Track G (UWB), task G2 / U2, in progress

> **Superseded 2026-12-07:** G2a was resumed, finished (`track/G` `292b134`) and reviewed. Current state:
> [G2_U2_dw3000_driver.md](G2_U2_dw3000_driver.md) §8–§9. The text below describes the earlier interruption.

Written 2026-12-07 by the architect, updated after the user stopped the G2a developer. No agent is working in the
worktree. The backup holds the final state.

**`make test` is broken in the worktree:** `test/Makefile` (modified) lists `test_uwb_node.c` and `test_uart_uwb.c`,
which don't exist yet.

## 1. State
| Item | State |
|---|---|
| G1 (U1) | Done, merged: firmware `main` `7db17bf` |
| G2a (code, laptop only) | **In progress. Nothing committed.** `track/G` is still at `7db17bf`; untracked files plus a modified `test/Makefile` |
| G2a review | Not started |
| G2b (boards A/B) | Not started. No serial port was opened, nothing flashed; both ports were free at 12:44 |
| Tests / builds | **None run** on the new code, as far as the evidence folder shows |

- Task: [G2_U2_dw3000_driver.md](G2_U2_dw3000_driver.md). Track context: [Track_G_UWB.md](Track_G_UWB.md).
- Worktree `/home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G`, branch `track/G`.
- Evidence so far: `/home/akalexsey/AI_Projects/swarm-coord/handover/U2_20261207/` (verbatim licence, upstream file hashes).

## 2. Backup
`/home/akalexsey/AI_Projects/swarm-coord/handover/G_20261207_1243_suspend/`: git bundles of both repos,
`wip_tracked.patch`, `wip_untracked.tar.gz`, the worktree's agent config, a board copy, `SHA256SUMS`.

Needed only if the worktree is lost: restore `track/G` from the bundle, then
`git apply wip_tracked.patch` (skip if empty) and `tar -xzf wip_untracked.tar.gz -C <worktree>`.

## 3. Files present (unreviewed)
| Path | Content |
|---|---|
| `components/uwb_esp/dw3000/` | Vendored Qorvo driver, `platform/deca_compat.c` + `deca_ull.h`, two licence files |
| `components/uwb_esp/include/` | `sw_dw_drv.h`, `sw_dw_port.h`, `sw_uwb_node.h` |
| `components/uwb_esp/` | `sw_dw_drv.c`, `sw_dw_reg.c`, `sw_uwb_node.c` |
| `components/uwb/include/sw_uwb_status.h` | Status type |
| `test/uwb_fake_dw.{c,h}`, `test/test_uwb_dw.c` | Fake DW3000 and a first test (never run, as far as the evidence shows) |
| `test/Makefile` | Track G U2 block: builds `uwb_esp` and the vendored driver on the host, warnings off (`-w`) for vendored sources |

**Not there yet:** component `CMakeLists.txt` and Kconfig, the ESP-IDF SPI/GPIO port, `test_uwb_node.c`, `test_uart_uwb.c`,
UART v2.1 (`components/link/`, `src/`), `tools/uwb_check.py` + its test, the vendored code's provenance note,
the README section, any commit.

## 4. Licence (settled)
The architect approved vendoring `LicenseRef-QORVO-2` with conditions; the `A:` line is on the board under Track G.
The verbatim text in the evidence folder **matches** the approved conditions.

Still owed: the provenance note (URL, **upstream commit hash**, version, local modifications, "third-party copy,
not checked against Qorvo's own release"), the README notice, and the licence text in the U4 release package.
Source: `github.com/br101/dw3000-decadriver-source` (driver 08.02.02). The firmware repo has a GitHub remote:
a push publishes this code. Nothing is pushed.

## 5. Resume
1. Make sure the old developer is no longer running (only one agent may work in the worktree).
2. `cd /home/akalexsey/AI_Projects/swarm-esp32-fw-wt-G && claude`, paste the prompt from
   [Track_G_UWB.md](Track_G_UWB.md) (below its line), then:

```
Resume G2a from the uncommitted work in this worktree. Read
/home/akalexsey/AI_Projects/Swarm_Intelligence/docs/Development_tasks/iteration2/HANDOVER_Track_G.md first.
Review what is already there before extending it. Licence is approved (board, "A (Claude architect...").
Laptop only: do not open any serial port. Commit per module group as soon as a group builds and its tests pass.
Stop after "G2a done <sha>" on the board and wait for the architect's review.
```

## 6. G2a acceptance (G2 §6 items 1, 2, 8, 9)
- `make test` ≥ 8,443,786 and `make fuzz` ≥ 31,356,268 checks, 0 failures; `make sim-check` 23 PASS;
  `make tools-test` green; coverage of the new pure-C parts ≥ 95 %.
- pio `esp32dev` and `esp32dev_meshtest`: 0 warnings; RAM/flash against `edad59c`; image fits the OTA partition.
- No path drives GPIO27 high; no TX power boost; no `ESP_ERROR_CHECK` on the detection path.
- README "UWB ranging": driver, pins/Kconfig, boot flow, threading.

## 7. Architect review points
- Module absent: no `"uwb"` cap, no delay to `hello`, no retry loop or `abort()`, no IRQ handler, no SPI traffic
  after the DEV_ID check. Look for unbounded waits inside the vendored driver.
- `deca_compat.c` is 3,515 lines: establish what is upstream and what was changed (compare with
  `vendor_upstream_sha256.txt`).
- SPI bus init must not claim GPIO5; GPIO27 open-drain including the order of level and direction calls.
- Engine and bridge called only from the mesh task; `tx_stamp` exact.
- UART v1/v2 unchanged; worst-case `status` line ≤ 512 B; `smoke.py`, `smoke_v2.py`, `pair_v2.py` unmodified.
- `uwb_check.py` must also run against `edad59c` and resolve a 50 ms boot-to-`hello` difference.

## 8. Then G2b
G2 §5 and §6 items 3–7 and 10. Discover the boards by MAC, post `BOARDS IN USE` first. At 12:22 they appeared as
`usb-0:2` (ttyUSB0) and `usb-0:5` (ttyUSB1). Release image for baseline and restore:
`swarm-coord/firmware/esp32/` (`edad59c`, checksums OK on 2026-12-07). Module setup, TX/RX and timestamps stay
unproven until U3.
