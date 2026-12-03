# Track A, task A2: M5 part 2, `mavlink_router` (prompt). Part 1 (`fc_usb`, task A5) is merged

**Precondition (user):**
- **ArduPilot (ArduCopter) is flashed on the GEPRC Taker H743.** On 2026-12-02 it still ran Betaflight 4.5.1
  (`0483:5740`). **Flashed with ArduPilot on 2026-12-03.**
- The flight controller is connected to the Pi's USB **data** port through an OTG adapter.
- **Propellers are removed.**
- The FC is powered: USB alone is enough for MAVLink on most H743 boards. If the battery is connected, the ESCs are live,
  which is one more reason the propellers must be off.

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-A && claude --agent developer`, then paste everything below the line.

---

You are the developer on **Track A** of the swarm-pi project. Your task is **M5 part 2: `mavlink_router`**. Part 1, the `fc_usb` role, is done (A5, `6115eda`).
Follow `docs/Development_tasks/parallel/00_COORDINATION.md` (drone lock, board, file ownership, merge flow).
Your worktree is `/home/akalexsey/AI_Projects/swarm-wt-A`, branch `track/A`. First rebase it onto `automate-setup`
(M6, A4 and A5 must already be in it).

**Safety:** nothing in this task may arm the FC or move a servo. Only read telemetry (`HEARTBEAT`).
`gripper_test.py` is **not** part of this task. The user has confirmed that the propellers are removed; ask again if
you're unsure.

## Read first
- `CLAUDE.md`. In the spec: §1.1 (FC row), §1.3.1/§1.3.7, §4.5, §4.6, §6, §12 row M5, §3.3 (fc vars, `mavlink_router_endpoints`).
- Existing code: `app/swarm/mavlink_link.py`, `app/scripts/fc_heartbeat.py`, `app/swarm/fc.py` (stub),
  `inventory/group_vars/drones/main.yml` (`fc_usb_vendor_id`/`product_id` are marked **VERIFY**).
- `site.yml` has a commented placeholder for `mavlink_router`. Uncomment it in place.

## Facts already established (2026-12-03, no need to repeat)
- USB host driver `dwc2` is active (A5). With the old `dwc_otg` driver, opening the FC port froze the Pi 4 of 4 times.
  With `dwc2`, the user's read-only probe on `/dev/fc` worked (20:44):
  - `/dev/fc -> ttyACM0` (`1209:5741`, group `dialout`);
  - HEARTBEAT autopilot 3 (ArduPilot), type 2 (quad), disarmed;
  - `SERIAL0_PROTOCOL` = 2, `FRAME_CLASS` = 1;
  - 72 messages in 60 s, no freeze.
  `ARMING_CHECK` didn't answer, possibly renamed in this ArduPilot version.
- ModemManager isn't installed on this image. The sudo password comes from the (untracked) `vault.yml`: copy it into the
  worktree, never commit it.
- First read-only check before you start: `ssh drone1.local 'ls -l /dev/fc; ls /sys/bus/platform/drivers/dwc2/; uptime'`.
  If `/dev/fc` is missing, ask the user to connect the FC (propellers off).
- Nit from the A5 review, fix it here: the group_vars comment claims the bootloader uses `5740`. That's unverified;
  write "the bootloader (-BL) uses a different id".

## Deliver
1. `roles/fc_usb/`: **done in A5**, don't change it except for the group_vars comment nit.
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
3. `site.yml`: uncomment the `mavlink_router` entry (after `python_env`), in place.
4. Verify: `mavlink_router` is already in the `verify_roles` registry, so your `tasks/verify.yml` is picked up
   automatically. Don't edit `roles/verify/` or `playbooks/verify.yml`.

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
g. `make verify HOST=drone1`: 0 FAIL, and the `fc_usb` row `/dev/fc present` is PASS.
h. **Soak:** with the router running, leave it for 30 min. Same boot afterwards (`journalctl --list-boots`),
   `throttled=0x0`, `NRestarts=0`. This is the first long run of the FC port under the `dwc2` driver.

## Finish
- Commit: `feat(mavlink_router): pinned source build, UDP endpoints, service`, plus `chore` for the group_vars comment.
- Rebase, post `READY: track/A <sha>` and evidence on the board, and report to the user.
