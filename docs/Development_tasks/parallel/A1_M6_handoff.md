# Track A (M6, `services` role): handoff prompt

> **Status 2026-12-03:** M6 is done; this prompt is history. Accepted on drone1 and merged (`eb6f05a`). The review fixes
> on `track/A` passed acceptance a–f on drone1: entry checks, reload before the deploy
> restart, restart only an active `swarm.target`, one shared `swarm_target`. Rebased onto M4 and merged
> (`8fa7c60`..`cf14899`, incl. the ansible.cfg SSH keep-alive). Behaviour: spec §4.9 and §7.4. Minor issues: §9.

You are the **developer** taking over Track A, task A1, of the swarm-pi project. The code is written and committed; your
job is to finish the acceptance on `drone1` and hand it to the architect for review.

- Work only in `/home/akalexsey/AI_Projects/swarm-wt-A` (git worktree, branch `track/A`). Use absolute paths.
- The facts below are a snapshot from **2026-12-02 18:09**. Other agents work in parallel, so run §2 before you act.
- If this file disagrees with the spec or the task file, they win. Tell the user about the difference.

## 1. Read first

Paths under `/home/akalexsey/AI_Projects/`.

| File | Why |
|---|---|
| `Swarm_Intelligence/docs/Development_tasks/parallel/A1_M6_services.md` | **The task:** deliverables, rules, acceptance a–i, finish |
| `Swarm_Intelligence/docs/Development_tasks/parallel/00_COORDINATION.md` | Drone lock, file ownership, outage procedure, merge flow |
| `Swarm_Intelligence/docs/Development_tasks/01_Ansible_automation.md` | Binding spec: §3.3, §4.9, §4.10, §6, §7, §9, §12 (M6). §7.3 was corrected today (`8af85b2`) |
| `swarm-wt-A/CLAUDE.md`, `swarm-wt-A/.claude/agents/developer.md` | Project rules, your role. Follow them as plain instructions if your tool doesn't load them |
| `swarm-wt-A/.claude/settings.json` | Permissions: never do what is under `deny`; ask the user before anything under `ask` |
| `swarm-wt-A/.claude/skills/{ansible-ops,systematic-debugging,verification-before-completion,git-workflow-and-versioning}/SKILL.md` | Role changes, failures, evidence, commits |
| `swarm-coord/BOARD.md` | Live board. Edit only the Track A section. Its Track A `STATUS` line is stale |

## 2. Refresh the state (read-only, do this first)

```bash
cd /home/akalexsey/AI_Projects
sed -n '/## Track A/,/## Track B/p' swarm-coord/BOARD.md
git -C swarm-wt-A status -sb; git -C swarm-wt-A log --oneline -4
git -C Swarm_Intelligence log --oneline -3 automate-setup
fuser -v swarm-coord/drone1.lock                 # empty = free
pgrep -af 'ansible-playbook|flock -w'
ssh drone1.local 'uptime; systemctl is-active swarm.target swarm-comm swarm-tof swarm-fc swarm-logic; pgrep -af "[a]pp/scripts|[t]of_web" || echo NO_BENCH'
```

**The previous developer is stopped** (by the user, about 18:06). Its detached script `i.sh` was still running and holding
the lock; the architect ended it at 18:08 during `make setup` (interrupted, log shows no `changed` lines, no result). The lock was free
and no Ansible process was left. Still check that no play is running and the worktree is clean before you start.

## 3. What exists

Commit `0c664ba` on `track/A`, on top of `automate-setup` `db67bd8` (rebased twice, role and playbook contents unchanged). Not pushed, not merged.

- `roles/services/`, `playbooks/services.yml`, the `services` entry in `site.yml`, one `# track A` block in `playbooks/verify.yml`.
- **Removed items:** only `swarm-*.service` files whose first line is `# ANSIBLE MANAGED: services` are candidates. Names must
  match `^swarm-[a-z0-9-]+$`, be unique and not be `swarm-linkmon` or `swarm-wifi-guard`.
- **Changed units:** daemon-reload by handler and flush, then `systemctl try-restart`, which never starts a stopped unit.
- **`services_autostart: false`:** target disabled, enabled items not started, running ones left alone. Items with
  `enabled: false` are disabled and stopped in both cases.
- **`/run/swarm`:** shared, kept with `RuntimeDirectoryPreserve=yes` (reason in the template comment).
- **Knobs:** `services_start_limit_interval_sec: 0` and `services_restart_sec_default: 2`. systemd has no inline comments, so
  comments in unit templates need their own line.

## 4. Acceptance state

"Seen" means the architect read it in a log, the journal or on the drone. The earlier developer's own report doesn't exist yet.

| Step | State | Evidence |
|---|---|---|
| a. lint, tests | done on the committed files | `Passed: 0 failure(s), 0 warning(s) in 97 files processed of 112 encountered`; `149 passed in 6.04s`. Repeat after any change and after the rebase |
| b. `make setup` twice | **repeat** | First run (17:11): `ok=66 changed=8 unreachable=0 failed=0`. Then two interrupted runs. Complete run (17:45): `ok=62 changed=0 unreachable=0 failed=0`. Not under one lock, as the task requires |
| c. unit state | seen | `swarm.target` enabled and active; comm, tof, fc active; `swarm-logic` inactive and disabled; `services.yaml` lists all four items with correct `devices` and `enabled`. Paste the exact command output in the report |
| d. boot start | seen | Reboot at 17:46:07 (`sudo systemctl reboot`); comm, tof, fc `Started` at 17:46:42, first heartbeats at 17:46:43. They also came up after the user's power-cycle at about 17:27 |
| e. kill | seen | SIGKILL 17:56:04.106, `restart counter is at 1` 17:56:06.175, `Started` 17:56:06.181: about 2.1 s |
| f. `swarm-stop` / `swarm-start` | **partly** | `swarm.target` stopped 17:56:07, started 17:56:11, all three services followed. Missing: `swarm-status` showing no device owners, and `swarm-linkmon.timer` active, while stopped |
| g. remove an item | seen | Without `swarm-logic`: `ok=22 changed=2`, unit gone, `swarm-linkmon.*` still there. Normal: `ok=21 changed=3`, unit back. Again: `ok=19 changed=0`. All `unreachable=0 failed=0`, services checks PASS |
| h. deploy restarts target | seen | Trivial change in `logic.py`: `ok=4 changed=2 unreachable=0 failed=0`, journal 18:04:57.640 `Stopping swarm.target`, 18:04:57.849 `Reached target swarm.target`. Reverted and deployed again: `ok=4 changed=2 failed=0`; worktree clean. |
| i. full `verify.yml` | **not seen** | The services checks alone passed inside `playbooks/services.yml` |

Extra checks the architect asked for:
- Seen: `StartLimitIntervalUSec=0` on `swarm-comm`; `/run/swarm` and its three sockets owned by `akalexsey`.
- Seen at 18:00: `systemd-analyze verify` printed nothing, but `swarm-logic.service` was absent then. Repeat it.
- **Not seen:** `/run/swarm` and the other sockets surviving `systemctl stop` of a single service.

The raw logs are in `/tmp/claude-1000/scr/` (`setup_pair.log`, `setup_3rd.log`, `g.log`, `g.sh`, `no_logic.yml`, `h.log`, `h.sh`, `i.sh`). `/tmp` may be cleared.
In `g.log` the listing after the second run is empty (that SSH call printed nothing; cause not checked).

## 5. Next steps

1. Run §2. Update the Track A `STATUS` line on the board.
2. `git rebase automate-setup` in `swarm-wt-A` while no play is running from it (this handoff moved `automate-setup` by a docs commit).
   Then `make lint && make test`.
3. Under one lock: `make setup HOST=drone1` twice; second run `changed=0`. (`i.sh` is the old developer's script for one setup run plus steps 4 and 5; read it before reusing it.)
4. Step f (missing parts), the single-service stop and `systemd-analyze verify`.
5. Step i: `.venv/bin/ansible-playbook playbooks/verify.yml -l drone1`: 0 FAIL, services checks PASS.
6. If you change role code: fix commit, then repeat step 3 and whatever the change affects.
7. Post `READY: track/A <sha>` with the evidence on the board and report to the user. Include the task file's note that
   `swarm-stop` is only needed before bench tools that open the same device (today's stubs open none). Then stop: the architect reviews and merges.
   M5 starts only when the user says so.

End state on `drone1`: committed tree deployed, normal `swarm_services`, `services_autostart` true, `swarm.target` enabled and active.

## 6. drone1 notes

- **Address:** it changed today from `192.168.2.169` to `192.168.2.145`. Use `drone1.local`, not an IP.
- **Why:** at 17:23:19 the Pi's Wi-Fi failed a group key renewal (`wsec_key error (-52)`), reconnected and got a new lease. The
  journal shows no play action causing it. The outages at 16:45 and 17:00 show no such event; their cause is unknown.
- **A drop looks like** `Timeout (32s) waiting for privilege escalation prompt` or a hung play. Check `ssh drone1.local` before
  calling it an outage, then follow `00_COORDINATION.md` §3.
- **Stale Ansible connection:** plays share one SSH connection under `~/.ansible/cp/`. After an address change it can hang every
  play. The stuck one closed by itself at about 17:40. Your own short `ANSIBLE_SSH_CONTROL_PATH_DIR` (e.g. `~/.ansible/cp-a`) avoids sharing it.

## 7. Limits

From the user, for this task:
- Commit only your own changes: stage explicit paths. Leave other agents' uncommitted work alone.

From `CLAUDE.md`, the task file and `00_COORDINATION.md`:
- Every changing run or test on `drone1` goes through `flock -w 3600 /home/akalexsey/AI_Projects/swarm-coord/drone1.lock`.
  Don't hold it while you write code.
- Never push. Don't merge into `automate-setup`. Commits carry a `Co-Authored-By` trailer naming you.
- Don't touch `roles/common`, Track B's files, `docs/**`, or the other worktrees.
- Never make the drone unreachable. Never power-cycle it; the user decides. Nothing that can arm the FC without the user
  confirming the propellers are off.

From the architect:
- Don't reboot `drone1` again for step d; it's covered.
- Leave `roles/app_deploy` as it is, see §8.

## 8. Open points

- **Resolved 2026-12-03:** the user agreed. A deploy restarts `swarm.target` only if it is active (spec §4.9); a
  stopped stack stays stopped.
- **For the architect's review:** spec §7.3 doesn't show `RuntimeDirectoryPreserve=yes` yet (waits for the single-service stop
  test). `try-restart` reports `changed` also for units that weren't running (cosmetic, only when a unit file changed).
- `WatchdogSec` set on an item whose app doesn't call `sd_notify` would make systemd kill it. No item uses it.


## 9. Known Issues

| Issue | Severity | Where it stands |
|---|---|---|
| **Double restart.** When a unit file and the app change in the same run, the changed services restart twice: first the `app_deploy` handler restarts `swarm.target`, then the services role runs `try-restart` on the changed units (seen on drone1 at 12:44:28 and 12:44:30-35) | Minor bug, harmless: a few seconds of extra downtime, only on runs that change both | Accepted by the user on 2026-12-03, not fixed. A fix would skip the `try-restart` when the target was just restarted |
| **Error message tested on the laptop only.** The message that names the wrong field of a bad `swarm_services` item was checked locally; the stop before any change was tested on drone1 | Minor | Accepted by the user on 2026-12-03, also listed in the README Known Issues |
