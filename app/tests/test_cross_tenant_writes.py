# app/tests/test_cross_tenant_writes.py
# A tenant admin must not change anything that belongs to another tenant or to the whole platform.
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401  (registers all models)
from app.database import Base, get_db
from app.hydro_system.models.actuator import HydroActuator
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.routes import system_router
from app.payments.models.payment import PaymentTransaction
from app.payments.routes import payment_router
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.utils.token import create_access_token


@pytest.fixture()
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    a = User(username="a", email="a@x.co", hashed_password="x", client_id="a", is_active=True)
    b = User(username="b", email="b@x.co", hashed_password="x", client_id="b", is_active=True)
    role = Role(name="admin", display_name="Admin")
    db.add_all([a, b, role])
    db.flush()
    db.add(UserRole(user_id=a.id, role_id=role.id, assigned_by=a.id))
    theirs = HydroDevice(name="d", device_id="esp-b", user_id=b.id, client_id="b", location="roof")
    payment = PaymentTransaction(user_id=b.id, client_id="b", provider="stripe", amount=1, reference_id="ref-b")
    db.add_all([theirs, payment])
    db.flush()
    pump = HydroActuator(type="pump", name="p", pin="1", port=1, device_id=theirs.id)
    db.add(pump)
    db.commit()

    api = FastAPI()
    api.include_router(system_router.router)
    api.include_router(payment_router.router)
    api.dependency_overrides[get_db] = lambda: db
    headers = {"Authorization": f"Bearer {create_access_token({'sub': 'a'})}"}
    yield TestClient(api), headers, db, b, payment, pump
    db.close()


def test_scheduler_is_platform_only(world):
    client, headers, *_ = world
    for action in ("start", "stop", "restart"):
        assert client.post(f"/hydro/scheduler/{action}", headers=headers).status_code == 403


def test_control_by_location_skips_other_tenants(world):
    client, headers, db, *_, pump = world
    assert client.post("/hydro/devices/location/roof/control?on=true", headers=headers).status_code == 404
    db.refresh(pump)
    assert not pump.current_state


def test_other_tenants_payments_are_untouchable(world):
    client, headers, db, other, payment, _ = world
    body = {"user_id": other.id, "client_id": "b", "provider": "stripe", "amount": 5}
    assert client.post("/payments/", json=body, headers=headers).status_code == 404
    assert client.post("/payments/", json={**body, "client_id": None}, headers=headers).status_code == 404
    assert client.patch(f"/payments/{payment.id}", json={"status": "refunded"}, headers=headers).status_code == 404
    assert client.post("/payments/stripe/refund/ref-b", headers=headers).status_code == 404
    assert client.post("/payments/stripe/confirm/ref-b", headers=headers).status_code == 404
    assert db.query(PaymentTransaction).count() == 1
