# B4 handover: M7 stage 2 + spec §1.3.9: COMPLETE (2026-12-04 16:08)

**Update 16:08:** the developer finished every remaining step before the pause took effect, and posted READY.
- **d:** the captured Pi heartbeat is sysid 1, comp 193, type 18, autopilot 8. No sysid 255 observed.
- **e:** `ExecStartPre` rfkill unblock exit 0 (`CAP_NET_ADMIN` only). 0 `would block` lines. The soak is in the table below.
- **h:** the `systemd-rfkill` journal for this boot has `-- No entries --`.
- `make lint` 0 failures; `make test` 547 passed, 1 skipped.

**Left:** the architect merges (rebase `track/B` onto `automate-setup` first: docs-only drift), then stage 3 with the user.
The section "Still to do" below is obsolete.

## Original pause note (16:05)

Paused by the user. Code is on `track/B` at **`346fa52`**, rebased onto `automate-setup`. It is not merged and not
`READY` yet. The developer's logs are copied to `/home/akalexsey/AI_Projects/swarm-coord/handover/B4_logs/`
(`b4_*` = first run, `b4r_*` = resumed run).

## Commits on `track/B`
- `346fa52` feat(mavlink): Pi clients identify as onboard computer (spec 1.3.9)
- `117b744` chore(wifi_guard): handler comment, make deploy loads the handlers
- `422fc2c` fix(wifi_guard): disable rfkill state restore, restart guard on app deploy
- the M7 stage 1 commit before them

The architect code-reviewed `346fa52`: OK. One nit: the `mavlink_router` verify probe doesn't pass `FC_SYSID`, so it
always uses sysid 1.

## Acceptance on drone1: done (evidence in the logs)

| Step | Result |
|---|---|
| b, the setup pair | First run: `ok=272 changed=9` / `ok=268 changed=0`. Resumed run: `ok=271 changed=2` / `ok=268 changed=0` (`b4r_setup.log`) |
| c, `make verify` | `100 PASS, 0 WARN, 0 FAIL` (`b4_verify.log`, `b4r_verify.log`) |
| e, `monitor` | Active from 15:35:31. 10-min soak 15:38–15:48, sampled every 2 min: disarmed, heartbeat 0.4–0.5 s old, **jumper `not fitted`**, Wi-Fi unblocked, `NRestarts=0`, `throttled=0x0`, guard CPU 1–2 %, memory 10.6 % (`b4r_soak.log`) |
| f, the runtime CLI + Ansible re-apply | `changed=2` / `changed=0`. NOTICE printed: "holds 'monitor' … inventory says 'off' … overwritten with 'off'" |
| g, the deploy restart | Monitor + touch + deploy → the guard restarted. Deploy again → `changed=0`. Guard off + touch + deploy → it stays inactive (`b4_g.out`) |
| h, the reboot | `rebooted: true`, 69 s (`b4_reboot.out`). The user's real power-cycle at about 15:01 was a second reboot. drone1 came back with Wi-Fi on and the rfkill units `masked` |
| i, the end state | Final pair `changed=0` / `changed=0` (`b4_f1.log`, `b4_f2.log`). After the resumed run, `make services`: `changed=2` (NOTICE, back to `off`) / `changed=0` (`b4r_off1.log`, `b4r_off2.log`) |

**drone1's state when paused:**
- the guard is `off`, inactive and disabled;
- `systemd-rfkill.{socket,service}` are masked;
- Wi-Fi is unblocked;
- `mavlink-router` and `swarm.target` are active.

That is the correct end state.

## Still to do when resumed (no repeat of the above)
1. **d, the identity evidence:** show the captured Pi heartbeat: sysid 1, comp 193 (tools), type 18, autopilot 8, never 255.
   `b4r_listen.py` exists (an observer on 14551, comp 199), but its output wasn't saved.
   Also run `swarm-run fc_heartbeat.py --count 2`.
2. **e, the privilege evidence:** `journalctl -u swarm-wifi-guard --since 15:35 --until 15:50`. The `ExecStartPre`
   rfkill unblock must exit 0 under `CAP_NET_ADMIN`, and there must be no `would block` lines.
3. **h, the journal check:** `journalctl -b -u systemd-rfkill.service -u systemd-rfkill.socket --no-pager` must show no runs.
4. **The finish:**
   - rebase onto `automate-setup`. Track D may have merged into `mavlink_link.py`: stop on a conflict there;
   - `make lint && make test`;
   - post `READY: track/B <sha> (M7 stage 2 + 1.3.9)` on the board, and report.

Items 1–3 are read-only, so they need no setup run. About 15 minutes of work.

## After B4: stage 3 (`enforce`, with the user at the drone, propellers off)
- arm detection;
- Wi-Fi off while armed;
- Wi-Fi back about 10 s after disarm;
- the FC unplugged → Wi-Fi stays on;
- the ground jumper fitted → Wi-Fi forced on;
- `wifi-guard off` restores Wi-Fi at once;
- the next Ansible run re-applies the inventory mode.
