# An open WebSocket is closed once its owner loses access.
import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import app.init_db  # noqa: F401
from app.billiard.services.realtime import InProcessRealtime, set_realtime
from app.tests.test_tenant_context import (Session, client, db, join, login, mails, switch, uid)  # noqa: F401
from app.user.models.client import Client
from app.user.utils import ws_revocation

# the route packages export a `router` under some of these module names
billiard_ws, hardware_ws, object_detection_router, screen_router = (importlib.import_module(name) for name in (
    "app.billiard.routes.ws_router", "app.camera_object_detection.routes.ws_router",
    "app.camera_object_detection.routes.object_detection_router", "app.screen.routes.screen_router",
))


@pytest.fixture(autouse=True)
def fast_checks(monkeypatch):
    monkeypatch.setattr(ws_revocation, "REVALIDATE_SECONDS", 0.05)


def until_closed(socket):
    with pytest.raises(WebSocketDisconnect) as closed:
        for _ in range(200):
            socket.receive_json()
    return closed.value


def app_with(router):
    api = FastAPI()
    api.include_router(router)
    return TestClient(api)


def test_billiard_socket_closes_when_the_member_is_removed(client, mails, db, Session, monkeypatch):
    hub = InProcessRealtime()
    previous = set_realtime(hub)
    monkeypatch.setattr(billiard_ws, "SessionLocal", Session)
    try:
        join(client, mails, "boss", "anna")
        token = switch(client, login(client, "anna"), "B")["Authorization"].split()[1]
        with app_with(billiard_ws.router).websocket_connect(f"/ws/billiard?token={token}") as socket:
            assert socket.receive_json()["client_id"] == "B"
            assert client.delete(f"/members/{uid(db, 'anna')}", headers=login(client, "boss")).status_code == 200
            closed = until_closed(socket)
        assert closed.code == 1008 and "no longer a member" in closed.reason
        assert hub.room_size("B") == 0
    finally:
        set_realtime(previous)


def revocable(monkeypatch, module, name, allowed, refused):
    state = {"revoked": False}
    monkeypatch.setattr(module, name, lambda *a: refused if state["revoked"] else allowed)
    return state


def test_object_detection_socket_closes(monkeypatch):
    state = revocable(monkeypatch, object_detection_router, "check_ws_access", (1, None), (None, "Removed"))
    monkeypatch.setattr(object_detection_router, "ObjectDetector", lambda: None)
    with app_with(object_detection_router.router).websocket_connect("/ws?token=t") as socket:
        socket.send_text("{}")
        assert "error" in socket.receive_json()
        state["revoked"] = True
        assert until_closed(socket).reason == "Removed"


def test_hardware_socket_closes_and_unsubscribes(monkeypatch):
    state = revocable(monkeypatch, hardware_ws, "check_ws_access", (1, None), (None, "Removed"))
    with app_with(hardware_ws.router).websocket_connect("/ws/hardware-detection?token=t") as socket:
        socket.receive_json()
        state["revoked"] = True
        assert until_closed(socket).reason == "Removed"
    assert not hardware_ws.detection_ws_manager.active_connections


def test_screen_stream_closes_and_stops(monkeypatch):
    state = revocable(monkeypatch, screen_router, "check_stream_access", None, "Removed")
    calls = []

    async def start_stream(**kwargs):
        calls.append("start")
        await kwargs["callback"]({"frame": 1})
        return True

    async def stop_stream(*args):
        calls.append("stop")

    monkeypatch.setattr(screen_router.screen_streamer, "start_stream", start_stream)
    monkeypatch.setattr(screen_router.screen_streamer, "stop_stream", stop_stream)
    monkeypatch.setattr(screen_router, "device_manager", type("D", (), {"get_device_by_serial": lambda self, s: True})())
    with app_with(screen_router.router).websocket_connect("/screen/stream/abc?token=t") as socket:
        socket.receive_json()
        state["revoked"] = True
        assert until_closed(socket).reason == "Removed"
    assert calls == ["start", "stop"]


@pytest.mark.parametrize("when", ["before", "after"])
def test_billiard_socket_refuses_a_suspended_tenant(client, db, Session, monkeypatch, when):
    monkeypatch.setattr(billiard_ws, "SessionLocal", Session)
    previous = set_realtime(InProcessRealtime())
    try:
        token = login(client, "bill")["Authorization"].split()[1]

        def suspend():
            db.get(Client, "B").is_active = False
            db.commit()

        if when == "before":
            suspend()
        with app_with(billiard_ws.router).websocket_connect(f"/ws/billiard?token={token}") as socket:
            if when == "after":
                assert socket.receive_json()["type"] == "ready"
                suspend()
            closed = until_closed(socket)
        assert closed.code == 1008 and "suspended" in closed.reason
    finally:
        set_realtime(previous)
