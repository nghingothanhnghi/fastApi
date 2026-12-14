# app/tests/test_password_reset.py
# Tests for the 3-step password reset. Self-contained: own in-memory SQLite, own FastAPI app (no main.py needed).
#
# Assumptions to check against the repo (adjust the imports/fields if they differ):
#   - app.database exposes Base and get_db; User has email, hashed_password, is_active (+ whatever else is NOT NULL)
#   - app.user.utils.security has hash_password / verify_password
#   - app.core.i18n has I18nMiddleware (see _make_app)
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401  (registers all models)
from app.database import Base, get_db
from app.user.models.password_reset import PasswordResetCode, PasswordResetToken
from app.user.models.user import User
from app.user.routes import password_reset_router as router_module
from app.user.services import password_reset_service as svc
from app.user.utils.security import hash_password, verify_password

EMAIL = "player@example.com"
OLD_PASSWORD = "OldPassw0rd!"
NEW_PASSWORD = "NewPassw0rd!"
HEADERS = {"Accept-Language": "en"}


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


def _required_values(db, table):
    """Values for every NOT NULL column that has no default (so a test row can be inserted without knowing
    the model). Foreign keys get a freshly created parent row."""
    values = {}
    for col in table.columns:
        if col.primary_key or col.nullable or col.default is not None or col.server_default is not None:
            continue
        if col.foreign_keys:
            values[col.name] = _make_parent_row(db, col)
            continue
        try:
            py = col.type.python_type
        except NotImplementedError:
            py = str
        if issubclass(py, bool):
            values[col.name] = False
        elif issubclass(py, str):
            values[col.name] = f"test-{col.name}"
        elif issubclass(py, int):
            values[col.name] = 1
        elif issubclass(py, float):
            values[col.name] = 0.0
        elif issubclass(py, datetime):
            values[col.name] = datetime.now(timezone.utc)
    return values


def _make_parent_row(db, column):
    """Insert a minimal row into the table that `column` points to and return its primary key."""
    table = next(iter(column.foreign_keys)).column.table
    result = db.execute(table.insert().values(**_required_values(db, table)))
    db.flush()
    return result.inserted_primary_key[0]


@pytest.fixture()
def user(db):
    values = _required_values(db, User.__table__)          # client_id, username, ... whatever is required
    values.update(email=EMAIL, hashed_password=hash_password(OLD_PASSWORD), is_active=True)
    u = User(**values)
    db.add(u)
    db.commit()
    return u


@pytest.fixture()
def mails(monkeypatch):
    """Captures (email, code) instead of sending mail."""
    sent = []
    monkeypatch.setattr(router_module, "send_reset_code_email", lambda email, code: sent.append((email, code)))
    return sent


@pytest.fixture()
def client(db, mails):
    app = FastAPI()
    app.include_router(router_module.router)
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app, headers=HEADERS)


@pytest.fixture(autouse=True)
def no_cooldown(monkeypatch):
    """Most tests request several codes; the cooldown/cap tests restore real values themselves."""
    monkeypatch.setattr(svc, "RESEND_COOLDOWN", timedelta(0))


# ---------------------------------------------------------------- helpers
def request_code(client, mails, email=EMAIL):
    r = client.post("/password/reset/request", json={"email": email})
    assert r.status_code == 200
    return r, (mails[-1][1] if mails else None)


def get_token(client, mails):
    _, code = request_code(client, mails)
    r = client.post("/password/reset/verify", json={"email": EMAIL, "code": code})
    assert r.status_code == 200, r.text
    return r.json()["reset_token"]


def wrong_code(code):
    return "000000" if code != "000000" else "111111"


# ---------------------------------------------------------------- happy path
def test_full_flow_changes_password(client, mails, db, user):
    token = get_token(client, mails)
    r = client.post("/password/reset/confirm", json={"reset_token": token, "new_password": NEW_PASSWORD})
    assert r.status_code == 200
    db.refresh(user)
    assert verify_password(NEW_PASSWORD, user.hashed_password)
    assert not verify_password(OLD_PASSWORD, user.hashed_password)


def test_verify_response_shape(client, mails, user):
    _, code = request_code(client, mails)
    body = client.post("/password/reset/verify", json={"email": EMAIL, "code": code}).json()
    assert set(body) == {"msg", "reset_token", "token_type", "expires_in"}
    assert body["token_type"] == "reset" and 0 < body["expires_in"] <= 600


def test_email_is_case_insensitive(client, mails, user):
    r, code = request_code(client, mails, "  Player@Example.COM ")
    assert code is not None
    assert client.post("/password/reset/verify", json={"email": "PLAYER@example.com", "code": code}).status_code == 200


# ---------------------------------------------------------------- generic responses
def test_unknown_email_gets_same_response_and_no_mail(client, mails, user):
    known, _ = request_code(client, mails)
    mails.clear()
    unknown, code = request_code(client, mails, "nobody@example.com")
    assert unknown.status_code == known.status_code == 200
    assert unknown.json() == known.json()
    assert code is None and mails == []


def test_inactive_user_gets_no_code(client, mails, db, user):
    user.is_active = False
    db.commit()
    r, code = request_code(client, mails)
    assert r.status_code == 200 and code is None


def test_verify_unknown_email_same_error_as_wrong_code(client, mails, user):
    _, code = request_code(client, mails)
    a = client.post("/password/reset/verify", json={"email": "nobody@example.com", "code": "123456"})
    b = client.post("/password/reset/verify", json={"email": EMAIL, "code": wrong_code(code)})
    assert a.status_code == b.status_code == 400
    assert a.json() == b.json()


# ---------------------------------------------------------------- code storage and limits
def test_code_is_stored_hashed(client, mails, db, user):
    _, code = request_code(client, mails)
    row = db.scalar(select(PasswordResetCode))
    assert code not in {str(v) for v in vars(row).values() if not str(v).startswith("<")}
    assert row.code_hash and len(row.code_hash) == 64


def test_code_is_six_digits(client, mails, user):
    _, code = request_code(client, mails)
    assert len(code) == 6 and code.isdigit()


def test_attempt_limit_locks_the_code(client, mails, user):
    _, code = request_code(client, mails)
    for _ in range(svc.MAX_ATTEMPTS):
        assert client.post("/password/reset/verify", json={"email": EMAIL, "code": wrong_code(code)}).status_code == 400
    # the right code no longer works
    assert client.post("/password/reset/verify", json={"email": EMAIL, "code": code}).status_code == 400


def test_wrong_attempts_are_counted(client, mails, db, user):
    _, code = request_code(client, mails)
    client.post("/password/reset/verify", json={"email": EMAIL, "code": wrong_code(code)})
    assert db.scalar(select(PasswordResetCode.attempts)) == 1     # read the column, not a cached object


def test_expired_code_rejected(client, mails, db, user):
    _, code = request_code(client, mails)
    row = db.scalar(select(PasswordResetCode))
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    assert client.post("/password/reset/verify", json={"email": EMAIL, "code": code}).status_code == 400


def test_code_is_single_use(client, mails, user):
    _, code = request_code(client, mails)
    assert client.post("/password/reset/verify", json={"email": EMAIL, "code": code}).status_code == 200
    assert client.post("/password/reset/verify", json={"email": EMAIL, "code": code}).status_code == 400


def test_new_request_invalidates_old_code(client, mails, user):
    _, first = request_code(client, mails)
    _, second = request_code(client, mails)
    if first != second:
        assert client.post("/password/reset/verify", json={"email": EMAIL, "code": first}).status_code == 400
    assert client.post("/password/reset/verify", json={"email": EMAIL, "code": second}).status_code == 200


def test_malformed_code_is_422(client, user):
    for bad in ("12345", "1234567", "abcdef", ""):
        assert client.post("/password/reset/verify", json={"email": EMAIL, "code": bad}).status_code == 422


# ---------------------------------------------------------------- resend limits
def test_resend_cooldown(client, mails, monkeypatch, user):
    monkeypatch.setattr(svc, "RESEND_COOLDOWN", timedelta(seconds=60))
    request_code(client, mails)
    assert len(mails) == 1
    r, _ = request_code(client, mails)           # immediately again
    assert r.status_code == 200 and len(mails) == 1   # same answer, no second mail


def test_resend_allowed_after_cooldown(client, mails, db, monkeypatch, user):
    monkeypatch.setattr(svc, "RESEND_COOLDOWN", timedelta(seconds=60))
    request_code(client, mails)
    row = db.scalar(select(PasswordResetCode))
    row.created_at = datetime.now(timezone.utc) - timedelta(seconds=61)
    db.commit()
    request_code(client, mails)
    assert len(mails) == 2


def test_hourly_cap(client, mails, monkeypatch, user):
    monkeypatch.setattr(svc, "MAX_REQUESTS_PER_HOUR", 3)
    for _ in range(6):
        r, _ = request_code(client, mails)
        assert r.status_code == 200
    assert len(mails) == 3


# ---------------------------------------------------------------- token
def test_token_is_stored_hashed(client, mails, db, user):
    token = get_token(client, mails)
    row = db.scalar(select(PasswordResetToken))
    assert row.token_hash != token and len(row.token_hash) == 64
    assert token not in {str(v) for v in vars(row).values()}


def test_token_is_single_use(client, mails, user):
    token = get_token(client, mails)
    body = {"reset_token": token, "new_password": NEW_PASSWORD}
    assert client.post("/password/reset/confirm", json=body).status_code == 200
    assert client.post("/password/reset/confirm", json=body).status_code == 400


def test_expired_token_rejected(client, mails, db, user):
    token = get_token(client, mails)
    row = db.scalar(select(PasswordResetToken))
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    r = client.post("/password/reset/confirm", json={"reset_token": token, "new_password": NEW_PASSWORD})
    assert r.status_code == 400


def test_garbage_token_rejected(client, user):
    r = client.post("/password/reset/confirm", json={"reset_token": "x" * 43, "new_password": NEW_PASSWORD})
    assert r.status_code == 400


def test_new_verification_invalidates_previous_token(client, mails, user):
    old = get_token(client, mails)
    new = get_token(client, mails)
    assert client.post("/password/reset/confirm", json={"reset_token": old, "new_password": NEW_PASSWORD}).status_code == 400
    assert client.post("/password/reset/confirm", json={"reset_token": new, "new_password": NEW_PASSWORD}).status_code == 200


def test_confirm_kills_remaining_codes_and_tokens(client, mails, db, user):
    token = get_token(client, mails)
    request_code(client, mails)                  # a fresh, still-unused code
    client.post("/password/reset/confirm", json={"reset_token": token, "new_password": NEW_PASSWORD})
    assert db.scalars(select(PasswordResetCode).where(PasswordResetCode.consumed_at.is_(None))).first() is None
    assert db.scalars(select(PasswordResetToken).where(PasswordResetToken.consumed_at.is_(None))).first() is None


@pytest.mark.parametrize("password", ["short", "x" * 129, "é" * 40])   # too short, too long, > 72 bytes
def test_bad_password_is_422_and_keeps_token_usable(client, mails, password, user):
    token = get_token(client, mails)
    r = client.post("/password/reset/confirm", json={"reset_token": token, "new_password": password})
    assert r.status_code == 422
    assert client.post("/password/reset/confirm", json={"reset_token": token, "new_password": NEW_PASSWORD}).status_code == 200


# ---------------------------------------------------------------- old insecure flow is gone
def test_email_and_password_alone_cannot_reset(client, db, user):
    r = client.post("/password/reset/confirm", json={"email": EMAIL, "new_password": NEW_PASSWORD})
    assert r.status_code == 422
    # same for the original path: email + new_password has no proof, so it is refused
    assert client.post("/password/reset", json={"email": EMAIL, "new_password": NEW_PASSWORD}).status_code == 422
    db.refresh(user)
    assert verify_password(OLD_PASSWORD, user.hashed_password)


# ---------------------------------------------------------------- secrets never logged
def test_codes_and_tokens_are_never_logged(client, mails, user, caplog, capsys):
    caplog.set_level("DEBUG")
    _, code = request_code(client, mails)
    token = client.post("/password/reset/verify", json={"email": EMAIL, "code": code}).json()["reset_token"]
    client.post("/password/reset/confirm", json={"reset_token": token, "new_password": NEW_PASSWORD})
    out = capsys.readouterr()
    haystack = caplog.text + out.out + out.err
    assert code not in haystack and token not in haystack and NEW_PASSWORD not in haystack


# ---------------------------------------------------------------- cleanup job
def test_purge_expired_removes_only_old_rows(client, mails, db, user):
    now = datetime.now(timezone.utc)
    old, recent = now - timedelta(days=2), now - timedelta(hours=1)
    db.add_all([
        PasswordResetCode(email=EMAIL, code_hash="a" * 64, created_at=old, expires_at=old),
        PasswordResetCode(email=EMAIL, code_hash="b" * 64, created_at=recent, expires_at=recent),
        PasswordResetToken(user_id=user.id, email=EMAIL, token_hash="c" * 64, created_at=old, expires_at=old),
        PasswordResetToken(user_id=user.id, email=EMAIL, token_hash="d" * 64, created_at=recent, expires_at=recent),
    ])
    db.commit()
    assert svc.password_reset_service.purge_expired(db) == 2
    assert db.scalar(select(PasswordResetCode.code_hash)) == "b" * 64
    assert db.scalar(select(PasswordResetToken.token_hash)) == "d" * 64