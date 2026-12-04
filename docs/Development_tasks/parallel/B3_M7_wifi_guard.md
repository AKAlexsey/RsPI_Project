# Track B, task B3: M7 `wifi_guard`, stage 1: code and laptop tests only (prompt)

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-B && claude --agent developer`, then paste everything below the line.

Stages of M7:
1. **This task:** code and laptop tests. **No contact with drone1.**
2. After A2 (`mavlink_router`) is merged: on drone1, mode `off`, then `monitor`. That is a separate prompt.
3. With the user at the drone, propellers off: the `enforce` test. That is a separate prompt.

---

You are the developer on **Track B** of the swarm-pi project. Task **B3: M7 `wifi_guard`, stage 1**. Follow
`docs/Development_tasks/parallel/00_COORDINATION.md`. Worktree `/home/akalexsey/AI_Projects/swarm-wt-B`, branch
`track/B`. First rebase it onto `automate-setup`.

## Hard limits for this stage

- **Don't contact drone1 at all.** No `make setup/deploy/services/verify/check/ping`, no `ssh`, no drone lock.
  Track A is running A2 on drone1 right now (source build and a 30-min soak), and any run of yours would spoil it.
- Allowed checks:
  - `make lint` and `make test`;
  - `.venv/bin/ansible-playbook site.yml --syntax-check`;
  - `.venv/bin/ansible-playbook playbooks/services.yml --syntax-check`;
  - `--list-tasks` and `--list-tags`.
- Don't edit Track A's files except the one block allowed below. Track A owns `roles/services/`, `roles/fc_usb/`,
  `roles/mavlink_router/` and `app/swarm/{runtime,comm,tof,fc,logic}.py`. Track A owns
  `app/swarm/mavlink_link.py` too: you may import it but not edit it. If you need a change there, post a `Q:` on the board.

## Read first

- `CLAUDE.md`.
- Spec `docs/Development_tasks/01_Ansible_automation.md`:
  - **§8 (the whole section, binding)**;
  - §1.3.6, §3.3 (`wifi_guard_mode`, `wifi_guard_disarm_delay_s`, `mavlink_router_endpoints`, `ground_mode_gpio`);
  - §4.11, §6, §7.1 (the reserved unit name), §9 (`wifi-guard`), §10, §12 row M7.
- `docs/ADDING_A_ROLE.md`, in particular §5 (verify) and the `verify_roles` registry. `wifi_guard` is already
  registered: don't edit `roles/verify/`.
- `docs/architecture/README.md` §4–6.
- Patterns to copy:
  - `roles/esp32/`: a wrapper in `/usr/local/bin` and the venv Python;
  - `roles/common/` (`swarm-linkmon`): a hardened unit, `RuntimeDirectory`;
  - `app/swarm/mavlink_link.py`: `udpout` plus the GCS heartbeat (the client must send first);
  - `app/swarm/esp32/gpio.py`: libgpiod v2;
  - the `swarm-status` template: it already reads `{{ swarm_etc }}/wifi_guard.mode`.

## Already in place (don't redo)

- group_vars:
  - `features.wifi_guard: true`;
  - `wifi_guard_mode: "off"` (quoted), `wifi_guard_disarm_delay_s: 10`, `ground_mode_gpio: 26`;
  - the endpoint `{ name: guard, port: 14552 }` in `mavlink_router_endpoints`.
- Makefile: `WIFI_GUARD=off|monitor|enforce` passes `-e wifi_guard_mode=...`.
- `roles/services` reserves the name `swarm-wifi-guard`. Its cleanup only removes units whose first line is
  `# ANSIBLE MANAGED: services`, so **your unit must use the first line `# ANSIBLE MANAGED: wifi_guard`**.
- The verify registry already lists `wifi_guard`.

## Files you own in this task

- `roles/wifi_guard/`.
- `app/swarm/wifi_guard/` (new package).
- `tests/test_wifi_guard*.py`.
- Shared files, each change in a separate block with the comment `# track B: M7`:
  - `site.yml`: uncomment the `wifi_guard` entry **in place**, after `services`;
  - `playbooks/services.yml`: apply the `wifi_guard` role after `services`, with tag `wifi_guard`, gated by
    `features.wifi_guard`, so that `make services WIFI_GUARD=enforce` works as spec §8.1 says. This file belongs to
    Track A. The architect allows this one block; A2 doesn't touch the file.
  - `inventory/group_vars/drones/main.yml`: only if a new *shared* value is really needed. Role knobs go in the
    role's defaults.

## Design (architect)

### 1. The decision logic: a pure module, `app/swarm/wifi_guard/logic.py`

A pure function or small class with no I/O, no time calls and no MAVLink.

**Inputs:**
- mode (`off|monitor|enforce`);
- `now` (monotonic seconds);
- the last FC heartbeat: time and armed flag, or none yet;
- the jumper: `fitted | not_fitted | unknown`;
- the current rfkill state (`blocked | unblocked | unknown`).

**Outputs:**
- the desired Wi-Fi state;
- the action (`block | unblock | none`);
- a reason string for the log.

**Rules (spec §8.3; all must be covered by tests):**
- `off`: never acts. If Wi-Fi is found blocked, act `unblock` once. `wifi-guard off` and service start both unblock.
- `monitor`: never acts. It logs the *would-be* transition (`would block wifi: armed`) only when that changes, not on
  every tick.
- `enforce`:
  - armed → block immediately;
  - disarmed continuously for ≥ `disarm_delay_s` → unblock;
  - **no heartbeat for > `heartbeat_timeout_s`** (knob, default 3 s), or none yet → unblock;
  - jumper `fitted` → unblock and log a warning if armed;
  - jumper `unknown` (GPIO read error) → treat as fitted (Wi-Fi on) and log an error.

  Why: never lock the developer out; losing Wi-Fi in flight is only a coexistence issue, not a safety one.
- Changing the mode away from `enforce` → unblock.
- Arming flickers (armed → disarmed → armed within the delay) must not toggle Wi-Fi.

### 2. The daemon: `python -m swarm.wifi_guard`, unit `swarm-wifi-guard.service`

**MAVLink:**
- Use `udpout:127.0.0.1:<guard port>`. Look up the port by the endpoint name `guard` in
  `mavlink_router_endpoints`, the way `common` derives `FC_UDP_PORT`, and pass it through an env file or the
  command line.
- Send a GCS heartbeat once per second.
- Accept only autopilot heartbeats: not `MAV_TYPE_GCS`, not `MAV_AUTOPILOT_INVALID`. The armed flag is
  `base_mode & MAV_MODE_FLAG_SAFETY_ARMED`.
- A missing router or FC is normal: keep trying, and never crash on it.

**Jumper:** GPIO26 through libgpiod v2, input with pull-up, read about every second. Low = fitted. The chip is
`esp32_gpio_chip`, or your own knob with the same default.

**rfkill:**
- One small adapter (`block()`, `unblock()`, `state()`) acting on the **wlan** type only.
- The tests use a fake.
- Choose the real mechanism (the `rfkill` binary or `/dev/rfkill`) and the least privilege that works:
  - preferred: `CapabilityBoundingSet=CAP_NET_ADMIN`, plus hardening that keeps `/dev/rfkill` and
    `/dev/gpiochip*` reachable;
  - write down the choice and the reason in the role's defaults. Stage 2 verifies it on the drone.

**Unit:**
- first line `# ANSIBLE MANAGED: wifi_guard`;
- `WantedBy=multi-user.target`, **not** part of `swarm.target`;
- `Restart=always`, `StartLimitIntervalSec=0`;
- `ExecStartPre` and **`ExecStopPost`: `rfkill unblock wifi`** (belt and braces on stop or crash);
- `After=network.target mavlink-router.service`, no `Requires=`.

**Mode file:** `{{ swarm_etc }}/wifi_guard.mode` (one word). The daemon reads it at start. The CLI changes it and
restarts the service.

**Runtime state:** `/run/swarm-wifi-guard/state.json` (`RuntimeDirectory`). It holds:
- the mode;
- the last heartbeat age;
- the armed flag;
- the jumper;
- the Wi-Fi state;
- the last transition and its time.

Write it only when the content changes or at most once per second.

**Logging:** every mode change and every Wi-Fi state change goes to journald (spec §8.4), at a low volume.

### 3. The CLI `wifi-guard off|monitor|enforce|status`, in `/usr/local/bin`

- A thin bash wrapper with the venv Python, like `esp32ctl`.
- `off|monitor|enforce`:
  - writes the mode file;
  - starts and enables the service, or stops and disables it for `off`;
  - re-execs itself with `sudo` when not root, like `swarm-stop`.
- `off` also runs `rfkill unblock wifi` right away.
- `status` works without sudo. It prints the mode, the arm state, the heartbeat age, the jumper, the rfkill state,
  and the last transition and its time. If the state file is missing, it prints "service not running".

### 4. Ansible role `roles/wifi_guard/`

- **defaults:** every knob is named `wifi_guard_<knob>`: unit path, wrapper path, mode file, runtime dir, heartbeat
  timeout, poll interval, GPIO chip, endpoint name `guard`.
- **assert** `wifi_guard_mode in ['off','monitor','enforce']` before any change.
- **Install:**
  - the unit;
  - the wrapper;
  - the env file, if you use one;
  - the mode file from the inventory value.
- **Mode file differs from the inventory value** (someone ran `wifi-guard` on the Pi): overwrite it and print a
  notice that names both values (spec §8.2). That run is `changed`; the next run must be `changed=0`.
- **Service state from the mode:**
  - `off`: stopped and disabled, with the unit still installed;
  - `monitor`/`enforce`: enabled and started.
- Restart only when the unit, the env, the mode or the app code changed (handler). Don't restart on every run.
- **Never** run `rfkill block` from Ansible. Never restart NetworkManager.
- **`verify.yml`** (`verify_results`, role `wifi_guard`; no other role's defaults; guard filters against empty
  output):
  - the unit and the wrapper are present;
  - the mode file equals `wifi_guard_mode`;
  - the service state matches the mode;
  - the wlan rfkill is not soft-blocked (FAIL if blocked);
  - in `monitor`/`enforce`: the state file exists, and the heartbeat age is small (WARN without FC, unless `fc_require`).

### 5. Tests (laptop, `tests/test_wifi_guard*.py`)

- **logic:** a table-driven test of every rule above, with a fake clock. That includes the flicker, the
  heartbeat-timeout edge, the jumper unknown, and a mode change while armed.
- **daemon loop:** fake MAVLink source, fake rfkill and fake GPIO. Prove that:
  - monitor never calls rfkill;
  - enforce blocks and unblocks at the right ticks;
  - start and stop unblock.
- **CLI:** argument handling, the mode-file write, and the sudo re-exec decision (mocked).
- **Templates:**
  - the unit's first line is the `wifi_guard` marker;
  - `ExecStopPost` unblocks;
  - the unit is not part of `swarm.target`;
  - the port comes from the endpoint named `guard`.
- **verify expressions:** with empty or odd probe output.

## Acceptance (stage 1)

a. `make lint` clean, `make test` all passing (the existing 364 plus yours). Show the counts.
b. `ansible-playbook site.yml --syntax-check` and `playbooks/services.yml --syntax-check` OK.
   `--list-tasks --tags wifi_guard` shows your tasks.
c. A short design note in your final report:
   - the rfkill mechanism and the privilege choice;
   - how the jumper is read;
   - the tick and timeout values;
   - anything in spec §8 you found ambiguous. Don't change the spec; the architect does.

## Finish

- Commit: `feat(wifi_guard): Wi-Fi flight guard role, daemon, wifi-guard CLI (M7 stage 1)`
  (trailer `Co-Authored-By: ...`). Never push, never merge.
- Rebase onto `automate-setup` again (A2 may have merged meanwhile; keep both sides on a `site.yml` conflict), then
  run `make lint && make test`.
- Post `READY: track/B <sha> (M7 stage 1, no drone run)` and a 3-line summary in **your Track B section** of the
  board, then report.
