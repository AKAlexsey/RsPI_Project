# Track B, task B4: M7 `wifi_guard` stage 2 on drone1 + onboard-computer MAVLink identity (prompt)

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-B && claude --agent developer`, then paste everything below the line.

What this task covers, and what it doesn't:
- **Stage 2 is modes `off` and `monitor` only.** The `enforce` test is stage 3, run with the user at the drone.
- **The FC is never armed in this task.**

---

You are the developer on **Track B** of the swarm-pi project. Task **B4**. Follow
`docs/Development_tasks/parallel/00_COORDINATION.md` (drone lock, board, merge flow). Worktree
`/home/akalexsey/AI_Projects/swarm-wt-B`, branch `track/B`.

## Step 0
- Rebase `track/B` onto `automate-setup`. It now contains A2, `mavlink_router` (`aa92884`).
  - In `site.yml`, keep both entries: `mavlink_router` after `python_env`, `wifi_guard` after `services`.
- Run `make lint && make test`.
- Read:
  - the board: the B3 review entries, the A2 `APPROVED` entry, and the 2026-12-04 decisions;
  - spec §1.3.9 (new), §8, §12 M7;
  - your own B3 commits.

## Safety (binding)
- **Never set `enforce` on drone1. Never call `rfkill block`. Never arm the FC. Send no `MAV_CMD_*`.** Read
  telemetry only. Propellers are off.
- Every drone run happens under the lock (`/home/akalexsey/AI_Projects/swarm-coord/drone1.lock`). Use your own
  `ANSIBLE_SSH_CONTROL_PATH_DIR`.
- Don't test the rfkill-restore mask by blocking Wi-Fi. The evidence is the unit state, plus the journal after a reboot.
- If drone1 becomes unreachable:
  1. Stop and release the lock.
  2. Run `getent hosts drone1.local drone1-2.local; ping -c3 drone1.local`.
  3. Post `OUTAGE` on the board and report.

  Don't power-cycle and don't retry in a loop.
- **End state:** the inventory mode is `"off"`, the guard is inactive and disabled, Wi-Fi is on, and the stack is active.

## Part 1: spec §1.3.9, onboard-computer identity (code, then on the drone)
The architect allows Track B to edit `app/swarm/mavlink_link.py`, `app/scripts/fc_heartbeat.py`,
`app/scripts/gripper_test.py` and their tests for this task. Track A is idle; post a board line when you start.

**The heartbeat Pi clients send:**
- `MAV_TYPE_ONBOARD_CONTROLLER`, `MAV_AUTOPILOT_INVALID`;
- **source system = the vehicle's sysid** (new shared variable `fc_sysid`, default 1, which must equal the FC's
  `SYSID_THISMAV`);
- **source component per client:**
  - 191 `swarm-fc`;
  - 192 wifi-guard;
  - 193 tools (`fc_heartbeat.py`, `gripper_test.py`, the `mavlink_router` verify probe);
  - 194 reserved for parameter management.

**`mavlink_link.py`:**
- `connect(..., component=...)` and a component constant per client.
- The sysid comes from `FC_SYSID` in the environment / `drone.env`, default 1.
- Never send sysid 255 or `MAV_TYPE_GCS`.

**`wait_heartbeat`:**
- accept only autopilot heartbeats: `autopilot != MAV_AUTOPILOT_INVALID`, type not GCS, type not
  ONBOARD_CONTROLLER;
- ignore the echoes of other Pi clients, which the router forwards between endpoints.

**`drone.env`:** add `FC_SYSID={{ fc_sysid }}`. This is one line in `roles/common/templates/drone.env.j2`, plus `fc_sysid: 1` in
`inventory/group_vars/drones/main.yml`. Put each in a `# track B: 1.3.9` block; the architect allows it.

**The guard (192) and the tools (193)** use the new identity. `swarm-fc` is still a stub: just define its
constant (191).

**Tests:**
- the heartbeat fields;
- the component per client;
- the sysid from the environment;
- the filter ignores ONBOARD_CONTROLLER, GCS and INVALID heartbeats;
- no 255 anywhere in a test that inspects the sent messages.

## Part 2: review leftovers
- Fix the stale header comment in `roles/wifi_guard/handlers/main.yml`. Since `66ae0a5`, `make deploy` does load the handlers.

## Part 3: stage 2 acceptance on drone1 (trimmed output; PLAY RECAP lines verbatim)
a. `make lint`, `make test` clean (counts).

b. **Mode `off`, under ONE lock:** `make setup HOST=drone1 && make setup HOST=drone1`. The second run must show `changed=0`. Show:
- `systemctl is-enabled swarm-wifi-guard` → disabled;
- `systemctl is-active swarm-wifi-guard` → inactive;
- `systemctl show systemd-rfkill.socket systemd-rfkill.service -p UnitFileState` → masked;
- `command -v rfkill`;
- `cat /etc/swarm/wifi_guard.mode`;
- `wifi-guard status` (no sudo);
- the `swarm-status` wifi section.

c. `make verify HOST=drone1`: 0 FAIL. Paste the `wifi_guard` and `mavlink_router` rows.

d. **Identity on the drone:**
- `swarm-run fc_heartbeat.py --count 2` works;
- the `mavlink_router` verify probe still passes.
- Show, from a pymavlink capture or the code path, that the heartbeat sent is sysid 1 / comp 193 / type 18.

e. **Mode `monitor`:** `make services HOST=drone1 WIFI_GUARD=monitor`. Show:
- the service active and enabled;
- `wifi-guard status`: heartbeat age < 2 s, armed false, jumper state (report the real value; `unknown` is a
  finding), Wi-Fi unblocked;
- the journal: the `ExecStartPre` rfkill unblock exits 0 under `CAP_NET_ADMIN` only, which proves the privilege;
- no `would block` lines while disarmed.

Then leave it running for 10 min and show `NRestarts=0`, the heartbeat age still fresh, and the guard's CPU and memory from `ps`.

f. **Runtime CLI:**
- `sudo wifi-guard off` → inactive, Wi-Fi on;
- `sudo wifi-guard monitor` → active;
- then `make services HOST=drone1`, with the inventory still `off`: it prints the NOTICE naming both modes and stops the guard;
- run it again → `changed=0`.

For `sudo` over ssh, use a playbook or an ad-hoc `ansible -b` with the vault, or ask the user. Never put the password on a command line.

g. **Deploy restart (guard in `monitor`, set with `make services ... WIFI_GUARD=monitor`):**
1. `touch app/swarm/wifi_guard/__init__.py`, then `make deploy HOST=drone1`. The guard's `ActiveEnterTimestamp` must change.
2. `make deploy` again → `changed=0`, timestamp unchanged.
3. With the guard `off`: touch, then deploy. The guard stays inactive.

h. **Reboot (lockout protection):** one reboot under the lock (`ansible drone1 -b -m ansible.builtin.reboot` with the
vault). After it:
- `journalctl -b -u systemd-rfkill.service -u systemd-rfkill.socket` shows no runs;
- Wi-Fi is up;
- the guard is in the inventory mode (`off`);
- `swarm.target` and `mavlink-router` are active.

i. End state as defined under Safety, with a final `make setup` pair → second run `changed=0`.

## Finish
- Commits:
  - `feat(mavlink): Pi clients identify as onboard computer (spec 1.3.9)`;
  - `fix(wifi_guard): ...` for any bug found;
  - `chore(wifi_guard): handler comment`.

  Add the trailer `Co-Authored-By: ...` to each. Never push, never merge.
- Rebase, run `make lint && make test`, post `READY: track/B <sha> (M7 stage 2 + 1.3.9)` and a 3-line summary on the board, and report.
- In the report:
  - list every deviation, with the reason;
  - list anything stage 3 (`enforce`, with the user) must cover;
  - add doc suggestions. Don't edit docs.
