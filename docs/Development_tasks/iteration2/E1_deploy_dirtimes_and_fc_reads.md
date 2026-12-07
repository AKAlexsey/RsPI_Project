# E1: deploy directory-mtime fix + `drone.fc` reads against the real `swarm-fc` (Track E)

Architect task plan, 2026-12-07 (user: "continue"). A small task: about 1 hour on the laptop and about 20 minutes on
drone1. Context: [HANDOVER_Track_E.md](HANDOVER_Track_E.md) (open items 1 and 3), the N7 review on the board.

## 1. The `app_deploy` directory-mtime fix (should-fix from the N7 review)
**Problem.** The first start of a newly deployed package dir (for example `swarm/comm/`) creates `__pycache__/` in it.
That changes the directory mtime on the drone. The next `make setup`/`make deploy` (rsync `--times`) resets it, so the
sync reports `changed` and the swarm target restarts. That's what made the second run of the morning pair show
`changed=2` on 2026-12-06.

**Fix:** add `--omit-dir-times` to `app_deploy_rsync_opts` in `roles/app_deploy/defaults/main.yml`. This is a shared
role, so put it in a small `# track E: E1` block and change no other line. Files keep their mtimes; only directory
mtimes are no longer synced. If you find a reason this is wrong (for example a verify row that relies on dir mtimes),
propose the alternative instead: `PYTHONPYCACHEPREFIX` for the services, which would touch Track D's `roles/services`.
Then stop and report rather than editing Track D files.

**Proof on drone1** (one lock call, `ANSIBLE_SSH_CONTROL_PATH_DIR=~/.ansible/cp-E`):
1. **Red, before the fix** (deploy from the unfixed tree):
   - `make deploy HOST=drone1`: expect `changed=0`;
   - remove `/opt/swarm/app/swarm/comm/__pycache__` with Ansible ad hoc (no `-b` needed: the app dir belongs to
     `akalexsey`);
   - restart `swarm-comm` with Ansible ad hoc `-b` (`systemctl restart swarm-comm`), and wait until `bus_cmd.py esp32
     ping` answers;
   - `make deploy HOST=drone1` → expect **`changed`** (the sync). Save the log.
2. **Green, after the fix:**
   - the same three steps (remove the cache, restart, wait) → `make deploy` → expect **`changed=0`**;
   - then the full `make setup HOST=drone1` pair: the second run shows `changed=0`.
3. A unit or lint-level test that pins the option (for example in the existing app_deploy role tests, if there are
   any; otherwise a small `tests/test_app_deploy_opts.py` that loads the defaults).

## 2. `drone.fc` reads against the real `swarm-fc` (D3 is merged)
**Read-only.** The FC is connected over USB and disarmed. No commands to `fc` except `ping`/`version`/`snapshot`.
1. `swarm-run api_read.py` (once, after `swarm-fc` answers `bus_cmd.py fc ping`). Expect `fc.status`
   (`connected=True`, `armed=False`, `mode`), `fc.attitude`, `fc.local_position` (may be `valid=false` indoors with no
   flow sensor), `fc.battery`, and `fc.lidar_altitude`/`fc.flow`/`fc.gps` as `None` or invalid if the FC doesn't send
   them. Each value shows `age_s` and `stale`.
2. `swarm-run api_read.py --watch --seconds 20`: the fc ages stay below their stale limits (contract §2/§4.1 rates).
3. A short Python one-liner through `swarm-run` (or a tiny `app/scripts/api_fc_check.py`; `app/scripts/api_*.py` is
   Track E's) that uses `Drone()` and prints `drone.fc.status.mode`, `.armed`, `.guided`, `drone.fc.attitude.yaw`, and
   the `age_s` of each. This is the "read example per namespace" of plan §4 N8.
4. If a type in `swarm.api` rejects a real `swarm-fc` payload (a field type or a missing field), that's a bug to fix in
   `swarm.api/types.py`, with a unit test using the real payload captured from the bus. Report it; don't change
   Track D code.

## 3. Finish
`make lint` 0, `make test` green, commit (conventional, the Sonnet trailer), plain `git rebase automate-setup`, then
lint and test again, then `READY: track/E <sha> (E1)`. Logs go under `swarm-coord/handover/E1_<timestamp>/`.

**Safety:** no FC writes, no arming, no flash, no reboot, no i2c change. Board B isn't needed. The outage rules apply
as usual.
