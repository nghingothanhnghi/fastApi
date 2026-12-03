# app/tests/test_bulk_stop.py
# Stop several running tables at once with ONE shared stop time (POST /sessions/bulk-stop).
# Each session is stopped exactly like a single stop; partial results are reported per session.
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.tests._billiard_fixtures import *  # noqa: F401,F403
from app.billiard.models import BilliardTable, GameStatus, SessionStatus, TableGame, TableSession, TableStatus
from app.billiard.routes.session_router import router
from app.billiard.services import realtime, session_lifecycle
from app.billiard.services.game_service import game_service
from app.billiard.services.session_service import session_service
from app.billiard.services.table_service import table_service
from app.database import Base, get_db
from app.user.utils.token import get_current_user


def open_at(db, user, name, minutes_ago, seconds_extra=30, client_id="c1", rate="60000"):
    """A running session that started `minutes_ago` minutes (and 30 s) ago on its own table."""
    table = make_table(db, client_id=client_id, name=name, rate=rate)
    start = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago, seconds=seconds_extra)
    session = session_lifecycle.open_session(db, table, user.id, at=start)
    db.commit()
    return table, session


def by_id(result):
    return {r["session_id"]: r for r in result}


# ---------------------------------------------------------------- one shared stop time

def test_every_stopped_session_gets_the_same_stop_time_from_the_server_clock(db):
    user = make_user(db)
    sessions = [open_at(db, user, f"T{i}", m)[1] for i, m in enumerate((10, 25, 70))]
    stopped_at, result = session_service.bulk_stop(db, [s.id for s in sessions], user)
    db.commit()
    for s in sessions:
        db.refresh(s)
        assert s.status == SessionStatus.COMPLETED
        assert s.end_time.replace(tzinfo=None) == stopped_at.replace(tzinfo=None)
        assert s.end_time_source == "server"
        assert s.stopped_by_id == user.id
    assert [r["status"] for r in result] == ["stopped"] * 3


def test_bulk_stop_bills_exactly_like_a_single_stop(db):
    user = make_user(db)
    _, one = open_at(db, user, "A", 45)
    _, two = open_at(db, user, "B", 45)
    session_service.stop_session(db, one.id, user)
    session_service.bulk_stop(db, [two.id], user)
    db.commit()
    db.refresh(one), db.refresh(two)
    assert (two.duration_minutes, two.total_table_fee, two.grand_total) == \
           (one.duration_minutes, one.total_table_fee, one.grand_total) == (46, D("46000.00"), D("46000.00"))


def test_tables_are_freed_games_closed_and_discounts_kept(db):
    user = make_user(db)
    table, s = open_at(db, user, "A", 60)
    game = game_service.start_game(db, s.id, user)
    session_lifecycle.apply_discount(s, percent=D("10"), reason="regular", by_id=user.id)
    db.commit()
    session_service.bulk_stop(db, [s.id], user)
    db.commit()
    db.refresh(table), db.refresh(s), db.refresh(game)
    assert table.status == TableStatus.AVAILABLE
    assert game.status == GameStatus.COMPLETED
    assert s.total_table_fee == D("61000.00") and s.discount == D("6100.00") and s.grand_total == D("54900.00")


def test_a_package_session_is_billed_like_a_single_stop(db):
    from app.tests.test_package_sessions import make_package
    user = make_user(db)
    package = make_package(db, client_id="c1", name="1h", minutes=60, price="80000")
    started = datetime.now(timezone.utc) - timedelta(minutes=90, seconds=30)
    pair = []
    for name in ("P1", "P2"):
        table = make_table(db, name=name, rate="60000")
        pair.append(session_lifecycle.open_session(db, table, user.id, at=started, package=package))
    db.commit()
    session_service.stop_session(db, pair[0].id, user)
    session_service.bulk_stop(db, [pair[1].id], user)
    db.commit()
    db.refresh(pair[0]), db.refresh(pair[1])
    # package 80,000 + 31 overtime minutes at 60,000/h = 31,000
    assert [(s.duration_minutes, s.total_table_fee) for s in pair] == [(91, D("111000.00"))] * 2


# ---------------------------------------------------------------- partial results

def test_partial_result_reports_each_session_and_changes_only_the_valid_ones(db):
    user = make_user(db)
    other_user = make_user(db, client_id="c2", name="u2")
    _, running = open_at(db, user, "A", 20)
    _, done = open_at(db, user, "B", 30)
    session_service.stop_session(db, done.id, user)
    _, cancelled = open_at(db, user, "C", 5)
    session_service.cancel_session(db, cancelled.id, "mistake", user)
    foreign_table, foreign = open_at(db, other_user, "X", 15, client_id="c2")
    db.commit()

    ids = [running.id, 99999, done.id, cancelled.id, foreign.id]
    _, result = session_service.bulk_stop(db, ids, user)
    db.commit()
    got = by_id(result)
    assert [r["session_id"] for r in result] == ids                      # request order
    assert got[running.id]["status"] == "stopped"
    assert got[done.id]["status"] == "already_stopped" and got[done.id]["session"].status == SessionStatus.COMPLETED
    assert (got[99999]["status"], got[99999]["error_status"]) == ("failed", 404)
    assert (got[cancelled.id]["status"], got[cancelled.id]["error_status"]) == ("failed", 409)
    assert (got[foreign.id]["status"], got[foreign.id]["error_status"]) == ("failed", 404)   # another club: same as unknown
    assert got[foreign.id]["error"] == got[99999]["error"] == "Session not found"
    db.refresh(foreign), db.refresh(foreign_table)
    assert foreign.status == SessionStatus.ACTIVE and foreign_table.status == TableStatus.PLAYING   # untouched
    db.refresh(cancelled)
    assert cancelled.status == SessionStatus.CANCELLED and cancelled.grand_total == 0


def test_repeating_the_call_changes_nothing(db):
    user = make_user(db)
    sessions = [open_at(db, user, f"T{i}", 20 + i)[1] for i in range(3)]
    ids = [s.id for s in sessions]
    session_service.bulk_stop(db, ids, user)
    db.commit()
    before = {s.id: (s.end_time, s.total_table_fee, s.grand_total) for s in sessions}
    _, again = session_service.bulk_stop(db, ids, user)
    db.commit()
    assert [r["status"] for r in again] == ["already_stopped"] * 3
    for s in sessions:
        db.refresh(s)
        assert (s.end_time, s.total_table_fee, s.grand_total) == before[s.id]


def test_request_order_is_kept_when_ids_are_not_sorted(db):
    user = make_user(db)
    ids = [open_at(db, user, f"T{i}", 10)[1].id for i in range(3)]
    _, result = session_service.bulk_stop(db, [ids[2], ids[0], ids[1]], user)
    assert [r["session_id"] for r in result] == [ids[2], ids[0], ids[1]]


def test_an_unexpected_error_rolls_the_whole_request_back(db, monkeypatch):
    user = make_user(db)
    a = open_at(db, user, "A", 10)[1]
    b = open_at(db, user, "B", 10)[1]
    real = session_lifecycle.finalize_stop
    calls = []

    def boom(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return real(*args, **kwargs)
    monkeypatch.setattr(session_lifecycle, "finalize_stop", boom)
    with pytest.raises(RuntimeError):
        session_service.bulk_stop(db, [a.id, b.id], user)
    db.rollback()                                                # what the request does on an error
    db.refresh(a), db.refresh(b)
    assert a.status == b.status == SessionStatus.ACTIVE          # never half-written


# ---------------------------------------------------------------- realtime

class Recorder:
    def __init__(self):
        self.messages = []

    def active(self):
        return True

    def publish(self, client_id, message):
        self.messages.append((client_id, message))


def test_realtime_gets_one_session_changed_per_stopped_session_and_nothing_for_failures(db):
    rec = Recorder()
    previous = realtime.set_realtime(rec)
    try:
        user = make_user(db)
        ids = [open_at(db, user, f"T{i}", 10)[1].id for i in range(2)]
        rec.messages.clear()
        session_service.bulk_stop(db, ids + [99999], user)
        db.commit()
    finally:
        realtime.set_realtime(previous)
    kinds = sorted((m["type"], m.get("session_id", m.get("table_id"))) for _, m in rec.messages)
    assert [m["type"] for _, m in rec.messages].count("session.changed") == 2
    assert sorted(m["session_id"] for _, m in rec.messages if m["type"] == "session.changed") == sorted(ids)
    assert all(m.get("session_id") != 99999 for _, m in rec.messages), kinds
    assert [m["type"] for _, m in rec.messages].count("table.changed") == 2      # each table is free again


# ---------------------------------------------------------------- HTTP

def _http_user(role="staff", client_id="c1"):
    return SimpleNamespace(id=1, client_id=client_id, username="cashier",
                           is_super_admin=lambda: False, has_role=lambda r: r == role)


@pytest.fixture()
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    seed = Session()
    user = make_user(seed)
    sids = [open_at(seed, user, f"T{i}", 12 + i)[1].id for i in range(3)]
    seed.close()

    app = FastAPI()
    app.include_router(router)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: _http_user()
    c = TestClient(app)
    c.sids = sids
    return c


def test_http_bulk_stop_returns_counts_bills_and_the_shared_time(client):
    r = client.post("/sessions/bulk-stop", json={"session_ids": client.sids + [99999]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["stopped_count"], body["already_stopped_count"], body["failed_count"]) == (3, 0, 1)
    assert body["stopped_at"] is not None
    ok = [i for i in body["results"] if i["status"] == "stopped"]
    assert {i["bill"]["end_time"] for i in ok} == {ok[0]["bill"]["end_time"]}          # one shared stop time
    assert all(i["bill"]["status"] == "completed" and i["bill"]["table_segments"] is None for i in ok)
    failed = body["results"][-1]
    assert (failed["status"], failed["error_status"], failed["bill"]) == ("failed", 404, None)


def test_http_cashier_role_is_enough_like_a_single_stop(client):
    assert client.post("/sessions/bulk-stop", json={"session_ids": client.sids[:1]}).status_code == 200


def test_http_when_nothing_was_stopped_stopped_at_is_null(client):
    client.post("/sessions/bulk-stop", json={"session_ids": client.sids})
    r = client.post("/sessions/bulk-stop", json={"session_ids": client.sids})
    body = r.json()
    assert (body["stopped_count"], body["already_stopped_count"]) == (0, 3) and body["stopped_at"] is None


@pytest.mark.parametrize("payload", [
    {"session_ids": []},
    {"session_ids": [1, 1]},
    {"session_ids": [0]},
    {"session_ids": list(range(1, 22))},
    {},
])
def test_http_bad_requests_are_422(client, payload):
    assert client.post("/sessions/bulk-stop", json=payload).status_code == 422


def test_http_twenty_sessions_is_the_limit(client):
    assert client.post("/sessions/bulk-stop", json={"session_ids": list(range(1, 21))}).status_code == 200
