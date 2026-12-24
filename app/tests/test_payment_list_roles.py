# Only the platform super admin may read the payment lists. Self-contained: in-memory SQLite.
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401  (registers all models)
from app.database import Base, get_db
from app.payments.routes.payment_router import router
from app.user.models.client import Client
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.utils.tenant import dump_modules
from app.user.utils.token import create_access_token

ROLES = ("super_admin", "admin", "manager", "moderator", "user")


@pytest.fixture()
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    db.add(Client(id="a", name="a", is_active=True, modules=dump_modules(["payments"])))
    for name in ROLES:
        role = Role(name=name, display_name=name)
        user = User(username=name, email=f"{name}@x.co", hashed_password="x", client_id="a", is_active=True)
        db.add_all([role, user])
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id, assigned_by=user.id))
    db.commit()
    api = FastAPI()
    api.include_router(router)
    api.dependency_overrides[get_db] = lambda: db
    yield TestClient(api)
    db.close()


@pytest.mark.parametrize("username, expected", [("super_admin", 200), ("admin", 403), ("manager", 403), ("moderator", 403), ("user", 403)])
def test_tenant_payment_lists(client, username, expected):
    headers = {"Authorization": f"Bearer {create_access_token({'sub': username})}"}
    for path in ("/payments/", "/payments/client/a"):
        assert client.get(path, headers=headers).status_code == expected, path
