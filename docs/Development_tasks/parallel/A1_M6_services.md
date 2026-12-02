# Track A, task A1: M6 `services` role (prompt)

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-A && claude --agent developer`, then paste everything below the line.

---

You are the developer on **Track A** of the swarm-pi project. Your task is **M6: the `services` role**.
Other tracks work in parallel. Read and follow `docs/Development_tasks/parallel/00_COORDINATION.md` first
(drone lock, board, file ownership, merge flow). Your worktree is `/home/akalexsey/AI_Projects/swarm-wt-A`,
branch `track/A`.

## Read first
- `CLAUDE.md`. In the spec `docs/Development_tasks/01_Ansible_automation.md`: §7 (all of it, including the §7.1
  marker rule), §4.10, §9 (helpers), §6 (ordering), §12 row M6, §3.3 (`services_autostart`, `swarm_services`).
- Existing code you build on:
  - `inventory/group_vars/drones/main.yml`: `swarm_services`, `services_autostart`, `restart_on_deploy`.
  - `app/swarm/runtime.py` (`run_stub`) and the stubs `app/swarm/{comm,tof,fc,logic}.py`. They log a heartbeat every 10 s
    and publish it on `ipc:///run/swarm/<name>.sock` when `/run/swarm` exists.
  - `roles/app_deploy/handlers/main.yml` restarts `swarm.target` only if it exists. After your work it will.
  - `roles/common/templates/swarm-{start,stop,status,logs}.j2`: the helpers already target `swarm.target` / `swarm-*`.
  - `site.yml` already has a commented placeholder for `services`. Uncomment it; don't restructure the file.
  - `roles/common/tasks/linkmon.yml`: house style for units, handlers, flush and verify.
- Board: `/home/akalexsey/AI_Projects/swarm-coord/BOARD.md`. Your section is "Track A".

## Deliver
1. `roles/services/`: `defaults/main.yml`, `tasks/main.yml`, `tasks/verify.yml`, `templates/swarm-service.j2`,
   `templates/swarm.target.j2`, `templates/services.yaml.j2`, `handlers/main.yml`.
   - One unit per `swarm_services` item, rendered from **one** template (spec §7.3), first line
     `# ANSIBLE MANAGED: services`. Add `RuntimeDirectory=swarm` and `RuntimeDirectoryPreserve=yes`: the
     services share `/run/swarm`, and one service stopping must not delete it. Check how systemd handles a
     RuntimeDirectory shared by several units, and pick and justify the setting.
   - Optional per-item keys: `restart_sec`, `nice`, `cpu_affinity`, `watchdog_sec`. Render them only when set.
   - `swarm.target`: `WantedBy=multi-user.target`. Enable it only if `services_autostart`.
   - Items with `enabled: true`: enabled (`WantedBy=swarm.target`) and started if `services_autostart`.
     Items with `enabled: false`: unit rendered, but disabled and stopped.
   - **Cleanup (spec §7.1):**
     - Find `/etc/systemd/system/swarm-*.service` files whose first line is the marker and whose name isn't in the
       list. Stop, disable and delete them.
     - Units without the marker (`swarm-linkmon.*`, the future `swarm-wifi-guard.service`) must **never** be touched.
   - **Interface for Track B:** render `{{ swarm_etc }}/services.yaml` as
     `services: [{name, devices, enabled}]` from `swarm_services`, mode 0644.
   - `daemon-reload` only when a unit changed, through a handler and a flush (as in `linkmon.yml`).
   - `swarm-fc` has `After=mavlink-router.service`. That unit doesn't exist until M5; this is fine in systemd.
     Don't add `Requires=`.
2. `playbooks/services.yml`: services role only, plus its verify (the Makefile target `services` already expects it).
   `make services HOST=drone1` must work.
3. `site.yml`: uncomment the `services` entry (gated `features.services`, tag `services`).
4. `tasks/verify.yml` (read-only, `verify_results` convention, never fails):
   - Each `enabled: true` service active (PASS/FAIL), with `NRestarts` in the detail.
   - `swarm.target` enabled when `services_autostart`.
   - No orphan marker units left.
   - `services.yaml` present.
5. Tests: pytest only if you add Python logic. The stubs already have tests in `tests/`; keep them green.

## Rules
- Spec rules: idempotent, FQCN, no hard-coded values (knobs `services_*` in defaults), tags.
- Lock every drone run (`flock`, see coordination §3). Hold the lock across the idempotency pair.
- Stubs don't open hardware devices (the user uses `tof_web` / `tof_read` on the bench). Don't change that.
- Don't touch `roles/common` (a parked branch `parked/m3b-2-watchdog` changes it) or Track B's files.
- **The setting that controls whether the swarm services start at boot (`services_autostart`) stays `true` on drone1.**
  Tell the user in your report that `swarm-stop` is needed before the old bench tools only if they open the same
  device. Today's stubs don't open devices, so nothing changes for the user.

## Acceptance (paste trimmed output; PLAY RECAP lines verbatim)
a. `make lint` and `make test` clean.
b. Under one lock: `make setup HOST=drone1` twice. The second run must show `changed=0`.
c. `ssh drone1.local 'systemctl list-units "swarm*" --all --no-pager; systemctl is-enabled swarm.target; cat /etc/swarm/services.yaml'`.
   `swarm-logic` must be inactive and disabled.
d. **Boot start:** under the lock, `ssh drone1.local 'sudo systemctl reboot'`. Wait for SSH (≤ 5 min; on an outage
   follow coordination §3). Then `systemctl is-active swarm-comm swarm-tof swarm-fc`, and their first journal lines
   after boot.
e. **Restart:** `ssh drone1.local 'sudo systemctl kill -s KILL swarm-comm; sleep 3; systemctl show -p NRestarts -p ActiveState swarm-comm; journalctl -u swarm-comm -n 5 -o short-precise'`.
   Show it was restarted within about 2 s.
f. **`swarm-stop` / `swarm-start`:** all swarm units inactive, `swarm-status` shows no device owners, `swarm-start`
   brings them back. `swarm-linkmon.timer` stays active throughout.
g. **Removing an item removes its unit:**
   - Run `services.yml` with a vars file that drops `swarm-logic`
     (`-e @<your scratch dir>/no_logic.yml`, a full `swarm_services` list without it; not committed).
   - The `swarm-logic.service` file is gone and `swarm-linkmon.*` is untouched.
   - Run normally again: the unit is back. Run once more: `changed=0`.
h. `make deploy HOST=drone1` with a trivial app change restarts `swarm.target` (journal shows the restart).
   Revert the change, deploy again.
i. `.venv/bin/ansible-playbook playbooks/verify.yml -l drone1`: 0 FAIL, services checks PASS.

## Finish
- Commit: `feat(services): data-driven systemd units, swarm.target, cleanup of removed items`.
- Rebase onto `automate-setup`, post `READY: track/A <sha>` and an evidence summary on the board.
- Report the same to the user in your terminal. Then stop. The next Track A task (M5) starts only when the user says
  the FC is connected.
