# ESP32 ↔ UWB3000F00: pins and connections

Applies to the **current ESP32 DevKit V1 (30-pin)** and the future **ESP32-DevKitC-32UE**. The GPIO numbers are identical on both.

> **Changed 2026-12-06 (decision G-P1, user):** CS moved from GPIO5 to **GPIO4**, IRQ from GPIO4 to **GPIO34**.
> GPIO5 is a strapping pin, and these pins match the pin registry and the UWB contract
> ([uwb_ranging.md](../contracts/uwb_ranging.md) §2).

## 1. Signal connections

| UWB pin | Name | → | ESP32 pin | Notes |
|---|---|---|---|---|
| 11 | CLK | ← | **GPIO18** (D18) | SPI clock (VSPI) |
| 12 | MOSI | ← | **GPIO23** (D23) | ESP32 → module |
| 13 | MISO | → | **GPIO19** (D19) | Module → ESP32 |
| 14 | CSN | ← | **GPIO4** (D4) | Chip select, active low |
| 15 | IRQ | → | **GPIO34** (D34) | Input-only pin with no internal pull: the **100 kΩ pull-down to GND** at the module holds it low. Configure active-high, rising-edge interrupt |
| 10 | NRSTn | ↔ | **GPIO27** (D27) | **Open-drain only:** drive LOW to reset, otherwise set as INPUT (released). **Never drive HIGH.** |
| 9 | WAKEUP | — | **GND** | Tied to ground (not used) |
| 8 | EXTON | — | not connected | |
| 16–22 | GPIO0–6 | — | not connected | Reserved (optional status LEDs later) |

## 2. Power and ground

| UWB pins | Connection |
|---|---|
| **1 + 2 + 3** (GND) | Solder-bridge them together, then **one wire to common GND** |
| **4 + 5 + 6** (VCC) | Solder-bridge them together, then **one wire to 3.3 V from the dedicated AMS1117 #2** |
| **7** (GND) | **Its own short wire** to the GND bridge on pins 1–3. ⚠ **Never bridge to pin 6 (VCC)**, which sits right next to it |

- **Supply:** 5 V BEC → **AMS1117 #2 (3.3 V, UWB module only)** → UWB VCC. Allowed range is 2.4–3.6 V.
  - ⚠ Measure **3.3 V at the AMS1117 output with nothing connected** before attaching the module.
- **Decoupling:** **10 µF + 100 nF** directly at the VCC bridge, to GND.
- **Ground:** the module, the ESP32, AMS1117 #2 and the BEC share a common ground.
- **Current budget (channel 9):** 88 mA receiving, 69 mA transmitting, < 1 µA asleep. Plan for about **100 mA peak**.

## 3. ESP32 pin usage overview

| ESP32 GPIO | Used for |
|---|---|
| GPIO1 (TX0) | UART → Pi GPIO15 (RXD) |
| GPIO3 (RX0) | UART ← Pi GPIO14 (TXD) |
| EN | ← Pi GPIO23 via 1 kΩ (reset) |
| GPIO0 (IO0) | ← Pi GPIO24 via 1 kΩ, **only on the DevKitC-32UE** (bootloader flash method) |
| GPIO4 | UWB CSN |
| GPIO34 | UWB IRQ |
| GPIO18 | UWB CLK |
| GPIO19 | UWB MISO |
| GPIO23 | UWB MOSI |
| GPIO27 | UWB NRSTn |
| **Avoid:** GPIO0, GPIO2, GPIO5, GPIO12, GPIO15 | Strapping pins (GPIO0 only for the bootloader line from the Pi) |
| **Do not use:** GPIO6–11 | Connected to the internal flash |

## 4. Firmware settings

- **SPI:** VSPI, mode 0. Start at **≤ 2 MHz** for initialisation, then raise to 8–16 MHz once it's stable.
- **Bring-up check:** read the DEV_ID register, which should return **`0xDECA0302`**.
- **Reset sequence:**
  1. Set GPIO27 to output LOW for 2 ms.
  2. Switch GPIO27 to input (released).
  3. Wait about 5 ms before the first SPI access.
- **UWB channel:** **9** (~8 GHz), for separation from the 5.8 GHz VTX.
- **Ranging:** DS-TWR, with time slots coordinated over ESP-NOW. Results go to the Pi as `{"evt":"range","id":"DRONE_2","d":3.42}`.

## 5. Modules available (user, 2026-12-06)

Two UWB3000F00 modules, for laptop boards A and B (plan §4b, step UH). drone1 and drones 2–5 need more modules later.

## 6. Mounting

- Keep the PCB antenna area **at least 5 mm from any metal or carbon fibre**, overhanging the edge of its mount.
- Mount it on top of the drone on a plastic standoff, away from the VTX and battery, with all drones' modules facing the same way.
- Use **30 AWG wires** for the signal lines, kept short (< 10 cm for SPI).
- Secure the module and its wires with glue against vibration.

