# Phase 2 step 5: selected tenant in the token, and joining a second tenant with an existing account.
# Real tokens and real dependencies; only the mail is captured.
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401
from app.database import Base, get_db
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.services.device_service import hydro_device_service
from app.user.models.client import Client
from app.user.models.user import User
from app.user.models.role import Role
from app.user.models.user_role import UserRole
from app.user.routes import (auth_router, invite_router, members_router, roles_router, tenant_domains_router,
                             tenants_router, user_router)
from app.user.services import tenant_context
from app.user.services.role_service import RoleService
from app.user.utils.security import hash_password
from app.user.utils.token import create_access_token

PW = "Passw0rd!x"


@pytest.fixture()
def Session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False)
    engine.dispose()


@pytest.fixture()
def db(Session):
    session = Session()
    RoleService(session).create_default_roles()
    session.add(Role(name="manager", display_name="Manager"))
    session.add_all([Client(id="A", name="Farm A", is_active=True), Client(id="B", name="Club B", is_active=True)])
    for name, tenant, role in [("root", "P", "super_admin"), ("anna", "A", "admin"), ("amy", "A", "user"),
                               ("boss", "B", "admin"), ("bill", "B", "user")]:
        user = User(client_id=tenant, username=name, email=f"{name}@example.com", hashed_password=hash_password(PW))
        session.add(user)
        session.flush()
        session.add(UserRole(user_id=user.id, role_id=session.scalar(select(Role.id).where(Role.name == role))))
    session.commit()
    yield session
    session.close()


@pytest.fixture()
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(invite_router, "send_invite_email", lambda email, tenant, token, *a: sent.append(token))
    return sent


@pytest.fixture()
def client(Session, db):
    api = FastAPI()
    for module in (auth_router, roles_router, members_router, invite_router, tenants_router, tenant_domains_router,
                   user_router):
        api.include_router(module.router)

    def session_per_request():
        session = Session()
        try:
            yield session
        finally:
            session.close()

    api.dependency_overrides[get_db] = session_per_request
    return TestClient(api)


def uid(db, name):
    return db.scalar(select(User.id).where(User.username == name))


def login(client, name):
    token = client.post("/auth/login", data={"username": name, "password": PW}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def switch(client, headers, tenant):
    r = client.post("/auth/switch-tenant", json={"client_id": tenant}, headers=headers)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def join(client, mails, inviter, person, role="user"):
    """`inviter` invites `person`'s address and `person` accepts while signed in."""
    r = client.post("/invites", json={"email": f"{person}@example.com", "role": role}, headers=login(client, inviter))
    assert r.status_code == 200, r.text
    r = client.post("/invites/accept-existing", json={"token": mails[-1]}, headers=login(client, person))
    assert r.status_code == 200, r.text


def me(client, headers):
    return client.get("/auth/me", headers=headers).json()


def role_names(client, headers):
    return {r["name"] for r in me(client, headers)["roles"]}


def test_accept_needs_the_matching_signed_in_account(client, mails, db):
    client.post("/invites", json={"email": "anna@example.com", "role": "user"}, headers=login(client, "boss"))
    token = {"token": mails[-1]}
    assert client.post("/invites/lookup", json=token).json()["existing_account"] is True
    assert client.post("/invites/accept-existing", json=token).status_code == 401
    assert client.post("/invites/accept-existing", json=token, headers=login(client, "amy")).status_code == 400
    r = client.post("/invites/accept", json={**token, "username": "anna2", "password": PW})
    assert r.status_code == 409 and "Sign in" in r.json()["detail"]
    anna = login(client, "anna")
    assert client.post("/invites/accept-existing", json=token, headers=anna).status_code == 200
    assert client.post("/invites/accept-existing", json=token, headers=anna).status_code == 400    # single use
    r = client.post("/invites", json={"email": "anna@example.com", "role": "user"}, headers=login(client, "boss"))
    assert r.status_code == 409


def test_rights_follow_the_selected_tenant(client, mails, db):
    join(client, mails, "boss", "anna", role="user")
    home = login(client, "anna")
    assert role_names(client, home) == {"admin"} and me(client, home)["client_id"] == "A"
    assert {(t["client_id"], t["is_current"], tuple(t["roles"]))
            for t in client.get("/auth/my-tenants", headers=home).json()} == {("A", True, ("admin",)), ("B", False, ("user",))}

    in_b = switch(client, home, "B")
    assert role_names(client, in_b) == {"user"} and me(client, in_b)["client_id"] == "B"
    assert client.get("/tenants/me", headers=in_b).json()["name"] == "Club B"
    assert "*" not in client.get("/roles/my/permissions", headers=in_b).json()["permissions"]
    # Admin of A is nobody special in B.
    assert client.get("/tenants/me/domains", headers=in_b).status_code == 403
    assert client.put("/tenants/me", json={"name": "Mine"}, headers=in_b).status_code == 403
    assert client.get("/users", headers=in_b).status_code == 403
    assert role_names(client, switch(client, in_b, "A")) == {"admin"}
    assert db.get(User, uid(db, "anna")).client_id == "A"                                         # nothing was written


def test_cannot_switch_to_a_tenant_you_are_not_in(client, db):
    r = client.post("/auth/switch-tenant", json={"client_id": "B"}, headers=login(client, "anna"))
    assert r.status_code == 404
    forged = {"Authorization": f"Bearer {create_access_token({'sub': 'anna', 'cid': 'B'})}"}
    assert client.get("/auth/me", headers=forged).status_code == 401


def test_guest_admin_works_only_inside_that_tenant(client, mails, db):
    join(client, mails, "boss", "amy", role="admin")
    in_b = switch(client, login(client, "amy"), "B")
    people = {u["username"]: u for u in client.get("/users", headers=in_b).json()}
    assert set(people) == {"boss", "bill", "amy"}
    assert client.get("/tenants/me", headers=in_b).json()["user_count"] == 3
    r = client.post(f"/members/{uid(db, 'bill')}/roles", json={"role": "manager"}, headers=in_b)
    assert r.status_code == 200, r.text
    assert client.post(f"/members/{uid(db, 'anna')}/roles", json={"role": "user"}, headers=in_b).status_code == 404
    assert client.get("/users", headers=login(client, "amy")).status_code == 403          # still a plain user at home


def test_host_tenant_manages_the_membership_not_the_account(client, mails, db):
    join(client, mails, "boss", "anna")
    boss, anna_id = login(client, "boss"), uid(db, "anna")
    listed = {u["username"]: u for u in client.get("/users", headers=boss).json()}
    assert {r["name"] for r in listed["anna"]["roles"]} == {"user"}                  # not her admin role from A
    assert client.patch(f"/members/{anna_id}/status", json={"is_active": False}, headers=boss).status_code == 403
    assert client.delete(f"/users/{anna_id}", headers=boss).status_code == 403

    r = client.post(f"/members/{anna_id}/roles", json={"role": "manager"}, headers=boss)
    assert r.status_code == 200, r.text
    r = client.post("/roles/assign", json={"user_id": anna_id, "role_id": db.scalar(select(Role.id).where(Role.name == "moderator"))}, headers=boss)
    assert r.status_code == 200, r.text
    assert {r["name"] for r in client.get(f"/roles/user/{anna_id}", headers=boss).json()} == {"user", "manager", "moderator"}
    assert client.delete(f"/members/{anna_id}/roles/manager", headers=boss).status_code == 200
    assert role_names(client, login(client, "anna")) == {"admin"}                    # home roles untouched

    in_b = switch(client, login(client, "anna"), "B")
    assert client.delete(f"/members/{anna_id}", headers=boss).status_code == 200
    assert client.get("/auth/me", headers=in_b).status_code == 401                   # the old token stops working
    assert role_names(client, login(client, "anna")) == {"admin"}


def test_home_tenant_cannot_delete_a_shared_account(client, mails, db):
    join(client, mails, "boss", "amy")
    anna = login(client, "anna")
    r = client.delete(f"/users/{uid(db, 'amy')}", headers=anna)
    assert r.status_code == 403 and "another organisation" in r.json()["detail"]
    assert client.patch(f"/members/{uid(db, 'amy')}/status", json={"is_active": False}, headers=anna).status_code == 200


def test_the_last_admin_of_a_guest_tenant_is_protected(client, mails, db):
    join(client, mails, "boss", "amy", role="admin")
    in_b = switch(client, login(client, "amy"), "B")
    assert client.delete(f"/members/{uid(db, 'boss')}/roles/admin", headers=in_b).status_code == 200
    boss = login(client, "boss")
    assert client.get("/users", headers=boss).status_code == 403
    r = client.delete(f"/members/{uid(db, 'amy')}/roles/admin", headers=in_b)
    assert r.status_code == 400
    # amy is now B's only admin, but her home tenant can still switch the account off.
    r = client.patch(f"/members/{uid(db, 'amy')}/status", json={"is_active": False}, headers=login(client, "anna"))
    assert r.status_code == 200
    assert client.get("/auth/me", headers=in_b).status_code == 401


def test_suspended_tenant_cannot_be_selected(client, mails, db):
    join(client, mails, "boss", "anna")
    in_b = switch(client, login(client, "anna"), "B")
    db.get(Client, "B").is_active = False
    db.commit()
    assert client.get("/auth/me", headers=in_b).status_code == 403
    r = client.post("/auth/switch-tenant", json={"client_id": "B"}, headers=login(client, "anna"))
    assert r.status_code == 403


def test_personal_devices_stay_in_their_own_tenant(client, mails, db):
    join(client, mails, "boss", "anna")
    anna_id = uid(db, "anna")
    for external, tenant in [("at-home", "A"), ("unassigned", None), ("in-b", "B")]:
        db.add(HydroDevice(device_id=external, name=external, user_id=anna_id, client_id=tenant))
    db.commit()

    def visible(tenant):
        db.expire_all()
        anna = db.get(User, anna_id)
        tenant_context.act_in(db, anna, tenant)
        listed = {d.device_id for d in hydro_device_service.get_devices_by_user(db, anna_id)}
        assert listed == {d.device_id for d in hydro_device_service.get_visible_devices(db, anna)}
        return listed

    assert visible("A") == {"at-home", "unassigned"}
    assert visible("B") == {"in-b"}


def test_deleting_an_account_keeps_the_other_tenants_devices(client, mails, db):
    join(client, mails, "boss", "amy")
    amy_id = uid(db, "amy")
    for external, tenant in [("a-dev", "A"), ("b-dev", "B")]:
        db.add(HydroDevice(device_id=external, name=external, user_id=amy_id, client_id=tenant))
    db.commit()
    assert client.delete(f"/members/{amy_id}", headers=login(client, "boss")).status_code == 200
    assert client.delete(f"/users/{amy_id}", headers=login(client, "anna")).status_code == 200
    db.expire_all()
    assert {(d.device_id, d.user_id) for d in db.query(HydroDevice)} == {("b-dev", uid(db, "boss"))}


def test_home_ownership_does_not_apply_elsewhere(client, mails, db):
    join(client, mails, "boss", "anna")
    anna = db.get(User, uid(db, "anna"))
    assert anna.owns_personally(anna.id, "A") and anna.owns_personally(anna.id, "not-a-tenant")
    assert not anna.owns_personally(anna.id, "B")
    tenant_context.act_in(db, anna, "B")
    assert not anna.owns_personally(anna.id, "A")


def test_suspended_home_still_lets_you_into_other_tenants(client, mails, db):
    join(client, mails, "boss", "anna")
    db.get(Client, "A").is_active = False
    db.commit()
    headers = login(client, "anna")
    assert me(client, headers)["client_id"] == "B"


def test_host_does_not_see_who_created_a_guest(client, mails, db):
    db.get(User, uid(db, "amy")).created_by_id = uid(db, "anna")
    db.commit()
    join(client, mails, "boss", "amy")
    r = client.get(f"/users/{uid(db, 'amy')}", headers=login(client, "boss"))
    assert r.status_code == 200 and r.json()["created_by"] is None


def test_permissions_follow_the_selected_tenant(client, mails, db):
    join(client, mails, "boss", "anna", role="manager")

    def permissions(headers):
        return set(client.get("/roles/my/permissions", headers=headers).json()["permissions"])

    home = permissions(login(client, "anna"))                   # admin of Farm A
    assert {"tenant.update", "members.manage", "tenant.domain.manage", "billiard.manage"} <= home
    there = permissions(switch(client, login(client, "anna"), "B"))
    assert {"billiard.manage", "product.manage", "billiard.billing_review.resolve"} <= there
    assert not there & {"tenant.update", "members.manage", "tenant.domain.manage", "cms.content.edit"}

    listed = {u["username"]: u["is_guest"] for u in client.get("/users", headers=login(client, "boss")).json()}
    assert listed == {"boss": False, "bill": False, "anna": True}


def test_a_switched_off_module_grants_no_permission(client, db):
    db.get(Client, "A").modules = "[]"
    db.commit()
    granted = set(client.get("/roles/my/permissions", headers=login(client, "anna")).json()["permissions"])
    assert "members.manage" in granted
    assert not granted & {"billiard.manage", "product.manage", "cms.content.edit", "billiard.billing_review.view"}
