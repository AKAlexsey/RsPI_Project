# D2: N2a phase 2, `fc-params` + `fc_params` on drone1 (Track D)

> **SUSPENDED 2026-12-04 16:00 (user).** Steps 1–4 are done; step 5 was killed in role `common` (no FC write).
> To resume, start from step 4. See [HANDOVER_Track_D.md](HANDOVER_Track_D.md).

> **Baseline correction after D2a (2026-12-04):** review fixes are locally approved at `track/D` `9e76a3c`.
> Before resuming step 4, deploy the patched tool and take a **new read-only baseline before any FC write**.
> Use that new baseline for step 4's comparison; the historical dumps were formatted by the old tool and can have
> lost precision. Hardware work still needs the user's go-ahead. See handover §12.

Architect task for Track D, 2026-12-04. It continues [D1_N2a_fc_params.md](D1_N2a_fc_params.md); every rule in D1 still
applies. Binding: [02_Iteration2_plan.md](../02_Iteration2_plan.md) §4 N2 and [Track_D_FC.md](Track_D_FC.md) §6–§7.

## 0. Gates (the architect checks them before starting this task)
- D1 is **code-approved** (architect review 2026-12-04, track/D `accba58`). It is **not merged**: with `features.fc_params: true`,
  any other track's `make setup` would write FC parameters that haven't been verified. track/D is merged only after this task is APPROVED.
- **B4:** it brings the onboard identity, `fc_sysid`/`FC_SYSID` and `COMPONENT_PARAMS` in `mavlink_link.py`.
  **Changed 2026-12-04 (user: go ahead; the B4 session ran out of tokens):** B4 is code-reviewed by the architect but
  not merged. D2 rebases track/D onto **track/B `346fa52`**. Merge order: track/B first, then track/D (fast-forward).
  Don't edit any Track B file. A B4 problem you find goes in the report.
- **Done 2026-12-04:** the user confirmed that drone1 is on, the FC is on battery, connected by USB, and **the propellers are off**. No step
  arms the FC or reboots it, but every step writes or reads FC parameters.
- Nobody else holds `drone1.lock`.

## 1. Before the drone
1. `git rebase --onto track/B automate-setup track/D`. This replays only D's own commits onto track/B `346fa52`.
   track/B lacks only `automate-setup`'s **docs** commits (checked by the architect); read the docs from the main tree.
   At merge time the architect rebases B onto `automate-setup`, then D onto B.
2. The link factory in `app/swarm/fcparams/` now calls `mavlink_link.connect(..., component=mavlink_link.COMPONENT_PARAMS)`
   for real, and sends heartbeats with `mavlink_link.send_heartbeat`. Delete anything D1 had to stub for this.
3. Review fixes from D1 (architect, 2026-12-04):
   - **should-fix:** `roles/fc_params/defaults/main.yml:28` `fc_params_port: 14554` duplicates the inventory. Derive it from
     `mavlink_router_endpoints` (the entry named `params`), and assert that the entry exists.
   - **should-fix:** `roles/fc_params/defaults/main.yml:13` `fc_sysid | default(1)`. Once B4 is merged, remove the fallback.
     A missing `fc_sysid` must fail; it must never silently become 1.
   - **should-fix:** `fc_sysid` must be unique across the drones. Two FCs with the same `SYSID_THISMAV` break the swarm.
     The role asserts it over `ansible_play_hosts` (run once), and a test covers it.
4. `make lint && make test` green.

## 2. Drone steps (in this order; steps 2–6 under ONE `flock` and your own `ANSIBLE_SSH_CONTROL_PATH_DIR`)

| # | Step | Evidence |
|---|---|---|
| 1 | **Read-only baseline, before any write.** Run `make deploy HOST=drone1` (app only). Then, over ssh, run `/opt/swarm/venv/bin/python -m swarm.fcparams dump` from `/opt/swarm/app`, through the `tools` endpoint 14553. The `params` endpoint 14554 doesn't exist before the setup run, and nothing else may be using 14553 at that time. Save the dump as `backups/fc_params/drone1/baseline-<UTC>.param` on the laptop (gitignored). Also read `AUTOPILOT_VERSION` (the firmware version) | Number of parameters, firmware version, the time the dump took |
| 2 | **Check the names and units.** Note: the ArduCopter docs give `FENCE_ALT_MAX` a range of 10–1000 m; a `PARAM_SET` isn't range-checked, so 1.5 should read back. Report what the FC returns. Every name in the enabled sets (D1 §5) must be in the baseline. Check the units (`FENCE_ALT_MAX` in m, `WPNAV_SPEED` in cm/s) against the ArduCopter docs of that firmware version. If something differs: fix `fc_params.yml`, commit, and report it | A table: name, baseline value, wanted value, unit, OK |
| 3 | **Matek placeholder** (user, 2026-12-04: the sensor comes later, in stages). Add the set `flow_matek` to `fc_params.yml`. It's **defined but not enabled**. Add the variable `fc_params_matek_serial: null` (the SERIAL port number). The set holds `SERIAL{n}_PROTOCOL: 32` (MSP), `SERIAL{n}_BAUD`, `FLOW_TYPE` (MSP) and `RNGFND1_TYPE` (MSP). Check every name in the baseline, and use the values for this firmware. If the set is enabled while the serial is `null`, the role fails with a clear message (assert). A test covers it. **Nothing from this set is written in this task** | The set's names found in the baseline (`FLOW_TYPE` can be missing if the build has no optical flow: report it) |
| 4 | `make check HOST=drone1`: shows the fc_params diff and reports changed for it. Then dump again and compare with step 1: they must be identical **apart from the `STAT_*` counters** (e.g. `STAT_RUNTIME`, which changes on its own; seen on 2026-12-04) | The diff output, and `cmp` of the two dumps |
| 5 | **Setup pair**, under the same lock. The first `make setup HOST=drone1` adds the `params` endpoint (router restart), installs the role and applies the diff. The second run must show `changed=0` | Both PLAY RECAPs verbatim, the apply JSON (written, read back, `reboot_required`), the backup file on the drone and on the laptop |
| 6 | `make verify HOST=drone1` | 0 FAIL, and the fc_params rows |
| 7 | **The drift test (the only manual write).** Run `fc-params set WP_SPD 0.6`. `make verify` must FAIL and name `WP_SPD`. (ArduCopter 4.7.3 has `WP_SPD` in m/s; `WPNAV_SPEED` doesn't exist.) `make setup` puts it back (changed). `make verify` must then PASS. A backup must exist before the manual set | The verify rows before and after, and the backup list |
| 8 | Release the lock | |

**Not in this task:**
- armed refusal on the real FC (only with the user present; it's proven with the fake);
- `--reboot`;
- every N2b set and every fence enable/action parameter (that's waiting for the user's decision);
- `FENCE_ENABLE`.

If any step leaves drone1 unreachable: stop, release the lock, post OUTAGE (Track_D_FC.md §6).

## 3. Finish
- `make lint && make test` green after the rebase onto track/B.
- Make conventional commits with the trailer `Co-Authored-By: Claude Sonnet <noreply@anthropic.com>`. Never push or merge.
- Post `READY: track/D <sha> (N2a phase 2, drone1)` and 3 evidence lines on the board.
- Report to the architect:
  - the evidence column of every step, verbatim where it's a RECAP or a verify table;
  - deviations, with the reasons;
  - the firmware version;
  - every name that differed from D1 §5.
