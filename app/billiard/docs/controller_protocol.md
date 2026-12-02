# Billiard controller protocol (roadmap K1)

**Status: draft v0.1.** Section 1 to 5 is the wired link between the STM32 table unit and the ESP32 (to be implemented by the firmware team; values marked **(proposal)** are open). Section 6 onward is how the ESP32 turns a frame into the backend events that already exist (README section 8). The backend is not changed by any of this.

Test assets in this repo: `app/tests/fixtures/rs485_frames.json` (frames and the event each becomes), `app/tests/fixtures/controller_events.json` (backend contract scenarios), `app/tests/device_simulator.py` (a model of the ESP32) and `app/tests/rs485_reference.py` (CRC and frame layout, **reference only**).

## 1. Roles

The ESP32 is the bus **master**. A table unit (STM32) never speaks unless it is polled, so two units can never collide. The STM32 only knows its own table; the ESP32 maps the bus address to a `table_id`.

## 2. Frame format

```text
byte 0      0xAA            start byte
byte 1      ADDR            table unit address (0x01 to 0x1F); the master is 0x00
byte 2      CMD             command (sections 3 and 4)
byte 3      LEN             payload length, 0 to 32
bytes 4..   PAYLOAD         LEN bytes
last 2      CRC             CRC-16/MODBUS over bytes 1 to the end of the payload, low byte first
```

- **CRC-16/MODBUS:** polynomial 0xA001 (reflected), initial value 0xFFFF, no final XOR. Check value: the ASCII text `123456789` gives `0x4B37`.
- Numbers inside a payload are big-endian (`u16` = two bytes, high byte first).
- **Resynchronisation:** a gap of 20 ms or more between two bytes ends a frame. A frame with a wrong start byte, length or CRC is dropped silently, never answered.
- **Frame counter (FC):** the first payload byte of every frame **from a table unit** is a counter, 0 to 255 then wrapping, increased for each new frame. A frame is resent with the **same** FC until it is acknowledged, so the ESP32 can tell a resend from a new frame.

## 3. Table unit to ESP32 (answers to a poll)

Every command below carries FC as payload byte 0. "Body" is what follows FC. Each command becomes exactly one backend event.

| CMD | Name | Body | Backend event (and `data`) |
|-----|------|------|----------------------------|
| 0x01 | BUTTON | `u8` button code (below) | `button_press`, `data.action` |
| 0x02 | SCORE | `u16` score A, `u16` score B | `score_change`, `data.score_a`, `data.score_b` |
| 0x03 | SESSION_START | `u16` package id, 0 = none (optional) | `session_start`, `data.package_id` only when not 0 |
| 0x04 | SESSION_STOP | optional `u16` score A, `u16` score B | `session_stop`, final scores when present |
| 0x05 | GAME_START | none | `game_start` |
| 0x06 | GAME_END | optional `u16` score A, `u16` score B | `game_end`, final scores when present |
| 0x07 | NEW_GAME | optional `u16` score A, `u16` score B of the game that just finished | `new_game` |
| 0x08 | TIME_EXTEND | `u16` minutes (1 to 480) | `time_extend`, `data.minutes` |
| 0x09 | TABLE_STATUS | `u8` status code (below) | `table_status`, `data.status` |
| 0x0A | ERROR | `u16` error code | `device_error`, `data.code` = `E` plus the number on 4 digits (`E0042`) |
| 0x0B | HEARTBEAT | `u8` major, `u8` minor, `u8` patch | `heartbeat`, `data.firmware_version` = `major.minor.patch` |
| 0x0C | SCORE_RESET | none | `score_reset` |

**Button codes** (`BUTTON`, mapped to `BUTTON_ACTIONS` in the backend): 1 `score_a_up`, 2 `score_a_down`, 3 `score_b_up`, 4 `score_b_down`, 5 `reset_score`, 6 `new_game`, 7 `end_game`. An unknown code is dropped by the ESP32 (the backend would reject it).

**Status codes** (`TABLE_STATUS`): 1 `reserved`, 2 `maintenance`, 3 `available`. `playing` has no code: only a session start makes a table playing.

**Scores.** Prefer `SCORE` with the absolute scores after every change; the backend then stores exactly what the unit shows (the device wins on scores). Score button frames (`score_a_up` and so on) are +/-1 on the *server's* score and are only a fallback; if both are sent, send the `SCORE` frame after the button.

## 4. ESP32 to table unit

| CMD | Name | Payload | Meaning |
|-----|------|---------|---------|
| 0x10 | POLL | none | "send me your next queued frame; with nothing queued, stay silent" |
| 0x11 | ACK | `u8` FC | The ESP32 has **stored** the frame with this FC (in its flash queue). The unit may drop it and send the next one |
| 0x12 | DISPLAY | `u16` score A, `u16` score B, `u8` game number, `u16` remaining minutes (0xFFFF = no countdown), `u8` status code (section 3), `u8` flags | What the unit shows |

`DISPLAY` flags: bit 0 = the controller is offline (Wi-Fi or server down; local mode), bit 1 = a session is active, bit 2 = the countdown has ended (`ends_at` has passed; the backend only flags overtime and never stops a session by itself).

**Polling loop (proposal).** The master polls each address in turn about every 100 ms. A unit with a queued frame answers the POLL with that frame; a unit with nothing queued stays silent (the master times out after 20 ms and moves on). The master answers a valid frame with an ACK (FC) and, when the displayed data changed, a DISPLAY. A unit resends the same frame (same FC) on every poll until it receives the ACK. The ESP32 ACKs only **after** the event is written to its flash queue, so a power cut never loses a button press that the unit believes was delivered.

## 5. Dropped and duplicate frames

| Case | ESP32 behaviour |
|------|-----------------|
| Wrong start byte, length or CRC | Drop, no ACK. The unit resends |
| Unknown command, unknown button or status code, address not in the map | Drop, no ACK, count it for diagnostics (do not ACK something that was not understood) |
| Same FC as the last accepted frame of that address | A resend: ACK again, do **not** create another event |

## 6. From a frame to a backend event (ESP32 side)

For each accepted frame the ESP32 creates one event for `POST /billiard/controller/events` (live) or `/sync` (replay). The unit supplies `event` and `data`; the ESP32 adds the rest:

| Field | Value |
|-------|-------|
| `event_id` | Unique, stable across retries, for example `<device_id>-<device_seq>` |
| `device_seq` | Monotonic, starts at 1, **survives reboot** (flash) |
| `table_id` | From the address map |
| `timestamp`, `clock_synced` | The ESP32 clock; `clock_synced` is false until NTP has succeeded. With a false value the server uses its own time |
| `local_session_id` | `LOCAL-S-n`, assigned at `session_start` (counter in flash) and sent on every later event of that session |
| `local_game_id` | `LOCAL-G-n`, assigned at `game_start`; for `new_game` it is the game that finished, and `data.new_local_game_id` is the next one |
| `data.expected_version` | **`table_status` only.** The table's `status_version` from the last `GET /billiard/controller/state`. A stale value is a `conflict` and nothing is applied |

Rules the ESP32 must follow (details in README section 8):

1. Events are applied by `device_seq`, never by timestamp.
2. The ESP32 may discard queued events only up to `server_state_version` in the response, and resends everything above it. After a reboot it reads `GET /billiard/controller/state` and discards up to its `server_state_version`.
3. `accepted` and `duplicates` are done. A `rejected` event is not applied and is kept by the server for inspection; it keeps the cursor from moving, so fix or log it. A `conflict` means the server state differs: read `/state`, decide again, send a **new** event (new `device_seq` and `event_id`).
4. Billing is never decided on the device. A `session_stop` only reports what happened.
5. Heartbeat at least every 30 seconds (the server shows the controller offline after 90 seconds of silence).

## 7. Examples

Frame (hex) to the event the ESP32 builds. FC is the first payload byte.

| Frame | Meaning | Event (the ESP32 adds ids, `device_seq` and time) |
|-------|---------|---------------------------------------------------|
| `aa 01 02 05 07 00 03 00 02 66 53` | table 1, SCORE, FC 7, 3 to 2 | `{"event": "score_change", "table_id": 1, "data": {"score_a": 3, "score_b": 2}}` |
| `aa 01 01 02 05 06 3a ae` | table 1, BUTTON, code 6 | `button_press` with `data.action` = `new_game` and `data.new_local_game_id` |

The full table of frames, including the invalid ones that must be dropped, is `app/tests/fixtures/rs485_frames.json`; every frame written in hex in this document is decoded (start byte, length, CRC) by the test `test_the_protocol_document_names_every_event_command_and_button`.

## 8. How the firmware team can test

1. **Frames:** feed every `frames[].frame_hex` to the parser and compare with `event` and `data`; feed every `invalid_frames[]` and expect a drop. The parser must also produce the same CRC as `rs485_reference.py` (`0x4B37` for `123456789`).
2. **Backend contract:** replay `controller_events.json` scenarios against a test server: each scenario lists the setup, the events and the expected `accepted`, `duplicates`, `rejected`, `conflicts` and `server_state_version`.
3. **Offline day and reboot:** `DeviceSimulator` (`app/tests/device_simulator.py`) shows the expected queue, `device_seq`, local ids and resend behaviour; `test_controller_contract.py` replays a day offline and a reboot in the middle of a sync.

## 9. Open decisions

Baud rate and address range (hardware_spec.md section 3); polling period; whether table units are allowed to send `SESSION_START`/`SESSION_STOP` themselves or only the POS does (the backend accepts both and maps a device session to one the POS already started); display layout; firmware update method.
