# Track A, task A3: debug "opening the FC USB port freezes drone1" (prompt). Do this before M5

Start: `cd /home/akalexsey/AI_Projects/swarm-wt-A && claude --agent developer`, then paste everything below the line.

---

You are the developer on **Track A** of the swarm-pi project. This is a **diagnosis task, not M5**. Don't write roles.
Follow `docs/Development_tasks/parallel/00_COORDINATION.md` (drone lock, board, escalation). Worktree
`/home/akalexsey/AI_Projects/swarm-wt-A`, branch `track/A`. Commit nothing unless asked: the output is evidence on the board.

## What is known (architect, 2026-12-03)
- The FC (GEPRC Taker H743) runs ArduPilot now: USB `1209:5741`, `/dev/ttyACM0`, serial
  `ArduPilot_GEPRC_TAKER_H743_31004C001351333335333233`. No ModemManager.
- Twice (16:51 and 16:57), a read-only pymavlink script opened `/dev/ttyACM0` on drone1. It printed nothing, the journal
  stops right after the ssh session opens, and the Pi was back about 1 min later (hardware watchdog, 60 s). The reset
  register reads as a watchdog reset; `throttled=0x0` before and after.
- The Pi ran 4–5 min with the FC attached and stable until the port was opened.
- **FC power so far: only from the Pi's USB port.** On 2026-12-02, Betaflight on the same port answered MSP fine,
  but then the battery was connected.
- USB host driver: `dwc_otg` with FIQ (`dmesg | grep dwc`). The `dwc2` lines in config.txt are in `[cm4]`/`[cm5]` (inactive).
- Two suspects: **(P) power dip** from the bus-powered FC, or **(D) a `dwc_otg` lockup** under ArduPilot's USB stream.

## Safety (read twice)
- The battery will be connected, so **the ESCs are live. Propellers must be removed.** Ask the user to confirm it in
  words before step 2.
- Read-only MAVLink only: HEARTBEAT, PARAM_REQUEST_READ. **No** param writes, no commands, no arming, no motor test,
  no `MAV_CMD_*`.
- Each attempt may freeze drone1 once. **Never more than one attempt per configuration.** After a freeze, wait 3 min,
  don't power-cycle (the watchdog resets it), and don't retry in a loop.
- Don't touch boot files, don't install packages, and don't change any config on the Pi in this task.
  `modprobe netconsole` is runtime-only and gone after a reboot.
- No drone runs between :20 and :30 past the hour (router key renewal).

## Step 0: ask the user (in your terminal), record the answers on the board
1. How is the **Pi** powered: USB supply / power bank, or the drone's power board (BEC)? Will that change when the battery
   is connected? Keep the Pi's supply the same for the whole task if possible.
2. Confirm: **propellers removed**. Then ask them to connect the battery, so the FC runs on its own regulator, with USB still to the Pi.

## Step 1: capture kernel messages on the laptop (best effort, 10 min max)
- Laptop: its address `ip -4 addr show wlo1`, its MAC `ip link show wlo1` (same LAN as the Pi, so the target MAC is the
  laptop's own), and the Pi address `getent hosts drone1.local`.
- Laptop listener: `nc -u -l -k 6666 | tee <scratch>/netconsole.log` (in the background).
- Pi: `sudo modprobe netconsole netconsole=6665@<pi_ip>/wlan0,6666@<laptop_ip>/<laptop_mac>`, then `sudo dmesg -n 8`.
  Test it: `echo "netconsole test" | sudo tee /dev/kmsg` must appear in the laptop log.
- If brcmfmac refuses netpoll (`netconsole: ... not supported` or no test line), skip netconsole and note it. As a
  fallback keep `ssh drone1.local 'sudo dmesg -w'` running into a laptop file during step 2.

## Step 2: one attempt with the FC on battery power (under the lock)
Use this probe (prints before each step, so the last line shows where it stopped):
```python
import time
print("t0 start", flush=True)
from pymavlink import mavutil
print("t1 import ok", flush=True)
m = mavutil.mavlink_connection("/dev/ttyACM0", baud=115200)
print("t2 port open", flush=True)
hb = m.wait_heartbeat(timeout=10)
print("t3 heartbeat", None if hb is None else (hb.autopilot, hb.type, bool(hb.base_mode & 128)), flush=True)
for name in ["SERIAL0_PROTOCOL", "FRAME_CLASS", "ARMING_CHECK"]:
    m.mav.param_request_read_send(m.target_system, m.target_component, name.encode(), -1)
    msg = m.recv_match(type="PARAM_VALUE", blocking=True, timeout=3)
    print("t4", name, None if msg is None else (msg.param_id, msg.param_value), flush=True)
n, end = 0, time.time() + 60
while time.time() < end:
    if m.recv_match(blocking=True, timeout=1) is not None:
        n += 1
print("t5 messages in 60 s:", n, flush=True)
```
Save it in your scratch dir. Run it as
`flock -w 600 <lock> timeout 120 ssh drone1.local '/opt/swarm/venv/bin/python -u -' < probe.py`.
Before and after: `ssh drone1.local 'uptime; sudo vcgencmd get_throttled; journalctl --list-boots | tail -2'`.

## Step 3: interpret, report, stop
- **Pi stays up** and t5 counts messages → suspect (P) power. Also show `throttled` (bits other than 0x0 = under-voltage
  during the test). Stop here.
- **Pi freezes** → suspect (D). Post the last `tN` line, the netconsole/`dmesg -w` tail, and the boot list. Stop here.
- Either way: post `LOG <time> (A3): ...` in your board section with the user's answers, the outputs (trimmed), and your
  reading. Then tell the user. **Don't start the next test yourself.** The architect decides the next step: (P) a hardware
  power fix; (D) `SR0_*` rates, `dwc_otg.fiq_fsm_enable=0`, or the `dwc2` host driver.
- Afterwards: `sudo modprobe -r netconsole` (if loaded). Ask the user whether to disconnect the battery.
