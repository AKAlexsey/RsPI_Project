# swarm-pi: finding and diagnosing services on the Pi

These commands run on the drone (`ssh akalexsey@drone1.local`) unless a block says "laptop". Architecture:
[README.md](README.md).

Notes before you start:

- `sudo` asks for the Pi user's password. Commands marked `sudo` need it; the rest don't.
- `[s]warm` in a grep pattern is a trick: the pattern doesn't match the grep process itself.

## 1. First look: one command

```bash
swarm-status
```

It shows:

- drone id, uptime, load, memory, disk;
- every `swarm-*.service` and `mavlink-router.service`: active state, sub-state, **restart count**, PID;
- who holds `/dev/serial0`, `/dev/fc`, `/dev/i2c-1` open;
- Wi-Fi rfkill state, wifi-guard mode, power-save;
- temperature and `throttled` flags. These read "unknown" without sudo: run `sudo swarm-status` for them.

Wi-Fi, gateway ping, throttling and mDNS name every minute, no sudo:
```bash
journalctl -t swarm-linkmon -n 5 -o cat
# up=1234s wlan0 signal=-52 tx=72.2MBit/s gw=192.168.2.1 ping=ok rtt=3.1ms throttled=0x0 mdns=drone1.local
```

## 2. Processes (`ps`)

### 2.1 What you should see

```bash
ps -eo pid,user,etime,%cpu,%mem,unit,cmd | grep -E '[s]warm|[m]avlink'
```

Expected today (M6 stubs, no router yet):

| UNIT | USER | CMD |
|---|---|---|
| `swarm-comm.service` | `akalexsey` | `/opt/swarm/venv/bin/python -m swarm.comm` |
| `swarm-tof.service` | `akalexsey` | `/opt/swarm/venv/bin/python -m swarm.tof` |
| `swarm-fc.service` | `akalexsey` | `/opt/swarm/venv/bin/python -m swarm.fc` |

After A2 there is one more process: `mavlink-routerd` (unit `mavlink-router.service`).

Not visible in `ps`, and that is normal:

- `swarm-logic`: disabled until the logic exists.
- `swarm-linkmon`: a oneshot that runs about 1 s every 60 s. Check it with `systemctl list-timers swarm-linkmon.timer`.
- `swarm.target`: a group of units, not a process.

Hand-run tools show up as their own processes when they run:

- `swarm-run ...` runs as `/opt/swarm/venv/bin/python /opt/swarm/app/scripts/<name>.py` in your SSH session's `session-N.scope`.
- `esp32ctl ...` runs as `... python -m swarm.esp32.cli`.

### 2.2 Useful variants

```bash
ps -o pid,ppid,etime,cmd -p "$(systemctl show -p MainPID --value swarm-fc)"   # the main process of one service
pgrep -af 'swarm\.'                                  # PIDs + command lines of all swarm modules
top -p "$(pgrep -d, -f 'swarm\.')"                   # live CPU/mem of the swarm modules (q to quit)
systemd-cgls --no-pager -u swarm-comm.service        # process tree of one unit
```

The `ETIME` column is the time since start. A service whose `ETIME` is always a few seconds is crash-looping
(see §3.3).

## 3. systemd

### 3.1 Which units exist and in which state

```bash
systemctl list-dependencies swarm.target            # the stack: what swarm.target pulls in
systemctl list-units 'swarm*' 'mavlink*' --all      # all swarm units incl. inactive/failed
systemctl list-unit-files 'swarm*' 'mavlink*'       # enabled / disabled / masked
systemctl list-timers 'swarm*'                      # linkmon schedule (last/next run)
systemctl --failed                                  # anything failed on the whole system
```

### 3.2 One service in detail

```bash
systemctl status swarm-fc                           # state, PID, cgroup, last 10 log lines
systemctl cat swarm-fc                              # the unit file as systemd sees it (ExecStart, After, Restart)
systemctl show -p ActiveState,SubState,NRestarts,MainPID,ActiveEnterTimestamp,ExecMainStatus swarm-fc
systemctl show -p After,Wants,PartOf swarm-fc       # ordering and grouping
```

The unit files are generated. Don't edit them on the Pi:

- `/etc/systemd/system/swarm-*.service` and `swarm.target` come from the `services` role (first line
  `# ANSIBLE MANAGED: services`);
- `swarm-linkmon.*` comes from `common`.

### 3.3 Crash-loop check

```bash
systemctl show -p NRestarts swarm-comm swarm-tof swarm-fc
journalctl -u swarm-fc -b --no-pager | grep -E 'Traceback|Error|Main process exited' | tail
```

- `NRestarts` grows: the process dies and systemd restarts it after 2 s, forever (no start limit). The traceback
  in the journal shows why.
- `NRestarts` resets to 0 at every reboot and after `systemctl reset-failed`.

### 3.4 Start, stop, restart

```bash
swarm-stop          # sudo systemctl stop swarm.target: frees /dev/serial0 and /dev/i2c-1 for manual tests (once the modules open them)
swarm-start         # start the stack again
sudo systemctl restart swarm-fc          # one service
sudo systemctl restart swarm.target      # the whole stack
```

The stack starts at boot (`services_autostart: true`). Stopping it lasts until the next start or reboot.

## 4. Logs (journald, persistent)

```bash
swarm-logs                      # follow all swarm units + mavlink-router (Ctrl+C to quit)
swarm-logs fc                   # follow one: fc = swarm-fc
journalctl -u swarm-fc -b       # this boot only, whole history
journalctl -u 'swarm-*' --since '10 min ago' --no-pager
journalctl -u mavlink-router -b                  # after A2
journalctl -p warning -b                         # warnings and errors of everything since boot
journalctl -k -b                                 # kernel messages (USB, UART, I2C); or: sudo dmesg -T
```

A previous boot (the journal survives reboots, 200 MB cap):
```bash
journalctl --list-boots | tail -3               # one line per boot: index, id, first/last entry
journalctl -b -1 -e                              # end of the previous boot: what happened right before a reboot
```

The stub services log one `heartbeat #N` line every 10 s. If those lines stop while the unit is active, the
process hangs.

## 5. Devices: who owns what

```bash
cd /opt/swarm/app && /opt/swarm/venv/bin/python -m swarm.devices /dev/serial0 /dev/fc /dev/i2c-1
# today:  /dev/serial0 -> /dev/ttyAMA0: free
# later:  /dev/serial0 -> /dev/ttyAMA0: in use by swarm-comm (PID 612, python)   (exit 1 if any device is owned)
```

| Device | Owner by design (today: free, the stubs don't open devices) | Check that it exists / works |
|---|---|---|
| `/dev/serial0` → `ttyAMA0` | `swarm-comm` | `ls -l /dev/serial0`; `esp32ctl info` (fw, id, mac). Once `swarm-comm` really opens the port: `swarm-stop` first, `swarm-start` after |
| `/dev/i2c-1` | `swarm-tof` | `swarm-run i2c_scan.py` (0x70 + 0x29 per channel). Same `swarm-stop` rule once `swarm-tof` is real |
| `/dev/fc` → `ttyACM0` | `mavlink-router` (after A2); nobody today | `ls -l /dev/fc`, `lsusb \| grep 1209:5741`, `udevadm info /dev/fc \| grep -E 'ID_MODEL\|ID_USB_INTERFACE_NUM'` |

`swarm.devices` only sees your own user's processes. The swarm services run as your user, so it sees them. Use
`sudo` to see root processes, for example `mavlink-routerd`: `sudo fuser -v /dev/ttyACM0`.

## 6. Inter-process bus and FC ports

```bash
ls -l /run/swarm/                                    # <ns>.sock (PUB) and <ns>.cmd.sock (commands) per service
# Ask a service over the command channel (contract §6). Exit 0 ok, 1 error reply, 2 timeout:
swarm-run bus_cmd.py tof ping                        # -> {"uptime_s": 6.868}
swarm-run bus_cmd.py tof version                     # -> {"contract": 1, "service": "tof", "version": "stub"}
swarm-run bus_cmd.py fc snapshot                     # latest payload of every topic (no frames)
# Listen to one bus (the <ns>.service health topic comes at 1 Hz, contract §7):
cd /opt/swarm/app && /opt/swarm/venv/bin/python -c \
  "from swarm import bus; print(bus.Subscriber('fc').recv(timeout_ms=3000))"
# -> ('fc.service', {'v': 1, 'ts_ms': 3836117, 'state': 'ok', 'detail': 'stub', 'uptime_s': 9.0, 'seq': 10})
```

### 6.1 Diagnostic tools (iteration 2; all read-only, run with `swarm-run` on the Pi)

They read the bus, so they work **while the services run**. The device tools (`i2c_scan.py`, `tof_read.py`,
`tof_web.py`, `esp32ctl`, `esp32_monitor.py`) open the hardware themselves. They refuse to start while a service owns
the device: `swarm-stop` first, `swarm-start` after.

| Tool | Shows | Typical use |
|---|---|---|
| `bus_cmd.py <ns> <cmd> ['<json>']` | One command reply (exit 0 ok, 1 error reply, 2 timeout) | `bus_cmd.py esp32 ping`, `bus_cmd.py tof snapshot`. `snapshot` = the latest payload of every topic except frames |
| `api_read.py [--watch --seconds N]` | Every `fc`, `tof` and `esp32` value through `swarm.api`, with `age_s` and `stale` | First check that the services and the API agree |
| `api_fc_check.py` | FC mode, armed, guided and yaw with their ages | FC telemetry alive? |
| `fc_bus_rates.py [--seconds N] [--sample] [--json]` | Count, rate and longest gap of every `fc.*` topic (default 60 s). `absent` for a sensor the FC doesn't have | A topic slower than `fc_telemetry_rates_hz`, a stalled FC stream |
| `fc_cmd_check.py [--restart-check] [--json]` | **Not read-only: it sends bus commands** (lease, `hold`, refused setpoints), never MAVLink. Stops with exit 3 unless the FC is connected, disarmed and not in GUIDED. Checks the lease rules, `not_guided`, `bad_arg`, and that 0 setpoints and 0 gripper commands went to the FC | The D4 acceptance; after a `swarm-fc` change |
| `tof_watch.py [--grid NAME] [--once]` | `tof.health`, `tof.obstacles` per second, and optionally one sensor's zone grid | Hand test, a sensor that stops |
| `tof_config.py [-f FILE]` | Validates `tof.yaml` and prints the effective values | After editing `/etc/swarm/tof.yaml` on the Pi |
| `uwb_ranges.py [--seconds N] [--json]` | UWB state and live ranges (`UWB: not available` without a module) | UWB bring-up (U6) |
| `esp32_mesh_peer.py --port /dev/serial/by-path/… --expect-mac MAC` | **Laptop**, not the Pi. A laptop ESP32 board as a mesh peer: `--status`, `--peers`, `--send TO JSON`, `--state JSON`, `--watch S` | The other end of mesh tests. Opening the port resets the board; always use the by-path name and `--expect-mac` |

**Reading `esp32.service` (`bus_cmd.py esp32 snapshot`):**
- `ok` = the link is up, the firmware has the mesh, and the id equals `DRONE_ID`;
- `degraded` = the detail names the reason: no answer, no mesh, an id mismatch, `dup_id`, `mesh_config`/`uwb_config`
  rejected, or UWB required but missing;
- `error` = `/dev/serial0` can't be opened.

After A2:
```bash
sudo ss -ulpn | grep -E ':1455[1-3]'                 # router listening on 14551/14552/14553
cat /etc/mavlink-router/main.conf
swarm-run fc_heartbeat.py                            # HEARTBEAT through UDP 14553: type, autopilot, armed/disarmed
```

## 7. Hardware and boot level

```bash
ls /sys/bus/platform/drivers/dwc2/                   # must list 3f980000.usb (USB host driver, spec 4.5)
lsusb                                                # FC: 1209:5741 ArduPilot
grep -A3 'ANSIBLE MANAGED' /boot/firmware/config.txt # managed blocks: uart_esp32, i2c, fc_usb
cat /proc/cmdline | tr ' ' '\n' | grep console       # must NOT contain console=serial0/ttyAMA0
sudo vcgencmd get_throttled                          # 0x0 = no under-voltage/throttling since boot
sudo vcgencmd measure_temp
od -An -tx1 /proc/device-tree/chosen/bootloader/rsts # reset reason: 00 00 00 20 = watchdog, 00 00 10 00 = power-on
```

## 8. Health table from the laptop

```bash
make verify HOST=drone1        # laptop: PASS/WARN/FAIL per role, read-only, about 1–2 min
make ping HOST=drone1          # laptop: SSH + Python reachable
```

## 9. Symptoms → where to look

| Symptom | First checks | Usual cause / fix |
|---|---|---|
| `ssh drone1.local` fails: "Could not resolve hostname" | Laptop: `getent hosts drone1.local drone1-2.local`; wait 2 min | Pi off or still booting. Hourly router key renewal (known issue). Rare avahi rename (linkmon heals it within 5 min) |
| Script says ``swarm-comm owns /dev/serial0 (PID …) - run `swarm-stop` first`` (once the modules are real) | `swarm-status` | Expected: run `swarm-stop`, then your script, then `swarm-start` |
| A service restarts again and again | §3.3 `NRestarts`, journal traceback | Python error in the module. Fix in `app/`, `make deploy` |
| `/dev/fc` missing | `lsusb`, `journalctl -k -b \| grep -i -E 'usb\|acm'`, `ls /sys/bus/platform/drivers/dwc2/` | FC unpowered or cable is power-only. FC in bootloader (another USB id). Wrong ids in group_vars. `dwc2` not bound → `make setup` |
| `fc_heartbeat.py` times out (after A2) | `systemctl status mavlink-router`, `ls -l /dev/fc`, main.conf | Router down or FC missing. The client must send first (`udpout`). `SERIAL0_PROTOCOL` not 2 |
| Pi rebooted by itself | `journalctl --list-boots`, `journalctl -b -1 -e`, reset reason (§7), `throttled` | Watchdog reset after a freeze (USB driver, power dip). Power: the throttled bits are set |
| `sudo` asks for a password | – | Expected since the re-image. Ansible gets it from the vault |
| ESP32 doesn't answer | `bus_cmd.py esp32 snapshot` (`esp32.service` detail, `esp32.link`); `journalctl -u swarm-comm`. `esp32ctl info` only after `swarm-stop` (it opens the port). A plain `esp32ctl reset` only pulses EN and works while `swarm-comm` runs (`--wait-hello` opens the port and is refused) | ESP32 USB plugged in (shares UART0). Wiring TX/RX. Firmware crashed: `swarm-comm` reconfigures it after a reset by itself |
| ToF sensor missing | `tof_watch.py --once` (`tof.health` per sensor); `journalctl -u swarm-tof`. `i2c_scan.py --channels 0-5` only after `swarm-stop` | Channel 5 sensor known missing (`enabled: false`). Loose harness. A missing sensor is probed again every `tof_retry_s` (30 s) |
| `tof.obstacles` sectors look wrong | `tof_config.py` (poses); `tof_watch.py --grid <name>` | The poses in `tof_sensors` are placeholders until the sensors are mounted and calibrated |
| No peers in `esp32.peers` | `esp32.link`, `esp32.status.channel` on both ends | `esp32_mesh_channel` differs, the other board has the same id (`dup_id`), or it is out of range |
| UWB rows WARN in `make verify` | `uwb_ranges.py` | Expected until a board with a UWB module and the U4 firmware is on the drone (U6) |
| Changes made on the Pi disappeared | – | Ansible re-renders managed files. Change the inventory or roles instead |
