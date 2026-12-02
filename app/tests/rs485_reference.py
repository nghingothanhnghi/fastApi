# app/tests/rs485_reference.py
# REFERENCE ONLY (roadmap K4). The real frame parser is firmware (ESP32). This tiny module exists so the frame
# fixtures in fixtures/rs485_frames.json can be checked (CRC, layout) and so the device simulator can turn a frame
# into the backend event the ESP32 will send. The authoritative text is app/billiard/docs/controller_protocol.md.
import struct

START = 0xAA
MAX_PAYLOAD = 32

# Slave (STM32 table unit) -> master (ESP32). Payload byte 0 is always the frame counter FC (wraps 0..255).
CMD_BUTTON, CMD_SCORE, CMD_SESSION_START, CMD_SESSION_STOP, CMD_GAME_START, CMD_GAME_END = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06
CMD_NEW_GAME, CMD_TIME_EXTEND, CMD_TABLE_STATUS, CMD_ERROR, CMD_HEARTBEAT, CMD_SCORE_RESET = 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C
# Master -> slave
CMD_POLL, CMD_ACK, CMD_DISPLAY = 0x10, 0x11, 0x12

SLAVE_COMMANDS = {
    CMD_BUTTON: "button_press", CMD_SCORE: "score_change", CMD_SESSION_START: "session_start",
    CMD_SESSION_STOP: "session_stop", CMD_GAME_START: "game_start", CMD_GAME_END: "game_end",
    CMD_NEW_GAME: "new_game", CMD_TIME_EXTEND: "time_extend", CMD_TABLE_STATUS: "table_status",
    CMD_ERROR: "device_error", CMD_HEARTBEAT: "heartbeat", CMD_SCORE_RESET: "score_reset",
}
BUTTON_CODES = {1: "score_a_up", 2: "score_a_down", 3: "score_b_up", 4: "score_b_down", 5: "reset_score", 6: "new_game", 7: "end_game"}
STATUS_CODES = {1: "reserved", 2: "maintenance", 3: "available"}


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def encode(addr: int, cmd: int, payload: bytes = b"") -> bytes:
    if not (0 <= addr <= 0xFF and 0 <= cmd <= 0xFF) or len(payload) > MAX_PAYLOAD:
        raise ValueError("address, command or payload out of range")
    body = bytes([addr, cmd, len(payload)]) + payload
    return bytes([START]) + body + struct.pack("<H", crc16_modbus(body))   # CRC little-endian, as Modbus


def decode(frame: bytes) -> tuple[int, int, bytes]:
    if len(frame) < 6 or frame[0] != START:
        raise ValueError("not a frame")
    addr, cmd, length = frame[1], frame[2], frame[3]
    if length > MAX_PAYLOAD or len(frame) != 4 + length + 2:
        raise ValueError("bad length")
    if struct.unpack("<H", frame[-2:])[0] != crc16_modbus(frame[1:-2]):
        raise ValueError("bad crc")
    return addr, cmd, frame[4:-2]


def _u16(b: bytes, at: int = 0) -> int:
    return struct.unpack(">H", b[at:at + 2])[0]


def frame_to_event(frame: bytes, addr_to_table: dict[int, int]) -> dict:
    """What the ESP32 derives from one frame: event name, table_id and `data`. It then ADDS event_id,
    device_seq, timestamp, clock_synced, local_session_id / local_game_id (and expected_version for
    table_status). Raises ValueError for anything that is not a valid slave frame."""
    addr, cmd, p = decode(frame)
    name = SLAVE_COMMANDS.get(cmd)
    if name is None or len(p) < 1:
        raise ValueError("unknown command")
    if addr not in addr_to_table:
        raise ValueError("unknown table address")
    try:
        return _translate(cmd, name, addr_to_table[addr], p)
    except (KeyError, IndexError, struct.error):
        raise ValueError("payload does not match the command layout")


def _translate(cmd: int, name: str, table_id: int, p: bytes) -> dict:
    body = p[1:]                                   # p[0] is the frame counter
    data: dict = {}
    if cmd == CMD_BUTTON:
        data = {"action": BUTTON_CODES[body[0]]}
    elif cmd == CMD_SCORE:
        data = {"score_a": _u16(body, 0), "score_b": _u16(body, 2)}
    elif cmd == CMD_SESSION_START:
        package = _u16(body, 0) if len(body) >= 2 else 0
        data = {"package_id": package} if package else {}
    elif cmd in (CMD_SESSION_STOP, CMD_GAME_END, CMD_NEW_GAME):
        data = {"score_a": _u16(body, 0), "score_b": _u16(body, 2)} if len(body) >= 4 else {}
    elif cmd == CMD_TIME_EXTEND:
        data = {"minutes": _u16(body, 0)}
    elif cmd == CMD_TABLE_STATUS:
        data = {"status": STATUS_CODES[body[0]]}
    elif cmd == CMD_ERROR:
        data = {"code": f"E{_u16(body, 0):04d}"}
    elif cmd == CMD_HEARTBEAT:
        data = {"firmware_version": f"{body[0]}.{body[1]}.{body[2]}"}
    return {"event": name, "table_id": table_id, "frame_counter": p[0], "data": data}
