# app/tests/test_hydro_tenant_access.py
# /hydro/status and actuator access follow the tenant, not only the user who registered the device.
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401  (registers all models)
from app.database import Base
from app.hydro_system.controllers import system_controller
from app.hydro_system.helpers.actuator_helper import validate_actuator_access
from app.hydro_system.models.actuator import HydroActuator
from app.hydro_system.models.device import HydroDevice
from app.user.models.user import User


@pytest.fixture()
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    users = {
        name: User(username=name, email=f"{name}@x.co", hashed_password="x", client_id=cid, is_active=True)
        for name, cid in (("owner", "a"), ("admin", "a"), ("stranger", "b"))
    }
    db.add_all(users.values())
    db.flush()
    device = HydroDevice(name="d", device_id="esp-1", user_id=users["owner"].id, client_id="a")
    db.add(device)
    db.flush()
    actuator = HydroActuator(type="pump", name="p", pin="1", port=1, device_id=device.id, pending_command="stop")
    db.add(actuator)
    db.commit()
    yield db, users, device, actuator
    db.close()


def commands(db, user):
    return [a["pending_command"] for d in system_controller.get_system_status(db, user) for a in d["actuators"]]


def test_tenant_member_sees_device_without_consuming_the_command(world):
    db, users, _, actuator = world
    assert commands(db, users["admin"]) == ["stop"]
    assert commands(db, users["owner"]) == ["stop"]      # still there for the controller
    assert commands(db, users["owner"]) == [None]        # consumed exactly once
    validate_actuator_access(db, actuator.id, users["admin"])


def test_other_tenant_sees_and_controls_nothing(world):
    db, users, device, actuator = world
    assert system_controller.get_system_status(db, users["stranger"]) == []
    with pytest.raises(HTTPException) as err:
        system_controller.get_system_status(db, users["stranger"], device_id=device.id)
    assert err.value.status_code == 404
    with pytest.raises(HTTPException) as err:
        validate_actuator_access(db, actuator.id, users["stranger"])
    assert err.value.status_code == 403
