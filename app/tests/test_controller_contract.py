# app/tests/test_controller_contract.py
# Roadmap K3/K4: the contract between the ESP32 controller and the backend, as data the firmware team can reuse.
#   fixtures/controller_events.json  one scenario per behaviour: accepted, duplicate, rejected, conflict, ordering
#   fixtures/rs485_frames.json       STM32 -> ESP32 frames and the event each one becomes
# plus the simulated offline day (app/tests/device_simulator.py) compared with the POS path.
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.billiard.models import (
    BilliardDevice, BilliardTable, DeviceEventType, GameStatus, SessionStatus, TableGame, TableSession, TableStatus,
)
from app.billiard.schemas.event import DeviceEventIn
from app.billiard.services import session_lifecycle, table_lifecycle
from app.billiard.services.game_service import game_service
from app.billiard.services.table_service import table_service
from pydantic import ValidationError
from app.billiard.services.device_auth import hash_api_key
from app.billiard.services.device_service import device_service
from app.billiard.services.event_service import event_service
from app.tests import rs485_reference as rs485
from app.tests._billiard_fixtures import db, make_table, make_user  # noqa: F401  (db is a fixture)
from app.tests.device_simulator import DeviceSimulator

FIXTURES = Path(__file__).parent / "fixtures"
DOCS = Path(__file__).resolve().parents[1] / "billiard" / "docs"
FRAMES = json.loads((FIXTURES / "rs485_frames.json").read_text())


@pytest.fixture()
def world(db):
    user = make_user(db, client_id="c1", name="u1")
    table = make_table(db, client_id="c1", name="T1", rate="60000")
    device = BilliardDevice(client_id="c1", device_id="DEV1", name="ctrl", api_key_hash=hash_api_key("secret"))
    db.add(device)
    db.commit()
    assert table.id == 1                       # the fixtures say table_id 1
    return type("World", (), {"db": db, "user": user, "table": table, "device": device})


def send_to(world):
    def send(batch):
        events = [DeviceEventIn(**e) for e in batch["events"]]
        return event_service.ingest(world.db, world.device, events).model_dump()
    return send


def state_of(world):
    return device_service.build_state(world.db, world.device).model_dump(mode="json")


def replay_frames(world, frames=None, start=None):
    """The ESP32 model: every frame becomes an event; a table_status first reads GET /controller/state for the
    table version (the stale-protection field). Returns (simulator, [every sync result])."""
    start = start or datetime.now(timezone.utc) - timedelta(hours=2)
    sim, send, results = DeviceSimulator(addr_to_table={1: 1}), send_to(world), []
    for i, f in enumerate(frames or FRAMES["frames"]):
        if f["event"] == "table_status":
            results.append(sim.sync(send))
            sim.adopt_state(state_of(world))
        sim.apply_frame(bytes.fromhex(f["frame_hex"]), start + timedelta(seconds=i * 30))
    results.append(sim.sync(send))
    return sim, results


CONTRACT = json.loads((FIXTURES / "controller_events.json").read_text())


# ── scenario setup and post-checks ───────────────────────────────────────
def setup(world, name):
    db, user, table = world.db, world.user, world.table
    if name in ("session", "game", "timed"):
        session = table_service.start_session(db, table.id, user, planned_minutes=60 if name == "timed" else None)
        world.initial_ends_at = session.ends_at
        if name == "game":
            game_service.start_game(db, session.id, user)
    elif name == "reserved_by_pos":
        table_lifecycle.mark_reserved(table)
        assert table.status_version == 1       # the fixtures say the device last saw version 0
    elif name == "maintenance":
        table_lifecycle.mark_maintenance(table)
    elif name != "none":
        raise AssertionError(f"unknown setup {name}")
    db.commit()


def _session(w):
    return w.db.query(TableSession).order_by(TableSession.id.desc()).first()


def _games(w):
    return w.db.query(TableGame).order_by(TableGame.id).all()


def _scores(w):
    g = _games(w)[-1]
    return g.player_a_score, g.player_b_score


CHECKS = {
    "session_active": lambda w: _session(w).status == SessionStatus.ACTIVE,
    "session_completed": lambda w: _session(w).status == SessionStatus.COMPLETED,
    "score_3_2": lambda w: _scores(w) == (3, 2),
    "score_0_0": lambda w: _scores(w) == (0, 0),
    "score_1_0": lambda w: _scores(w) == (1, 0),
    "score_4_4": lambda w: _scores(w) == (4, 4),
    "game_completed_9_4": lambda w: (_games(w)[-1].status, _scores(w)) == (GameStatus.COMPLETED, (9, 4)),
    "two_games": lambda w: [g.status for g in _games(w)] == [GameStatus.COMPLETED, GameStatus.ACTIVE],
    "ends_at_moved": lambda w: abs((_session(w).ends_at.replace(tzinfo=None) - w.initial_ends_at.replace(tzinfo=None)).total_seconds() - 1800) < 5,
    "table_reserved": lambda w: w.db.get(BilliardTable, 1).status == TableStatus.RESERVED,
    "table_still_reserved": lambda w: w.db.get(BilliardTable, 1).status == TableStatus.RESERVED,
    "device_error_stored": lambda w: w.db.get(BilliardDevice, w.device.id).last_error == "E0042: bus timeout",
    "session_flagged": lambda w: _session(w).billing_review_state not in (None, "none") and _session(w).status == SessionStatus.ACTIVE,
}


def _with_times(raw):
    ev = dict(raw)
    offset = ev.pop("timestamp_offset_seconds", None)
    if offset is not None:
        ev["timestamp"] = (datetime.now(timezone.utc) + timedelta(seconds=offset)).isoformat()
    return ev


@pytest.mark.parametrize("scenario", CONTRACT["scenarios"], ids=lambda s: s["name"])
def test_contract_scenario(world, scenario):
    setup(world, scenario["setup"])
    send = send_to(world)
    for n, step in enumerate(scenario["steps"], 1):
        result = send({"events": [_with_times(e) for e in step["events"]]})
        want = step["expect"]
        got_rejected = {r["event_id"]: r["error"] for r in result["rejected"]}
        assert sorted(result["accepted"]) == sorted(want["accepted"]), (n, result)
        assert sorted(result["duplicates"]) == sorted(want["duplicates"]), (n, result)
        assert sorted(r["event_id"] for r in result["conflicts"]) == sorted(want["conflicts"]), (n, result)
        assert sorted(got_rejected) == sorted(want["rejected"]), (n, result)
        for event_id, fragment in want["rejected"].items():
            assert fragment.lower() in got_rejected[event_id].lower(), (event_id, got_rejected[event_id])
        assert result["server_state_version"] == want["server_state_version"], (n, result)
    if scenario.get("check"):
        assert CHECKS[scenario["check"]](world), scenario["check"]


def test_every_documented_event_has_a_fixture():
    accepted = {e["event"] for s in CONTRACT["scenarios"] if s["name"].endswith("_accepted")
                for step in s["steps"] if step["expect"]["accepted"] for e in step["events"]}
    assert accepted >= {t.value for t in DeviceEventType}, {t.value for t in DeviceEventType} - accepted


def test_fixtures_validate_against_DeviceEventIn():
    for s in CONTRACT["scenarios"]:
        for step in s["steps"]:
            for e in step["events"]:
                DeviceEventIn(**_with_times(e))
    for bad in CONTRACT["schema_invalid"]:
        with pytest.raises(ValidationError):
            DeviceEventIn(**bad["event"])


def test_every_scenario_has_a_unique_name_and_every_check_exists():
    names = [s["name"] for s in CONTRACT["scenarios"]]
    assert len(names) == len(set(names))
    assert {s["setup"] for s in CONTRACT["scenarios"]} <= set(CONTRACT["setups"])
    assert {s["check"] for s in CONTRACT["scenarios"] if s.get("check")} <= set(CHECKS)


# ── RS485 frames (K4) ────────────────────────────────────────────────────
def test_every_documented_frame_maps_to_a_supported_event():
    assert FRAMES["frames"], "no frames"
    for f in FRAMES["frames"]:
        frame = bytes.fromhex(f["frame_hex"])
        addr, cmd, payload = rs485.decode(frame)                    # valid start byte, length and CRC
        assert (addr, cmd, payload[0]) == (f["addr"], f["cmd"], f["frame_counter"]), f["name"]
        assert rs485.encode(addr, cmd, payload) == frame, f["name"]
        assert f["event"] in {t.value for t in DeviceEventType}, f["name"]
        translated = rs485.frame_to_event(frame, {int(k): v for k, v in FRAMES["addr_to_table"].items()})
        assert (translated["event"], translated["table_id"], translated["data"]) == (f["event"], f["table_id"], f["data"]), f["name"]
        DeviceEventIn(event_id="x", event=f["event"], device_seq=1, table_id=f["table_id"], data=f["data"])


def test_frames_cover_every_event_type_button_action_and_table_status():
    from app.billiard.services.event_service import BUTTON_ACTIONS, _TABLE_STATUS_CHANGES
    frames = FRAMES["frames"]
    assert {f["event"] for f in frames} == {t.value for t in DeviceEventType}
    pressed = {f["data"]["action"] for f in frames if f["event"] == "button_press"}
    assert pressed == set(BUTTON_ACTIONS) == set(rs485.BUTTON_CODES.values())
    assert {f["data"]["status"] for f in frames if f["event"] == "table_status"} == set(_TABLE_STATUS_CHANGES) == set(rs485.STATUS_CODES.values())


def test_invalid_frames_are_dropped_by_the_parser():
    for bad in FRAMES["invalid_frames"]:
        with pytest.raises(ValueError):
            rs485.frame_to_event(bytes.fromhex(bad["frame_hex"]), {1: 1})


def test_crc16_modbus_reference_value():
    assert rs485.crc16_modbus(b"123456789") == 0x4B37             # the standard check value


def test_the_whole_frame_scenario_is_accepted_by_the_backend(world):
    sim, results = replay_frames(world)
    total = len(FRAMES["frames"])
    assert sum(len(r["accepted"]) for r in results) == total
    assert not any(r["rejected"] or r["conflicts"] or r["duplicates"] for r in results)
    assert results[-1]["server_state_version"] == total and sim.queue == []
    session = world.db.query(TableSession).one()
    assert session.status == SessionStatus.COMPLETED
    assert [(g.status, g.player_a_score, g.player_b_score) for g in _games(world)] == [
        (GameStatus.COMPLETED, 5, 4), (GameStatus.COMPLETED, 7, 3), (GameStatus.COMPLETED, 0, 0), (GameStatus.COMPLETED, 2, 1)]
    assert world.db.get(BilliardTable, 1).status == TableStatus.AVAILABLE
    assert world.db.get(BilliardDevice, world.device.id).last_error == "E0042"
    assert world.db.get(BilliardDevice, world.device.id).firmware_version == "1.2.3"


# ── the protocol document says what the fixtures say ─────────────────────
def test_the_protocol_document_names_every_event_command_and_button():
    text = (DOCS / "controller_protocol.md").read_text()
    for event in DeviceEventType:
        assert f"`{event.value}`" in text, event.value
    for cmd in (*rs485.SLAVE_COMMANDS, rs485.CMD_POLL, rs485.CMD_ACK, rs485.CMD_DISPLAY):
        assert f"0x{cmd:02X}" in text, hex(cmd)
    for action in rs485.BUTTON_CODES.values():
        assert f"`{action}`" in text, action
    assert "CRC-16/MODBUS" in text and "0xAA" in text
    import re
    frames = re.findall(r"`(aa(?: [0-9a-f]{2})+)`", text)
    assert len(frames) >= 2
    for hex_text in frames:                       # every example frame in the document is a valid frame
        rs485.decode(bytes.fromhex(hex_text))
    assert (DOCS / "hardware_spec.md").exists()


# ── simulated offline day ────────────────────────────────────────────────
def test_simulated_offline_day_replays_to_same_totals_as_pos_path(world):
    db = world.db
    other = make_table(db, client_id="c1", name="T2", rate="60000")
    db.commit()
    t0 = (datetime.now(timezone.utc) - timedelta(hours=5)).replace(microsecond=0)
    t1 = t0 + timedelta(minutes=90)

    sim = DeviceSimulator(addr_to_table={1: 1})                    # the club was offline: everything is queued
    sim.heartbeat(1, t0, "1.0.0")
    sim.session_start(1, t0)
    sim.game_start(1, t0 + timedelta(minutes=1))
    sim.score(1, t0 + timedelta(minutes=10), 2, 1)
    sim.game_end(1, t0 + timedelta(minutes=40), (9, 7))
    sim.session_stop(1, t1)
    result = sim.sync(send_to(world))
    assert len(result["accepted"]) == 6 and not (result["rejected"] or result["conflicts"])

    pos = session_lifecycle.open_session(db, other, world.user.id, at=t0)          # the same day through the POS
    session_lifecycle.finalize_stop(db, pos, other, world.user.id, at=t1)
    db.commit()

    device_session = db.query(TableSession).filter(TableSession.table_id == 1).one()
    assert (device_session.duration_minutes, device_session.total_table_fee, device_session.grand_total) == \
           (pos.duration_minutes, pos.total_table_fee, pos.grand_total) == (90, D("90000.00"), D("90000.00"))
    assert device_session.start_time.replace(tzinfo=None) == pos.start_time.replace(tzinfo=None) == t0.replace(tzinfo=None)


def _day(sim, t0):
    sim.session_start(1, t0)
    sim.game_start(1, t0)
    sim.score(1, t0 + timedelta(minutes=5), 1, 0)
    sim.score(1, t0 + timedelta(minutes=10), 2, 0)
    sim.score(1, t0 + timedelta(minutes=15), 3, 1)
    sim.session_stop(1, t0 + timedelta(minutes=60))


def _lost_response(world, sim, first=3):
    """The server applied the first events but the response never reached the device."""
    batch = [DeviceEventIn(**e) for e in sim.queue[:first]]
    assert event_service.ingest(world.db, world.device, batch).server_state_version == first


def test_replay_after_reboot_resumes_from_server_state_version(world):
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    sim = DeviceSimulator()
    _day(sim, t0)
    _lost_response(world, sim)
    sim = DeviceSimulator.restore(sim.persist())                   # reboot: seq and queue are flash, RAM is gone
    assert [e["device_seq"] for e in sim.queue] == [1, 2, 3, 4, 5, 6] and sim.server_state_version == 0
    sim.adopt_state(state_of(world))                               # GET /controller/state
    assert [e["device_seq"] for e in sim.queue] == [4, 5, 6]       # only what the server has not confirmed
    result = sim.sync(send_to(world))
    assert len(result["accepted"]) == 3 and result["duplicates"] == [] and result["server_state_version"] == 6
    assert sim.queue == []
    session = world.db.query(TableSession).one()
    assert (session.status, session.total_table_fee) == (SessionStatus.COMPLETED, D("60000.00"))
    assert _scores(world) == (3, 1)


def test_replay_after_reboot_without_reading_state_is_idempotent(world):
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    sim = DeviceSimulator()
    _day(sim, t0)
    _lost_response(world, sim)
    sim = DeviceSimulator.restore(sim.persist())
    result = sim.sync(send_to(world))                              # resends all six
    assert len(result["duplicates"]) == 3 and len(result["accepted"]) == 3 and result["server_state_version"] == 6
    assert world.db.query(TableSession).count() == 1 and world.db.query(TableGame).count() == 1
    assert world.db.query(TableSession).one().total_table_fee == D("60000.00")


def test_seq_and_local_ids_keep_counting_after_a_reboot():
    sim = DeviceSimulator()
    now = datetime.now(timezone.utc)
    sim.session_start(1, now)
    sim = DeviceSimulator.restore(sim.persist())
    sim.session_stop(1, now)
    sim.session_start(1, now)
    assert [e["device_seq"] for e in sim.queue] == [1, 2, 3]
    assert [e.get("local_session_id") for e in sim.queue if e["event"] == "session_start"] == ["LOCAL-S-1", "LOCAL-S-2"]
    assert len({e["event_id"] for e in sim.queue}) == 3
