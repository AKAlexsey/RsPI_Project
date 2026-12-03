# Track A, task A2: M5 `fc_usb` + `mavlink_router` (prompt). Use only once the FC is connected.

**Precondition (user):**
- **ArduPilot (ArduCopter) is flashed on the GEPRC Taker H743.** On 2026-12-02 it still ran Betaflight 4.5.1
  (`0483:5740`). **Flashed with ArduPilot on 2026-12-03** (the user is configuring it in Mission Planner).
- The flight controller is connected to the Pi's USB **data** port through an OTG adapter.
- **Propellers are removed.**
- The FC is powered: USB alone is enough for MAVLink on most H743 boards. If the battery is connected, the ESCs are live,
  which is one more reason the propellers must be off.

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-A && claude --agent developer`, then paste everything below the line.

---

You are the developer on **Track A** of the swarm-pi project. Your task is **M5: `fc_usb` + `mavlink_router`**.
Follow `docs/Development_tasks/parallel/00_COORDINATION.md` (drone lock, board, file ownership, merge flow).
Your worktree is `/home/akalexsey/AI_Projects/swarm-wt-A`, branch `track/A`. First rebase it onto `automate-setup`
(M6 should already be merged).

**Safety:** nothing in this task may arm the FC or move a servo. Only read telemetry (`HEARTBEAT`).
`gripper_test.py` is **not** part of this task. The user has confirmed that the propellers are removed; ask again if
you're unsure.

## Read first
- `CLAUDE.md`. In the spec: §1.1 (FC row), §1.3.1/§1.3.7, §4.5, §4.6, §6, §12 row M5, §3.3 (fc vars, `mavlink_router_endpoints`).
- Existing code: `app/swarm/mavlink_link.py`, `app/scripts/fc_heartbeat.py`, `app/swarm/fc.py` (stub),
  `inventory/group_vars/drones/main.yml` (`fc_usb_vendor_id`/`product_id` are marked **VERIFY**).
- `site.yml` has commented placeholders for `fc_usb` and `mavlink_router`. Uncomment them in place.

## Step 0: facts on the target (read-only, before you write code)
`ssh drone1.local 'lsusb; ls -l /dev/ttyACM* /dev/serial/by-id/ 2>&1; udevadm info -q property -n /dev/ttyACM0 | grep -E "ID_VENDOR_ID|ID_MODEL_ID|ID_SERIAL"; systemctl status ModemManager --no-pager 2>&1 | head -3; free -m'`.
Put the real VID/PID in group_vars if they differ, and note them on the board.
- **Seen on the laptop on 2026-12-03 after the ArduPilot flash, with Mission Planner connected:** `1209:5741`,
  `ID_VENDOR=ArduPilot`, `ID_MODEL=GEPRC_TAKER_H743` (no `-BL` suffix, so this is the application, not the bootloader),
  one interface `if00`, serial `ArduPilot_GEPRC_TAKER_H743_31004C001351333335333233`. So the application PID on this
  board is probably **`5741`**, not the `5740` in group_vars. Confirm it on the Pi and set `fc_usb_product_id` to what you see.
  If you still see `0483:5740` / "Betaflight", **stop**: the FC hasn't been re-flashed. Report it on the board and to the user.
- The bootloader announces itself with a `-BL` model name and may use a different PID. The rule must match the application only.
- Also confirm that the FC speaks MAVLink on USB before you write roles. Use a read-only pymavlink one-shot on
  `/dev/ttyACM0` from the venv (wait for one HEARTBEAT, print `autopilot`, `type`, and the `base_mode` armed bit),
  run under the drone lock.

## Deliver
1. `roles/fc_usb/`:
   - udev rule `/etc/udev/rules.d/90-swarm-fc.rules` (VID/PID match, `SYMLINK+="fc"`, `GROUP="dialout"`, `MODE="0660"`).
   - Reload and trigger the rules **only when the rule file changed**.
   - Disable and mask ModemManager if it's installed.
   - USB host driver: spec §4.5 (`fc_usb_host_driver`, default `dwc2` with `dr_mode=host`). Never `dwc2` without `dr_mode=host`.
   - `verify.yml`: `/dev/fc` present (WARN if absent, knob `fc_require: false`).
2. `roles/mavlink_router/`:
   - Build mavlink-router from source at a **pinned release tag** (knob `mavlink_router_version`; check the
     upstream releases page and pin the latest stable tag).
   - Build deps go in the role's own apt task (git, meson, ninja-build, pkg-config, g++).
   - Use `ninja -j1`: the Zero 2W has 512 MB RAM. If the build fails from memory, report it.
   - Skip the build if the installed binary's version matches.
   - Cache the built binary under `{{ swarm_state }}/mavlink-router/<version>/` so reinstalls don't rebuild.
   - The build takes 10+ minutes on the Pi. Use `async`/`poll` so the SSH session doesn't time out, and hold the drone lock.
   - `/etc/mavlink-router/main.conf`:
     - UART endpoint on `{{ fc_device_symlink }}` @ `fc_baud`.
     - One UDP endpoint per `mavlink_router_endpoints` item, `Mode = Server`, `Address = 127.0.0.1`.
   - Restart the router only when the config changed.
   - `mavlink-router.service`: `Restart=always`, `After=dev-fc.device`, **no** `BindsTo=`
     (it must survive an FC replug, spec §4.6).
   - `verify.yml`:
     - Service active.
     - A pymavlink one-shot from the venv on `udpout:127.0.0.1:14553` gets a HEARTBEAT within 5 s
       (WARN without FC). Remember that with a UDP server endpoint the client must send first; check how
       `fc_heartbeat.py` handles this.
3. `site.yml`: uncomment the `fc_usb` entry (before the flush) and the `mavlink_router` entry (after `python_env`), in place.
4. Verify registration:
   - **If M8 is merged** (`roles/verify/` exists): `fc_usb` and `mavlink_router` are already in the registry
     `verify_roles`, so your `tasks/verify.yml` is picked up automatically. Don't edit `roles/verify/` or `playbooks/verify.yml`.
   - **If M8 isn't merged yet:** add two includes to `playbooks/verify.yml` in a `# track A: M5` block. M8's rebase removes them.

## Acceptance (trimmed output; PLAY RECAP lines verbatim)
a. `make lint`, `make test` clean.
b. Under one lock: `make setup HOST=drone1` (includes the build), then `make setup HOST=drone1` again. The second
   run must show `changed=0` and no rebuild.
c. `ls -l /dev/fc` → `ttyACM0`, group `dialout`. `systemctl is-active mavlink-router`. `cat /etc/mavlink-router/main.conf`.
d. `swarm-run fc_heartbeat.py` receives HEARTBEAT through UDP 14553. Show `type`, `autopilot`, and the `base_mode`
   armed bit (must be **disarmed**).
e. **Replug:** ask the user to unplug the FC USB for 10 s and plug it back. `/dev/fc` returns,
   `NRestarts`/journal show the router recovered, and `fc_heartbeat.py` works again.
f. `swarm-fc` (M6 stub) is still active. `systemctl show -p After swarm-fc` lists `mavlink-router.service`.
g. `playbooks/verify.yml -l drone1`: 0 FAIL.

## Finish
- Commits: `feat(fc_usb): udev /dev/fc symlink, ModemManager off` and
  `feat(mavlink_router): pinned source build, UDP endpoints, service`.
- Rebase, post `READY: track/A <sha>` and evidence on the board, and report to the user.
