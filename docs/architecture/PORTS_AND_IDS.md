# Registry: ports, sockets, ids, radio channels, pins

**Owner:** architect. This is the one place that says who uses which port, socket, id, channel or pin, so nothing
collides. **To allocate something new:**
1. Post `Q: allocate <what>` on the board.
2. The architect adds it here.
3. Only then use it.

Never reuse a retired entry.

State: 2026-12-04. Entries marked **(planned)** come with iteration 2 milestones; they're reserved now.

## 1. Network ports on the Pi

| Port | Proto | Bound to | Owner | Use |
|---|---|---|---|---|
| 22 | TCP | all interfaces | `sshd` (OS) | SSH, Ansible |
| 5353 | UDP | all interfaces | `avahi-daemon` (OS, `common` config) | mDNS: `droneN.local` |
| 14551 | UDP | **127.0.0.1** | `mavlink-router` endpoint `swarm` | `swarm-fc` (MAVLink component 191) |
| 14552 | UDP | **127.0.0.1** | `mavlink-router` endpoint `guard` | `swarm-wifi-guard` (component 192) |
| 14553 | UDP | **127.0.0.1** | `mavlink-router` endpoint `tools` | Ad-hoc scripts, `fc_heartbeat.py`, `gripper_test.py`, the `mavlink_router` verify probe (component 193) |
| 14554 | UDP | **127.0.0.1** | `mavlink-router` endpoint `params` **(planned, N2)** | `fc-params` (component 194), if Track D gives it its own endpoint |
| 14555–14559 | UDP | 127.0.0.1 | reserved | Future mavlink-router endpoints, one per long-running FC client |
| 5760 | TCP | – | **disabled** (`TcpServerPort = 0`) | The upstream mavlink-router default. It must never listen (verify checks this) |
| 8080 | TCP | all interfaces | `tof_web.py` | Bench ToF viewer, **only while run by hand**. No authentication; LAN only |
| 8081–8089 | TCP | – | reserved | Future bench web tools (hand-run only) |
| 68, 546 | UDP | wlan0 | DHCP client (NetworkManager) | Outbound, OS |
| 123 | UDP | outbound | NTP (`systemd-timesyncd`) | Clock sync |

**Rules:**
- Services talk to each other over `ipc://` sockets (§2), not over TCP/UDP.
- A new network listener must be on 127.0.0.1, unless it is meant for the laptop. A listener that's meant for the
  laptop needs a note here on its authentication.

## 2. IPC sockets and runtime files (`/run`)

| Path | Pattern | Owner | Notes |
|---|---|---|---|
| `/run/swarm/fc.sock` | PUB | `swarm-fc` | Namespace `fc` ([swarm_bus.md](../contracts/swarm_bus.md) §4) |
| `/run/swarm/fc.cmd.sock` | ROUTER | `swarm-fc` | Common commands (`ping`, `version`, `snapshot`) and the `fc` commands (§4.2; the write commands come with D4) |
| `/run/swarm/tof.sock` | PUB | `swarm-tof` | Namespace `tof` (§5) |
| `/run/swarm/tof.cmd.sock` | ROUTER | `swarm-tof` | Common commands (N4) |
| `/run/swarm/esp32.sock` | PUB | `swarm-comm` | Namespace `esp32` (§8, plus `esp32.ranges` from [uwb_ranging.md](../contracts/uwb_ranging.md) §7). Replaced the stub's `comm.sock` (N7) |
| `/run/swarm/esp32.cmd.sock` | ROUTER | `swarm-comm` | Common commands plus `send` and `peers` (§8, N7) |
| `/run/swarm/logic.sock` | PUB | `swarm-logic` (stub, disabled) | Reserved for the logic namespace |
| `/run/swarm/comm.sock` | PUB | `swarm-comm` stub | **Retired with N7**; don't reuse |
| `/run/swarm-wifi-guard/state.json` | file | `swarm-wifi-guard` | Read by `wifi-guard status` (M7) |
| `/run/swarm-linkmon/` | dir | `swarm-linkmon` | avahi self-heal state |

**Every `<ns>.cmd.sock` speaks the command channel of [swarm_bus.md](../contracts/swarm_bus.md) §6** (ROUTER on the service, DEALER on the client). Use `swarm-run bus_cmd.py <ns> <cmd>` by hand. Seen on drone1 on 2026-12-07: `fc`, `tof` and `esp32`, each with `.sock` and `.cmd.sock`. `logic.sock` appears only when that stub is enabled.

`/run/swarm` is created by systemd (`RuntimeDirectory=swarm`, kept until reboot), owned by `swarm_user`.

## 3. MAVLink ids

| Id | Value | Who | Notes |
|---|---|---|---|
| **System id** of drone N | `fc_sysid` = FC `MAV_SYSID` (ArduCopter 4.7; `SYSID_THISMAV` before 4.7) | FC and every Pi client of that drone | Default 1. **Unique per drone (1–5) before two drones share a network** (set by parameter management, N2) |
| System id 255 | – | **Never used by the Pi** | The GCS id (`SYSID_MYGCS`); spec §1.3.9 |
| Component 1 | `MAV_COMP_ID_AUTOPILOT1` | the FC | |
| Component 191 | `MAV_COMP_ID_ONBOARD_COMPUTER` | `swarm-fc` | Heartbeat type `ONBOARD_CONTROLLER` (18), autopilot `INVALID` (8) |
| Component 192 | `ONBOARD_COMPUTER2` | `swarm-wifi-guard` | |
| Component 193 | `ONBOARD_COMPUTER3` | Ad-hoc tools, verify probes | |
| Component 194 | `ONBOARD_COMPUTER4` | `fc-params` **(planned, N2)** | |
| Components 25–99 | `MAV_COMP_ID_USER1…75` | reserved for future Pi clients | 191–194 are all used. Allocate new ones here, never in the 100–190 / 195+ ranges (they have MAVLink meanings) |

## 4. Devices and buses on the Pi

| Device | Owner (one process, spec §1.3.7) | What's on it |
|---|---|---|
| `/dev/fc` → `ttyACM0` | `mavlink-router` | FC USB `1209:5741` (udev rule from `fc_usb`) |
| `/dev/serial0` → `ttyAMA0` | `swarm-comm` (`esp32ctl` while flashing, with the service stopped) | ESP32 UART0, 115200 |
| `/dev/i2c-1` | `swarm-tof` | `0x70` TCA9548A mux; `0x29` VL53L5CX behind mux channels 0–5 |
| `/dev/gpiochip0` | per line, below | |

**GPIO lines on the Pi:**

| GPIO | Owner | Use |
|---|---|---|
| 2, 3 | I2C1 | ToF mux |
| 14, 15 | UART (PL011) | ESP32 link |
| 18 | `servo_bench_pwm` (optional, off) | Bench servo PWM |
| 23 | `esp32ctl` (only while it runs) | ESP32 EN |
| 24 | `esp32ctl` `bootloader` method only | ESP32 GPIO0 |
| 26 | `swarm-wifi-guard` | Ground-mode jumper (input, pull-up) |
| 7–11, 22, 25 | **reserved** | Future SPI device (spec §1.2). If UWB goes on the ESP32 (D9), the reservation stays free for another device |

The full GPIO map is in spec §1.2.

## 5. ESP32 pins (DOIT DevKit V1)

| Pins | Use |
|---|---|
| GPIO1/3 (UART0) | Pi link (same pins as the USB-serial chip) |
| EN | Reset from Pi GPIO23 |
| GPIO18 SCK, 19 MISO, 23 MOSI, 4 CS | **Reserved: UWB SPI** (UWB3000F00/DW3000). CS = GPIO4 (decision G-P1, user 2026-12-06; not the strapping pin GPIO5) |
| GPIO34 | **Reserved: UWB IRQ** (input-only; the module has a 100 kΩ pull-down; decision G-P1) |
| GPIO27 | **Reserved: UWB NRSTn**, open-drain only, never driven high |
| GPIO16/17 (UART2) | **Reserved:** a UART-based UWB module or another serial device |
| GPIO0, 2, 5, 12, 15 | Strapping pins: **never** used for external signals at boot (GPIO12 high breaks flash voltage) |

## 6. Radio channels (per drone, 2.4 GHz / 5.8 GHz)

| Radio | Channel / band | Notes |
|---|---|---|
| Pi Wi-Fi (`wlan0`) | Whatever the router uses (2.4 GHz) | Development link. The Wi-Fi guard may switch it off while armed (M7) |
| ESP-NOW mesh | **Channel 1** (default; 13 is the alternative) | Fixed, band edge (spec Appendix A). Set with `mesh_config`. All drones use the same channel |
| ELRS 2.4 GHz | Frequency hopping across the band | **Model match: one ELRS receiver id per drone.** Takeover = the pilot switches the transmitter model (decision D8) |
| VTX 5.8 GHz | One channel per drone | Goggles switch channel with the takeover. Germany: ≤ 25 mW EIRP licence-free |
| UWB (Track G) | **Channel 9**, ≈ 7.99 GHz, 499 MHz wide (channel 5, 6.5 GHz, by config) | No overlap with 2.4 GHz or the 5.8 GHz VTX. All drones on the same channel and preamble code (UWB contract §2) |

Per-drone channel choices (ELRS model id, VTX channel) are the user's. Record them in a table here when they're set:

| Drone | ELRS model id | VTX channel |
|---|---|---|
| drone1 | – | – |
