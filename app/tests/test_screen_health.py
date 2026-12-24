# app/tests/test_screen_health.py
# Screen and scheduler-health access per tenant. Self-contained: in-memory SQLite, own FastAPI app, real tokens.
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

import app.init_db  # noqa: F401  (registers all models)
from app.android_system.models.device import Device
from app.android_system.routes import devices_router, tap_router
from app.database import Base, get_db
from app.health.routes import health_router
from app.screen.routes import screen_router
from app.screen.utils import access
from app.user.models.client import Client
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.utils import ws_auth
from app.user.utils.tenant import dump_modules
from app.user.utils.token import create_access_token
from app.utils import scheduler

MINE, THEIRS = "mock_device_001", "mock_device_002"


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(access, "SessionLocal", Session)
    monkeypatch.setattr(ws_auth, "SessionLocal", Session)
    session = Session()
    for cid, modules in (("a", ["android", "billiard"]), ("b", ["android"]), ("c", ["billiard"])):
        session.add(Client(id=cid, name=cid, is_active=True, modules=dump_modules(modules)))
        session.add(User(username=cid, email=f"{cid}@x.co", hashed_password="x", client_id=cid, is_active=True))
    root = User(username="root", email="r@x.co", hashed_password="x", client_id="p", is_active=True)
    role = Role(name="super_admin", display_name="Super Admin")
    session.add_all([root, role, Device(serial=MINE, client_id="a"), Device(serial=THEIRS, client_id="b")])
    session.flush()
    session.add(UserRole(user_id=root.id, role_id=role.id, assigned_by=root.id))
    admin = Role(name="admin", display_name="Admin")
    manager = Role(name="manager", display_name="Manager")
    staff = User(username="staff", email="s@x.co", hashed_password="x", client_id="a", is_active=True)
    session.add_all([admin, manager, staff])
    session.flush()
    for user in session.query(User).filter(User.username.in_(["a", "b", "c"])):
        session.add(UserRole(user_id=user.id, role_id=admin.id, assigned_by=root.id))
    session.add(UserRole(user_id=staff.id, role_id=manager.id, assigned_by=root.id))
    session.commit()
    yield session
    session.close()


@pytest.fixture()
def client(db):
    api = FastAPI()
    api.include_router(health_router)
    api.include_router(screen_router)
    api.include_router(devices_router.router, prefix="/devices")
    api.include_router(tap_router.router, prefix="/tap")
    api.dependency_overrides[get_db] = lambda: db
    return TestClient(api)


def bearer(username):
    return {"Authorization": f"Bearer {create_access_token({'sub': username})}"}


def stream_url(username, serial):
    return f"/screen/stream/{serial}?token={create_access_token({'sub': username})}"


def test_health_is_public_but_the_rest_is_not(client):
    assert client.get("/health").status_code == 200
    for path in ("/scheduler/health", "/screen/devices", "/screen/stream/status", f"/screen/devices/{MINE}/screenshot"):
        assert client.get(path).status_code == 401, path


def test_tenant_sees_only_its_own_devices(client):
    assert [d["serial"] for d in client.get("/screen/devices", headers=bearer("a")).json()["devices"]] == [MINE]
    assert client.get(f"/screen/devices/{MINE}/screenshot", headers=bearer("a")).status_code == 200
    assert client.get(f"/screen/devices/{THEIRS}/screenshot", headers=bearer("a")).status_code == 404
    assert len(client.get("/screen/devices", headers=bearer("root")).json()["devices"]) == 3


def test_tenant_without_android_module_is_refused(client):
    assert client.get("/screen/devices", headers=bearer("c")).status_code == 403


def test_suspended_tenant_is_refused(client, db):
    db.get(Client, "a").is_active = False
    db.commit()
    assert client.get("/screen/devices", headers=bearer("a")).status_code == 403
    assert client.get("/scheduler/health", headers=bearer("a")).status_code == 403


def test_stream_sends_frames_to_the_owner(client):
    with client.websocket_connect(stream_url("a", MINE)) as ws:
        frame = ws.receive_json()
    assert frame["device_serial"] == MINE and frame["image"]


@pytest.mark.parametrize("url", [f"/screen/stream/{MINE}", stream_url("b", MINE), stream_url("c", MINE)])
def test_stream_is_refused(client, url):
    with client.websocket_connect(url) as ws, pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    assert closed.value.code == 1008


def test_only_super_admin_assigns_devices(client, db):
    url = f"/devices/{THEIRS}/tenant?client_id=a"
    assert client.put(url, headers=bearer("a")).status_code == 403
    assert client.put(url, headers=bearer("root")).json()["device"]["client_id"] == "a"
    assert client.get(f"/screen/devices/{THEIRS}/screenshot", headers=bearer("a")).status_code == 200


def test_scheduler_jobs_follow_tenant_modules(client, monkeypatch):
    monkeypatch.setattr(scheduler, "JOB_REGISTRY", {
        "bill": {"name": "Billiard", "module": "billiard"},
        "cms": {"name": "CMS", "module": "cms"},
        "platform": {"name": "Cleanup", "module": None},
    })
    ids = lambda who: [j["id"] for j in client.get("/scheduler/health", headers=bearer(who)).json()["jobs"]]
    assert ids("a") == ["bill"]
    assert ids("b") == []
    assert ids("root") == ["bill", "cms", "platform"]


def test_scheduler_health_is_for_admins(client):
    assert client.get("/scheduler/health", headers=bearer("staff")).status_code == 403
    assert client.get("/scheduler/health", headers=bearer("a")).status_code == 200


def test_devices_and_tap_follow_ownership(client):
    assert client.get("/devices").status_code == 401
    assert client.get("/devices", headers=bearer("a")).json()["devices"] == [MINE]
    assert client.get(f"/devices/{THEIRS}", headers=bearer("a")).status_code == 404
    assert client.post(f"/tap/device/{THEIRS}", json={}, headers=bearer("a")).status_code == 404
    assert client.post("/tap", json={}, headers=bearer("a")).json()["devices"] == [MINE]
    assert client.post("/tap/swipe", json={}, headers=bearer("a")).json()["devices"] == [MINE]
    assert client.post(f"/tap/shell/device/{MINE}", json={"command": "ls"}, headers=bearer("a")).status_code == 403
    assert client.post("/devices/restart-adb", headers=bearer("a")).status_code == 403
