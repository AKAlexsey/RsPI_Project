# Track A, task A5: `fc_usb` role, part 1: USB host driver `dwc2` + `/dev/fc` rule (prompt). Start only after A4 is merged

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-A && claude --agent developer`, then paste everything below the line.

---

You are the developer on **Track A** of the swarm-pi project. Task **A5: the first half of M5, the `fc_usb` role**.
The `mavlink_router` half follows later (A2). Follow `docs/Development_tasks/parallel/00_COORDINATION.md` (drone lock,
board, merge flow). Worktree `/home/akalexsey/AI_Projects/swarm-wt-A`, branch `track/A`. First rebase it onto
`automate-setup`; A4 (avahi fix) must already be in it, check `git log`. Copy the untracked `vault.yml` and the ESP32
artifacts into the worktree as in A4. Never commit them.

**The flight controller stays DISCONNECTED for this whole task.** Never open `/dev/ttyACM*`.

## Why (read first)
- Spec §4.5 (updated 2026-12-03), §4.2 (`boot_config`, reboot handling), §6 (order), §3.3 (fc vars), §10, §12 row M5.
- `docs/STATUS.md` M5 row and the board's BLOCKER entries:
  - With the Pi OS default USB host driver `dwc_otg` (FIQ), opening the ArduPilot FC's `/dev/ttyACM0` froze drone1
    4 of 4 times, with no kernel message.
  - It happened with the FC bus-powered and also with the FC on battery power.
  - The freeze happens at the port open (`t1 import ok`, never `t2 port open`).
- Decision (user, 2026-12-03): switch to the upstream `dwc2` driver in host mode before the FC is reconnected.

## Facts
- FC USB id (ArduPilot application): `1209:5741`, `ID_VENDOR=ArduPilot`, `ID_MODEL=GEPRC_TAKER_H743`, single interface `if00`.
  The bootloader uses a `-BL` model name. group_vars still says `fc_usb_product_id: "5740"`. Change it to `"5741"`
  in a `# track A: M5` comment block.
- drone1 was re-imaged on 2026-12-03 (Debian 13.8, kernel 6.18.65). config.txt has `dtoverlay=dwc2,dr_mode=host` only inside
  `[cm5]` and `otg_mode=1` inside `[cm4]`. Both are inactive on the Zero 2W. Leave them alone.
- Driver in use now: `dwc_otg` (`dmesg | grep dwc`, `/sys/bus/platform/drivers/dwc_otg/`).

## Deliver: `roles/fc_usb/`
1. `defaults/main.yml`: `fc_usb_host_driver: dwc2` (`dwc2 | dwc_otg`), `fc_require: false`, the udev rule path,
   the symlink name from the shared `fc_device_symlink`, if that exists (spec §3.3).
2. **Host driver:**
   - `dwc2`: a `boot_config` block for this role in `[all]` with `dtoverlay=dwc2,dr_mode=host`, notifying `reboot required`.
   - `dwc_otg`: the block is removed, also with a reboot.
   - Use the shared `boot_config` mechanism only (spec §4.2); never edit config.txt directly.
   - Validate the knob value (assert) before any change.
3. **udev rule** `/etc/udev/rules.d/90-swarm-fc.rules`:
   - `SUBSYSTEM=="tty"`, `ATTRS{idVendor}`/`ATTRS{idProduct}` from the vars, `ENV{ID_USB_INTERFACE_NUM}=="00"`,
     `SYMLINK+="fc"`, `GROUP="dialout"`, `MODE="0660"`.
   - Reload and trigger **only when the file changed** (handler). Trigger only the tty subsystem.
4. **ModemManager:** stop, disable and mask it if installed. On this image it isn't (`not-found`); that must be a no-op.
5. **`verify.yml`** (convention `verify_results`, role `fc_usb`):
   - the active host driver matches the knob. Use `/sys/bus/platform/drivers/<driver>/` and look for the USB
     controller `3f980000.usb` (FAIL if not);
   - the boot block state matches the knob;
   - the udev rule is present with the right ids;
   - ModemManager is not active;
   - `/dev/fc` is present (WARN if absent while `fc_require: false`, FAIL if `fc_require: true`). It's absent in this task.
6. `site.yml`: uncomment the `fc_usb` entry **in place** (before the flush, spec §6). Leave `mavlink_router` commented.
   The `verify` registry already lists `fc_usb`, so it appears in the table automatically.

## Acceptance (trimmed output; PLAY RECAP lines verbatim)
a. `make lint` clean, `make test` passes.
b. Under ONE lock: `make setup HOST=drone1 && make setup HOST=drone1`.
   - The first run reboots **once** and Ansible reconnects to `drone1.local` by itself (A4 fix).
   - The second run shows `changed=0`.
c. Read-only after the reboot:
   `ssh drone1.local 'dmesg | grep -i -E "dwc|fiq" | head; ls /sys/bus/platform/drivers/dwc2/ /sys/bus/platform/drivers/dwc_otg/ 2>&1; lsmod | grep -E "dwc|cdc_acm"; lsusb; vcgencmd get_throttled; cat /etc/udev/rules.d/90-swarm-fc.rules'`.
   Expected: `dwc2` bound to `3f980000.usb`, no FIQ lines, `lsusb` shows the root hub.
d. **The ESP32 still works** (UART, unaffected by USB, but prove it): `esp32ctl info` under the lock shows fw `a92b660`.
   `services`/`swarm.target` are active.
e. `make verify HOST=drone1`: 0 FAIL. The `fc_usb` rows show the driver PASS and `/dev/fc` WARN (absent). Paste the table.
f. **The knob is reversible:** under one lock, run
   `make setup HOST=drone1 EXTRA='-e fc_usb_host_driver=dwc_otg'` (reboot → `dwc_otg` bound),
   then `make setup HOST=drone1` (reboot → `dwc2` bound), then `make setup HOST=drone1` again → `changed=0`.
   Show the driver after each step.

Don't start a drone run if the user tells you the router window is bad. If drone1 doesn't come back after a reboot:
stop, run `getent hosts drone1.local drone1-2.local`, report, and wait. No power-cycles, no retry loops.

## Finish
- Commit: `feat(fc_usb): dwc2 host driver knob, /dev/fc udev rule, ModemManager off`
  (trailer `Co-Authored-By: ...`). Never push, don't merge.
- Rebase, `make lint && make test`, post `READY: track/A <sha>` and a 3-line evidence summary on the board, and report to the user.
- **Next (not part of this task):** the user connects the FC (propellers off) and runs one read-only probe. Only after
  that is A2 (`mavlink_router`) continued.
