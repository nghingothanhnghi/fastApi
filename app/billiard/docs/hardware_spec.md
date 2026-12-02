# Billiard controller: hardware specification (roadmap K0)

**Status: draft v0.1, for agreement with the firmware and electronics team.** Values marked **(proposal)** are not yet agreed and are the first things to confirm. Physical firmware and hardware deployment are **outside this repository's scope**: this repo owns the HTTP contract (README section 8), the protocol text ([controller_protocol.md](controller_protocol.md)), a simulator and contract tests.

## 1. Block diagram

```text
 table side                                                        office side                            cloud
┌────────────────────┐  UART   ┌──────────────┐   RS485 bus    ┌──────────────────┐  UART  ┌───────────────────────┐  Wi-Fi  ┌─────────┐
│ STM32 MCU          │────────▶│ RS485        │═══A/B pair════▶│ RS485-to-UART    │───────▶│ ESP32-WROOM           │────────▶│ FastAPI │
│ buttons, display,  │◀────────│ transceiver  │◀══════════════ │ transceiver      │◀───────│ (CH340 USB-to-UART    │◀────────│ backend │
│ local scores       │         └──────────────┘                └──────────────────┘        │  for programming)     │         └─────────┘
└────────────────────┘                                                                      └───────────────────────┘
```

Two protocols, two owners:

| Link | Protocol | Defined in | Implemented by |
|------|----------|------------|----------------|
| STM32 to ESP32 (wired) | RS485 frames, master/slave polling | [controller_protocol.md](controller_protocol.md) sections 2 to 4 | Firmware team |
| ESP32 to FastAPI (Wi-Fi) | HTTPS JSON events, device headers | README section 8 (already built) | Backend (done) and ESP32 firmware |

The STM32 **never talks to FastAPI**. The ESP32 is the "controller" the backend knows (one per club): it adds `event_id`, `device_seq`, timestamps and local ids, keeps the offline queue and calls `/billiard/controller/events` and `/sync`.

## 2. Parts and roles

| Part | Role |
|------|------|
| STM32 MCU (one per table unit) | Reads the buttons, drives the display, keeps the local score. Talks UART to its RS485 transceiver |
| RS485 transceiver (table side) | UART to differential A/B, driver-enable (DE/RE) controlled by the STM32 |
| RS485 bus | One twisted pair shared by all table units, half duplex |
| RS485-to-UART transceiver (ESP32 side) | Bus to UART for the ESP32; the ESP32 is the bus **master** |
| ESP32-WROOM (CH340 USB-to-UART) | The controller: polls the table units, translates frames to backend events, queues them while Wi-Fi or the server is down. The CH340 is only for flashing and the serial console |

## 3. Bus settings

| Item | Value |
|------|-------|
| Topology | One master (ESP32), up to 8 table units **(proposal)**, daisy chain, no stubs |
| Baud rate, framing | 115200 baud, 8 data bits, no parity, 1 stop bit (8N1) **(proposal)** |
| Addresses | `0x00` is the master. Table units use `0x01` to `0x1F`; the ESP32 holds the map address to `table_id` (configurable, kept in flash, checked against `GET /billiard/controller/state`) |
| Termination | 120 ohm at **both ends** of the bus only |
| Biasing | One fail-safe bias pair (about 680 ohm to VCC on A, to GND on B) at the master, so an idle bus is a defined level |
| Cable | Shielded twisted pair, shield grounded at the master end only; up to about 100 m at 115200 baud **(proposal)** |
| Direction control | Half duplex: a node enables its driver only while sending and releases the bus within one character time after the last stop bit |
| Isolation | Galvanic isolation on the table-unit side is recommended for the cabling between tables (floor wiring, static) **(proposal)** |

## 4. Signals and pins (to be filled by the electronics team)

| Signal | STM32 | ESP32 | Note |
|--------|-------|-------|------|
| UART TX / RX | USARTx TX/RX to the transceiver DI/RO | UARTn TX/RX to the transceiver DI/RO | 3.3 V logic on both sides |
| Driver enable | GPIO to DE and /RE | GPIO to DE and /RE (or auto-direction transceiver) | |
| Buttons | one GPIO per button, debounced in firmware (20 ms) | none | score A +/-, score B +/-, reset, new game, end game; others as the cabinet design needs |
| Display | SPI/I2C/GPIO as chosen | none | shows the fields of the `DISPLAY` frame |
| Status LED | GPIO | GPIO | bus activity, Wi-Fi and server state |
| Programming | SWD | CH340 USB-to-UART with auto-reset | |

## 5. Power

| Item | Value |
|------|-------|
| Table unit | 5 V or 12 V from the table supply with a local 3.3 V regulator **(proposal)** |
| ESP32 side | 5 V USB or a 5 V rail, 500 mA minimum with Wi-Fi peaks; add bulk capacitance at the module |
| Brown-out | Both MCUs must hold their flash state (`device_seq`, queue, local ids) across a power cut; write with wear levelling and a CRC |

## 6. Persistent state on the ESP32 (what must survive a reboot)

| Item | Why |
|------|-----|
| `device_seq` (monotonic, starts at 1) | The server orders by it and detects reuse |
| Event queue not yet confirmed by `server_state_version` | Replayed after the network returns |
| `LOCAL-S-n` and `LOCAL-G-n` counters and the open local ids per table | Sessions and games started offline must keep their ids |
| Address to `table_id` map and the device key | Configuration |

The device key (`X-Device-Key`) is shown once at registration and must be stored in protected flash; never log it.

## 7. Open decisions

1. Baud rate, maximum number of table units and cable length (section 3).
2. Whether the table side is isolated (section 3).
3. Whether score changes are sent as absolute `SCORE` frames only (recommended) or also as button frames ([controller_protocol.md](controller_protocol.md) section 3).
4. Display content and the unit of the countdown on the display.
5. Over-the-air update of the ESP32 (outside this repo).
