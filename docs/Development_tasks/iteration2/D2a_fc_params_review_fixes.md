# D2a: fix the parameter-tool review findings (Track D, laptop only)

> **Complete and locally code-approved, 2026-12-04:** `track/D` `9e76a3c` (commits `f4d3c8a`, `9e76a3c`).
> Developer and architect full runs each passed 812 tests / 1 expected skip; lint clean.
> See [handover §12](HANDOVER_Track_D.md#12-d2a-review-fixes-complete-local-code-approved-2026-12-04).
> D2 hardware acceptance and merging remain separate gates.

Authorized by the user after the architect review in [HANDOVER_Track_D.md §11](HANDOVER_Track_D.md#11-architect-review-after-handover-2026-12-04).
This task fixes the two reported defects; it does not resume D2 hardware acceptance or authorize a merge.

## Context and boundaries

- Developer: **GPT-6.1 Sol, medium reasoning effort**. Architect/reviewer: **GPT-6.1 Sol, high reasoning effort**.
- Work only in `/home/akalexsey/AI_Projects/swarm-wt-D`, branch `track/D`, starting at `a3aff8a`.
  Read the current documents from the main tree; do not rebase onto `automate-setup` in this task.
- Binding: main-tree `CLAUDE.md`, iteration 2 plan, `Track_D_FC.md`, D1/D2 task files, coordination rules, and handover §11.
- No SSH, drone lock, deploy, hardware tests, parameter writes or FC reboot. No push, merge, stash or branch rewriting.
  Do not touch the vault, firmware artifacts, user notes, inventory parameter sets or enabled features.
- Read and apply the repository debugging, verification and git-workflow skills. This is a focused regression-test change;
  do not introduce new testing infrastructure, dependencies or packaging.
- The architect explicitly permits a minimal additive change to `app/swarm/mavlink_link.py` and its tests **on track/D**
  if needed to pass the resolved source identity into the connection. Preserve the current behavior of all callers that
  omit the new argument. Do not edit the Track B worktree or branch. B4 remains stable at `346fa52`.

## 1. Preserve every finite float32 value in dumps, backups and JSON

`values._shortest_float32()` currently expands exponent notation using fixed-point formatting with six decimal places.
For example `1e-7` is saved as `0`, and `1.234567e-5` as `0.000012`.

- Preserve a representation that parses back to the exact original finite float32. Scientific notation is acceptable;
  stable rendering and ordinary values such as `0.1`, `1.5` and integer-looking values must remain usable.
- Exercise the public dump/parse and JSON paths, plus a real backup round trip through the existing fake FC. Cover
  positive/negative small values, smallest subnormal and normal values, large finite values and signed zero where
  applicable. A deterministic sample of float32 bit patterns is useful; no new dependencies are needed.
- Demonstrate that focused regression tests fail before the production fix and pass afterward. Do not weaken existing
  comparison, backup-before-write or idempotency checks.

## 2. Keep resolved and transmitted vehicle identity consistent

`link.open_link(Settings)` currently ignores the resolved sysid when creating the connection. The shared helper separately
reads process `FC_SYSID`, so flags or settings read from a file can select a target different from the transmitted source.
An id write updates only `FcClient.fc_sysid`; subsequent outgoing messages retain the old source identity.

- The actual connection must use the resolved sysid for the onboard-computer source, including `--sysid` and
  `drone.env` fallback when no process `FC_SYSID` is exported. Keep component 194 and the onboard heartbeat unchanged.
- After a successful vehicle-id change (`MAV_SYSID` and legacy `SYSID_THISMAV`), subsequent transmissions must use the
  correct new source and target ids. Preserve explicit readback, freshness/disarmed checks, write ordering and error
  handling. Inspect how pymavlink actually stores the source id before choosing the smallest implementation.
- Add boundary tests that exercise the real `open_link()` and shared connection helper with a mocked pymavlink transport;
  do not hide the bug by replacing `open_link()` in all identity tests. Cover environment/flag mismatch, file fallback,
  default behavior of existing callers, and transmissions following an id write. Verify on the packet-producing object,
  not only on a new bookkeeping attribute. Demonstrate red/green for these regressions too.
- Do not add any arm, mode or RC override path, and do not redesign the link API beyond the minimum needed here.

## 3. Verification and finish

- Make one conventional commit per finding, with accurate `Co-Authored-By: Codex <noreply@openai.com>` attribution.
  Do not use the historical Claude attribution from older task templates for new Codex work.
- Run focused tests during each fix, then `make lint` and the complete `make test` on the final tree. Baseline:
  763 passed, 1 skipped (laptop pymavlink absent); lint 0 failures, 198 files.
- Known local environment: use `ANSIBLE_LOCAL_TEMP`, `ANSIBLE_REMOTE_TEMP` and `ANSIBLE_HOME` under `/tmp`.
  Full tests need local IPC sockets permitted. Use narrowly scoped sandbox escalation where needed for the D worktree,
  git metadata or local tests; never broaden deployment permissions or change global configuration.
- Keep evidence under `/home/akalexsey/AI_Projects/swarm-coord/handover/D2a_review_fixes_20261204/`.
- Post `READY: track/D <sha> (D2a review fixes, laptop only)` and evidence on the board. Report commits, files,
  red/green results, final counts and any deviations to the architect. Then stop.
- The architect reviews the fixes and independently reruns appropriate checks. A new baseline on the FC, D2 hardware
  acceptance, and the B-then-D merge remain separate later steps requiring the user's go-ahead.
