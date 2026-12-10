# app/tests/test_session_list.py
# GET /sessions: manager list of sessions by payment state (unpaid / pending / paid), paged, club-scoped.
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.tests._billiard_fixtures import *  # noqa: F401,F403
from app.billiard.models import PaymentState, SessionStatus
from app.billiard.models.session import BILLING_REVIEW_REQUIRED
from app.billiard.routes.session_router import router
from app.billiard.services.session_service import session_service
from app.billiard.services.table_service import table_service
from app.database import Base, get_db
from app.user.utils.token import get_current_user


def _completed(db, user, table, state=PaymentState.UNPAID, ended=None, method=None):
    """A stopped session in the given payment state (the state is the mirror the list reads)."""
    s = table_service.start_session(db, table.id, user)
    s = session_service.stop_session(db, s.id, user)
    s.payment_state = state
    s.payment_method = method
    if ended is not None:
        s.end_time = ended
    db.flush()
    return s


def _list(db, user, **kw):
    return session_service.list_sessions(db, user, **kw)


# ---------------------------------------------------------------- service

def test_filters_by_payment_state(db):
    user = make_user(db)
    t = make_table(db)
    unpaid = _completed(db, user, t)
    pending = _completed(db, user, t, PaymentState.PENDING, method="bank_transfer")
    paid = _completed(db, user, t, PaymentState.PAID, method="cash")
    db.commit()
    assert [s.id for s in _list(db, user, payment_state=PaymentState.UNPAID)[0]] == [unpaid.id]
    assert [s.id for s in _list(db, user, payment_state=PaymentState.PENDING)[0]] == [pending.id]
    assert [s.id for s in _list(db, user, payment_state=PaymentState.PAID)[0]] == [paid.id]
    rows, total = _list(db, user)
    assert total == 3 and {s.id for s in rows} == {unpaid.id, pending.id, paid.id}


def test_default_status_is_completed_and_others_are_opt_in(db):
    user = make_user(db)
    done = _completed(db, make_user(db, name="u2"), make_table(db, name="T1"))
    running = table_service.start_session(db, make_table(db, name="T2").id, user)
    cancelled = table_service.start_session(db, make_table(db, name="T3").id, user)
    session_service.cancel_session(db, cancelled.id, "opened by mistake", user)
    db.commit()
    assert [s.id for s in _list(db, user)[0]] == [done.id]
    assert [s.id for s in _list(db, user, status=SessionStatus.ACTIVE)[0]] == [running.id]
    assert [s.id for s in _list(db, user, status=SessionStatus.CANCELLED)[0]] == [cancelled.id]


def test_filter_by_table(db):
    user = make_user(db)
    t1, t2 = make_table(db, name="T1"), make_table(db, name="T2")
    a = _completed(db, user, t1)
    _completed(db, user, t2)
    db.commit()
    rows, total = _list(db, user, table_id=t1.id)
    assert total == 1 and rows[0].id == a.id


def test_date_range_uses_end_time_start_included_end_excluded(db):
    user = make_user(db)
    t = make_table(db)
    base = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    early = _completed(db, user, t, ended=base - timedelta(hours=1))
    edge = _completed(db, user, t, ended=base)
    late = _completed(db, user, t, ended=base + timedelta(hours=1))
    db.commit()
    ids = lambda **kw: {s.id for s in _list(db, user, **kw)[0]}
    assert ids(start_date=base) == {edge.id, late.id}                  # start included
    assert ids(end_date=base) == {early.id}                            # end not included
    assert ids(start_date=base, end_date=base + timedelta(hours=1)) == {edge.id}


def test_newest_end_time_first_and_paging_keeps_total(db):
    user = make_user(db)
    t = make_table(db)
    base = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    made = [_completed(db, user, t, ended=base + timedelta(minutes=i)) for i in range(5)]
    db.commit()
    newest_first = [s.id for s in reversed(made)]
    page1, total = _list(db, user, limit=2, offset=0)
    page2, _ = _list(db, user, limit=2, offset=2)
    page3, _ = _list(db, user, limit=2, offset=4)
    assert total == 5
    assert [s.id for s in page1 + page2 + page3] == newest_first       # no repeat, no gap


def test_same_end_time_pages_without_repeats(db):
    user = make_user(db)
    t = make_table(db)
    same = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
    made = [_completed(db, user, t, ended=same) for _ in range(4)]
    db.commit()
    seen = [s.id for off in (0, 2) for s in _list(db, user, limit=2, offset=off)[0]]
    assert sorted(seen) == sorted(s.id for s in made)


def test_tenant_scope_and_super_admin(db):
    mine, other = make_user(db, "c1", "a"), make_user(db, "c2", "b")
    s1 = _completed(db, mine, make_table(db, "c1", "T1"))
    s2 = _completed(db, other, make_table(db, "c2", "T2"))
    db.commit()
    assert [s.id for s in _list(db, mine)[0]] == [s1.id]
    assert [s.id for s in _list(db, other)[0]] == [s2.id]
    mine.is_super_admin = lambda: True
    assert {s.id for s in _list(db, mine)[0]} == {s1.id, s2.id}


def test_table_name_does_not_cost_a_query_per_row(db):
    user = make_user(db)
    for i in range(6):
        _completed(db, user, make_table(db, name=f"T{i}"))
    db.commit()
    db.expire_all()
    user.is_super_admin(), user.client_id          # reload the user first: only look at the list's own queries
    sql = []
    engine = db.get_bind()
    listener = lambda conn, cur, stmt, *a: sql.append(stmt)
    event.listen(engine, "before_cursor_execute", listener)
    try:
        rows, _ = _list(db, user)
        names = [s.table.name for s in rows]
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    assert len(names) == 6
    # a lazy load of s.table would be "SELECT ... FROM billiard_tables WHERE billiard_tables.id = ?", once per row
    lazy = [q for q in sql if "FROM billiard_tables" in q and "WHERE billiard_tables.id" in q]
    assert lazy == []


# ---------------------------------------------------------------- HTTP

def _http_user(role="manager", client_id="c1"):
    return SimpleNamespace(
        id=1, client_id=client_id, username="boss",
        is_super_admin=lambda: False, is_admin=lambda: role == "admin", has_role=lambda r: r == role,
    )


@pytest.fixture()
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    seed = Session()
    user = make_user(seed)
    t = make_table(seed, name="Table 1")
    other_club = make_user(seed, "c2", "b")
    unpaid = _completed(seed, user, t)
    paid = _completed(seed, user, t, PaymentState.PAID, method="cash")
    flagged = _completed(seed, user, t)
    flagged.billing_review_state = BILLING_REVIEW_REQUIRED
    foreign = _completed(seed, other_club, make_table(seed, "c2", "Other"))
    seed.commit()
    ids = SimpleNamespace(unpaid=unpaid.id, paid=paid.id, flagged=flagged.id, foreign=foreign.id)
    seed.close()

    app = FastAPI()
    app.include_router(router)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    holder = {"u": _http_user()}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: holder["u"]
    c = TestClient(app)
    c.ids, c.holder = ids, holder
    return c


def test_http_unpaid_list_shape(client):
    r = client.get("/sessions", params={"payment_state": "unpaid"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2 and len(body["results"]) == 2
    row = next(x for x in body["results"] if x["session_id"] == client.ids.unpaid)
    assert set(row) == {
        "session_id", "table_id", "table_name", "status", "payment_state", "payment_method",
        "end_time", "grand_total", "needs_billing_review",
    }
    assert row["table_name"] == "Table 1" and row["status"] == "completed"
    assert row["payment_state"] == "unpaid" and row["payment_method"] is None
    assert isinstance(row["grand_total"], str)              # Decimal is sent as a string
    assert row["needs_billing_review"] is False
    flagged = next(x for x in body["results"] if x["session_id"] == client.ids.flagged)
    assert flagged["needs_billing_review"] is True


def test_http_other_club_never_listed(client):
    ids = {x["session_id"] for x in client.get("/sessions").json()["results"]}
    assert client.ids.foreign not in ids and client.ids.unpaid in ids


def test_http_paging_and_limits(client):
    r = client.get("/sessions", params={"limit": 1, "offset": 1})
    assert r.status_code == 200
    assert len(r.json()["results"]) == 1 and r.json()["total"] == 3
    assert client.get("/sessions", params={"limit": 0}).status_code == 422
    assert client.get("/sessions", params={"limit": 201}).status_code == 422
    assert client.get("/sessions", params={"offset": -1}).status_code == 422


def test_http_bad_values_are_422(client):
    assert client.get("/sessions", params={"payment_state": "foo"}).status_code == 422
    assert client.get("/sessions", params={"status": "foo"}).status_code == 422
    assert client.get("/sessions", params={"start_date": "not-a-date"}).status_code == 422


def test_http_staff_gets_403_and_route_is_not_shadowed(client):
    client.holder["u"] = _http_user("staff")
    assert client.get("/sessions").status_code == 403
    client.holder["u"] = _http_user("manager")
    assert client.get("/sessions/billing-review").status_code in (200, 403)   # still its own route
    assert client.get(f"/sessions/{client.ids.unpaid}").status_code == 200    # /{id} still works


def test_http_admin_allowed(client):
    client.holder["u"] = _http_user("admin")
    assert client.get("/sessions").status_code == 200
