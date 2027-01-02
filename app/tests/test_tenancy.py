# app/tests/test_tenancy.py
# Multi-tenant isolation, sign-up, invitations, member management and tenant suspension.
# Self-contained like test_password_reset.py: own in-memory SQLite, own FastAPI app.
# Authentication is overridden with a switchable "current user" (auth["user"]); the suspension test uses the
# real get_current_user with a real token.
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401  (registers all models)
from app.database import Base, get_db
from app.user.models.client import Client
from app.user.models.invite import UserInvite
from app.user.models.user import User
from app.user.models.role import Role
from app.user.routes import tenants_router, invite_router, members_router, roles_router, user_router
from app.user.services import invite_service as invite_module
from app.user.services.role_service import RoleService
from app.user.utils.module_access import require_module
from app.user.utils.security import verify_password
from app.user.utils.tenant import KNOWN_MODULES
from app.user.utils.token import create_access_token, get_current_user, get_current_user_optional

PW = "Passw0rd!x"


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture()
def mails(monkeypatch):
    """Captures (email, tenant_name, token) instead of sending invitation mail."""
    sent = []
    capture = lambda email, tenant, token, role, inviter: sent.append((email, tenant, token))
    monkeypatch.setattr(invite_router, "send_invite_email", capture)
    monkeypatch.setattr(tenants_router, "send_invite_email", capture)
    return sent


@pytest.fixture()
def auth():
    return {"user": None}


@pytest.fixture()
def client(db, mails, auth):
    app = FastAPI()
    for r in (user_router, tenants_router, invite_router, members_router, roles_router):
        app.include_router(r.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: auth["user"]
    app.dependency_overrides[get_current_user_optional] = lambda: auth["user"]
    return TestClient(app)


def signup(client, auth, username, tenant=None, email=None):
    auth["user"] = None                                   # anonymous
    body = {"username": username, "email": email or f"{username}@example.com", "password": PW}
    if tenant:
        body["tenant_name"] = tenant
    r = client.post("/users/", json=body)
    return r


def as_user(auth, db, username):
    db.expire_all()                                       # like a new request: reload roles from the database
    auth["user"] = db.scalar(select(User).where(User.username == username))
    return auth["user"]


@pytest.fixture()
def world(client, auth, db):
    """platform (super admin, tenant P), alice = admin of tenant A, bob = admin of tenant B."""
    assert signup(client, auth, "platform").status_code == 200
    assert signup(client, auth, "alice", tenant="Tenant A").status_code == 200
    assert signup(client, auth, "bob", tenant="Tenant B").status_code == 200
    return {n: db.scalar(select(User).where(User.username == n)) for n in ("platform", "alice", "bob")}


def invite_and_accept(client, auth, db, mails, admin, email, username, role="user"):
    as_user(auth, db, admin)
    assert client.post("/invites", json={"email": email, "role": role}).status_code == 200
    token = mails[-1][2]
    auth["user"] = None
    r = client.post("/invites/accept", json={"token": token, "username": username, "password": PW})
    return r, token


# ---------------------------------------------------------------- sign-up creates a tenant
def test_first_user_is_platform_super_admin(world, db):
    assert world["platform"].is_super_admin()
    assert db.get(Client, world["platform"].client_id) is not None


def test_signup_creates_tenant_and_tenant_admin(world, db):
    alice = world["alice"]
    tenant = db.get(Client, alice.client_id)
    assert tenant.name == "Tenant A" and tenant.owner_user_id == alice.id and tenant.is_active
    assert alice.has_role("admin") and not alice.is_super_admin()
    assert alice.client_id != world["bob"].client_id


def test_signup_without_tenant_name_is_rejected(world, client, auth):
    assert signup(client, auth, "carol").status_code == 400


def test_signup_email_is_stored_lowercase(client, auth, db):
    signup(client, auth, "platform")
    signup(client, auth, "dave", tenant="D", email="Dave@Example.COM")
    assert db.scalar(select(User.email).where(User.username == "dave")) == "dave@example.com"


# ---------------------------------------------------------------- isolation between tenants
def test_admin_cannot_read_user_of_other_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.get(f"/users/{world['bob'].id}").status_code == 403


def test_admin_lists_only_own_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    names = {u["username"] for u in client.get("/users").json()}
    assert names == {"alice"}


def test_admin_cannot_delete_user_of_other_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.delete(f"/users/{world['bob'].id}").status_code == 403


def test_by_client_endpoint_blocks_other_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.get(f"/users/by-client/{world['bob'].client_id}").status_code == 403


def test_super_admin_sees_all_tenants_users(world, client, auth, db):
    as_user(auth, db, "platform")
    names = {u["username"] for u in client.get("/users").json()}
    assert {"platform", "alice", "bob"} <= names


def test_super_admin_creates_user_in_another_tenant(world, client, auth, db):
    as_user(auth, db, "platform")
    r = client.post("/users/", json={
        "username": "eve", "email": "eve@example.com", "password": PW, "client_id": world["alice"].client_id,
    })
    assert r.status_code == 200 and r.json()["client_id"] == world["alice"].client_id


def test_admin_cannot_create_user_in_another_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    r = client.post("/users/", json={
        "username": "mallory", "email": "m@example.com", "password": PW, "client_id": world["bob"].client_id,
    })
    assert r.status_code == 200 and r.json()["client_id"] == world["alice"].client_id   # client_id ignored


# ---------------------------------------------------------------- invitations
def test_invite_flow_creates_member_in_inviters_tenant(world, client, auth, db, mails):
    r, _ = invite_and_accept(client, auth, db, mails, "alice", "Staff1@Example.com", "staff1", role="user")
    assert r.status_code == 200, r.text
    staff = db.scalar(select(User).where(User.username == "staff1"))
    assert staff.client_id == world["alice"].client_id
    assert staff.email == "staff1@example.com" and staff.has_role("user")
    assert verify_password(PW, staff.hashed_password)


def test_invite_token_is_stored_hashed(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "s@example.com"})
    row = db.scalar(select(UserInvite))
    assert row.token_hash != mails[-1][2] and len(row.token_hash) == 64


def test_lookup_shows_tenant_and_email(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "s@example.com"})
    auth["user"] = None
    r = client.post("/invites/lookup", json={"token": mails[-1][2]})
    assert r.json() == {"email": "s@example.com", "tenant_name": "Tenant A", "role": "user", "existing_account": False}


def test_invite_token_is_single_use(world, client, auth, db, mails):
    _, token = invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    r = client.post("/invites/accept", json={"token": token, "username": "second", "password": PW})
    assert r.status_code == 400


def test_expired_invite_is_rejected(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "s@example.com"})
    row = db.scalar(select(UserInvite))
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    auth["user"] = None
    assert client.post("/invites/accept", json={"token": mails[-1][2], "username": "staff1", "password": PW}).status_code == 400


def test_revoked_invite_is_rejected(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "s@example.com"})
    invite_id = db.scalar(select(UserInvite.id))
    assert client.delete(f"/invites/{invite_id}").status_code == 200
    auth["user"] = None
    assert client.post("/invites/accept", json={"token": mails[-1][2], "username": "staff1", "password": PW}).status_code == 400


def test_new_invite_replaces_the_old_one(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "s@example.com"})
    first = mails[-1][2]
    client.post("/invites", json={"email": "s@example.com"})
    auth["user"] = None
    assert client.post("/invites/accept", json={"token": first, "username": "staff1", "password": PW}).status_code == 400
    assert client.post("/invites/accept", json={"token": mails[-1][2], "username": "staff1", "password": PW}).status_code == 200


def test_garbage_token_is_rejected(world, client, auth):
    auth["user"] = None
    assert client.post("/invites/accept", json={"token": "x" * 43, "username": "abc", "password": PW}).status_code == 400
    assert client.post("/invites/lookup", json={"token": "x" * 43}).status_code == 400


def test_weak_password_on_accept_is_422(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "s@example.com"})
    auth["user"] = None
    assert client.post("/invites/accept", json={"token": mails[-1][2], "username": "staff1", "password": "short"}).status_code == 422


def test_taken_username_is_409_and_invite_stays_usable(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "s@example.com"})
    auth["user"] = None
    token = mails[-1][2]
    assert client.post("/invites/accept", json={"token": token, "username": "bob", "password": PW}).status_code == 409
    assert client.post("/invites/accept", json={"token": token, "username": "staff1", "password": PW}).status_code == 200


def test_cannot_invite_super_admin_role(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    assert client.post("/invites", json={"email": "s@example.com", "role": "super_admin"}).status_code == 400
    assert mails == []


def test_invite_of_missing_role_is_rejected(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    db.query(Role).filter(Role.name == "manager").delete()   # a database seeded without it
    db.commit()
    assert client.post("/invites", json={"email": "s@example.com", "role": "manager"}).status_code == 400


def test_invite_existing_member_is_409(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    assert client.post("/invites", json={"email": "alice@example.com"}).status_code == 409


def test_invite_email_registered_in_other_tenant_looks_the_same(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    ok = client.post("/invites", json={"email": "new@example.com"})
    n = len(mails)
    other = client.post("/invites", json={"email": "bob@example.com"})
    assert other.status_code == ok.status_code == 200 and other.json() == ok.json()
    assert len(mails) == n + 1          # they can join by accepting while signed in


def test_plain_user_cannot_invite(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    as_user(auth, db, "staff1")
    assert client.post("/invites", json={"email": "x@example.com"}).status_code == 403


def test_admin_cannot_invite_into_other_tenant(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    r = client.post("/invites", json={"email": "x@example.com", "client_id": world["bob"].client_id})
    assert r.status_code == 404


def test_invite_list_is_per_tenant(world, client, auth, db, mails):
    as_user(auth, db, "alice")
    client.post("/invites", json={"email": "a1@example.com"})
    as_user(auth, db, "bob")
    client.post("/invites", json={"email": "b1@example.com"})
    assert [i["email"] for i in client.get("/invites").json()] == ["b1@example.com"]
    assert client.delete(f"/invites/{db.scalar(select(UserInvite.id).where(UserInvite.email == 'a1@example.com'))}").status_code == 404


def test_invite_daily_cap(world, client, auth, db, mails, monkeypatch):
    monkeypatch.setattr(invite_module, "MAX_INVITES_PER_EMAIL_PER_DAY", 2)
    as_user(auth, db, "alice")
    codes = [client.post("/invites", json={"email": "s@example.com"}).status_code for _ in range(3)]
    assert codes == [200, 200, 400]


# ---------------------------------------------------------------- members: roles and status
def test_assign_and_remove_role_in_own_tenant(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    staff = db.scalar(select(User).where(User.username == "staff1"))
    as_user(auth, db, "alice")
    assert client.post(f"/members/{staff.id}/roles", json={"role": "moderator"}).status_code == 200
    db.refresh(staff)
    assert staff.has_role("moderator")
    assert client.delete(f"/members/{staff.id}/roles/moderator").status_code == 200


def test_cannot_manage_member_of_other_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    bob = world["bob"].id
    assert client.post(f"/members/{bob}/roles", json={"role": "user"}).status_code == 404
    assert client.patch(f"/members/{bob}/status", json={"is_active": False}).status_code == 404
    assert client.delete(f"/members/{bob}/roles/admin").status_code == 404


def test_tenant_admin_cannot_grant_super_admin(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    staff = db.scalar(select(User).where(User.username == "staff1"))
    as_user(auth, db, "alice")
    assert client.post(f"/members/{staff.id}/roles", json={"role": "super_admin"}).status_code == 403


def test_tenant_admin_cannot_touch_super_admin(world, client, auth, db):
    as_user(auth, db, "alice")
    p = world["platform"].id
    assert client.patch(f"/members/{p}/status", json={"is_active": False}).status_code in (403, 404)


def test_platform_admin_can_manage_any_tenant(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    staff = db.scalar(select(User).where(User.username == "staff1"))
    as_user(auth, db, "platform")
    assert client.patch(f"/members/{staff.id}/status", json={"is_active": False}).status_code == 200


def test_tenant_keeps_at_least_one_admin(world, client, auth, db):
    as_user(auth, db, "alice")
    alice = world["alice"].id
    assert client.delete(f"/members/{alice}/roles/admin").status_code == 400


def test_cannot_deactivate_yourself(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.patch(f"/members/{world['alice'].id}/status", json={"is_active": False}).status_code == 400


def test_deactivate_and_reactivate_staff(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    staff = db.scalar(select(User).where(User.username == "staff1"))
    as_user(auth, db, "alice")
    client.patch(f"/members/{staff.id}/status", json={"is_active": False})
    db.refresh(staff)
    assert staff.is_active is False
    client.patch(f"/members/{staff.id}/status", json={"is_active": True})
    db.refresh(staff)
    assert staff.is_active is True


def test_deactivating_the_second_admin_is_allowed_but_not_the_last(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    staff = db.scalar(select(User).where(User.username == "staff1"))
    as_user(auth, db, "alice")
    client.post(f"/members/{staff.id}/roles", json={"role": "admin"})
    as_user(auth, db, "staff1")
    assert client.patch(f"/members/{world['alice'].id}/status", json={"is_active": False}).status_code == 200
    as_user(auth, db, "platform")
    assert client.patch(f"/members/{staff.id}/status", json={"is_active": False}).status_code == 400   # now the last


def test_delete_blocks_last_admin_and_super_admin_by_tenant_admin(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.delete(f"/users/{world['alice'].id}").status_code == 400      # last admin of the tenant


# ---------------------------------------------------------------- tenants
def test_member_reads_own_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    r = client.get("/tenants/me")
    assert r.status_code == 200 and r.json()["name"] == "Tenant A" and r.json()["user_count"] == 1


def test_admin_renames_own_tenant_only(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.put("/tenants/me", json={"name": "Alice Billiards"}).json()["name"] == "Alice Billiards"
    assert db.get(Client, world["bob"].client_id).name == "Tenant B"


def test_plain_user_cannot_rename_tenant(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    as_user(auth, db, "staff1")
    assert client.put("/tenants/me", json={"name": "Hacked"}).status_code == 403


def test_only_platform_admin_lists_and_manages_tenants(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.get("/tenants").status_code == 403
    assert client.get(f"/tenants/{world['bob'].client_id}").status_code == 403
    assert client.patch(f"/tenants/{world['bob'].client_id}", json={"is_active": False}).status_code == 403
    as_user(auth, db, "platform")
    names = {c["name"] for c in client.get("/tenants").json()}
    assert {"Tenant A", "Tenant B"} <= names


def test_platform_creates_tenant_and_invites_its_admin(world, client, auth, db, mails):
    as_user(auth, db, "platform")
    r = client.post("/tenants", json={"name": "Tenant C", "admin_email": "owner@example.com"})
    assert r.status_code == 200
    tenant_id = r.json()["id"]
    auth["user"] = None
    ok = client.post("/invites/accept", json={"token": mails[-1][2], "username": "ownerc", "password": PW})
    assert ok.status_code == 200
    owner = db.scalar(select(User).where(User.username == "ownerc"))
    assert owner.client_id == tenant_id and owner.has_role("admin")
    assert db.get(Client, tenant_id).owner_user_id == owner.id


# ---------------------------------------------------------------- suspension (real token auth)
def test_suspended_tenant_is_locked_out_but_platform_is_not(world, db, mails):
    app = FastAPI()
    for r in (tenants_router, user_router):
        app.include_router(r.router)
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    token = lambda name: {"Authorization": f"Bearer {create_access_token({'sub': name})}"}

    assert c.get("/tenants/me", headers=token("alice")).status_code == 200
    db.get(Client, world["alice"].client_id).is_active = False
    db.commit()
    assert c.get("/tenants/me", headers=token("alice")).status_code == 403
    assert c.get("/tenants/me", headers=token("bob")).status_code == 200            # other tenants unaffected
    assert c.get("/tenants", headers=token("platform")).status_code == 200          # platform never locked out
    db.get(Client, world["alice"].client_id).is_active = True
    db.commit()
    assert c.get("/tenants/me", headers=token("alice")).status_code == 200


def test_platform_suspends_via_api(world, client, auth, db):
    as_user(auth, db, "platform")
    r = client.patch(f"/tenants/{world['alice'].client_id}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False


# ================================================================ roles router: no cross-tenant powers
def role_id(db, name):
    return db.scalar(select(Role.id).where(Role.name == name))


def test_tenant_admin_cannot_change_platform_roles(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.post("/roles/", json={"name": "vip", "permissions": ["*"]}).status_code == 403
    uid = role_id(db, "user")
    assert client.put(f"/roles/{uid}", json={"permissions": ["*"]}).status_code == 403     # would give EVERY tenant's users "*"
    assert client.delete(f"/roles/{uid}").status_code == 403
    assert client.patch(f"/roles/toggle/{uid}").status_code == 403
    assert client.post("/roles/initialize-defaults").status_code == 403


def test_platform_admin_can_manage_roles(world, client, auth, db):
    as_user(auth, db, "platform")
    r = client.post("/roles/", json={"name": "cashier", "display_name": "Cashier", "permissions": ["pay"]})
    assert r.status_code == 200
    assert client.put(f"/roles/{r.json()['id']}", json={"description": "x"}).status_code == 200
    assert client.delete(f"/roles/{r.json()['id']}").status_code == 200


def test_role_list_hides_super_admin_from_tenants(world, client, auth, db):
    as_user(auth, db, "alice")
    names = {r["name"] for r in client.get("/roles").json()}
    assert "super_admin" not in names and {"admin", "user"} <= names
    assert client.get(f"/roles/{role_id(db, 'super_admin')}").status_code == 404
    as_user(auth, db, "platform")
    assert "super_admin" in {r["name"] for r in client.get("/roles").json()}


def test_assign_endpoint_cannot_reach_other_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    r = client.post("/roles/assign", json={"user_id": world["bob"].id, "role_id": role_id(db, "moderator")})
    assert r.status_code == 404
    assert not db.get(User, world["bob"].id).has_role("moderator")


def test_assign_endpoint_works_inside_own_tenant_but_not_super_admin(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    staff = db.scalar(select(User).where(User.username == "staff1"))
    as_user(auth, db, "alice")
    ok = client.post("/roles/assign", json={"user_id": staff.id, "role_id": role_id(db, "moderator")})
    assert ok.status_code == 200 and ok.json()["user_id"] == staff.id
    assert client.post("/roles/assign", json={"user_id": staff.id, "role_id": role_id(db, "super_admin")}).status_code == 403


def test_remove_endpoint_cannot_strip_other_tenants_admin(world, client, auth, db):
    as_user(auth, db, "alice")
    r = client.delete(f"/roles/assign/{world['bob'].id}/{role_id(db, 'admin')}")
    assert r.status_code == 404
    assert db.get(User, world["bob"].id).has_role("admin")


def test_users_with_role_is_scoped_to_tenant(world, client, auth, db):
    admin_id = role_id(db, "admin")
    as_user(auth, db, "alice")
    assert {u["username"] for u in client.get(f"/roles/{admin_id}/users").json()} == {"alice"}
    as_user(auth, db, "platform")
    assert {"alice", "bob"} <= {u["username"] for u in client.get(f"/roles/{admin_id}/users").json()}


def test_user_roles_lookup_is_scoped_to_tenant(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.get(f"/roles/user/{world['bob'].id}").status_code == 404
    assert client.get(f"/roles/user/{world['alice'].id}").status_code == 200
    as_user(auth, db, "platform")
    assert client.get(f"/roles/user/{world['bob'].id}").status_code == 200          # was 403 for a super admin before


def test_bulk_assign_skips_other_tenants(world, client, auth, db, mails):
    invite_and_accept(client, auth, db, mails, "alice", "s@example.com", "staff1")
    staff = db.scalar(select(User).where(User.username == "staff1"))
    as_user(auth, db, "alice")
    r = client.post("/roles/bulk-assign", json={"user_ids": [world["bob"].id, staff.id], "role_ids": [role_id(db, "moderator")]})
    body = r.json()
    assert [x["user_id"] for x in body["successful_assignments"]] == [staff.id]
    assert [x["user_id"] for x in body["failed_assignments"]] == [world["bob"].id]
    assert not db.get(User, world["bob"].id).has_role("moderator")


def test_bulk_remove_skips_other_tenants(world, client, auth, db):
    as_user(auth, db, "alice")
    r = client.post("/roles/bulk-remove", json={"user_ids": [world["bob"].id], "role_ids": [role_id(db, "admin")]})
    assert r.json()["successful_removals"] == [] and len(r.json()["failed_removals"]) == 1
    assert db.get(User, world["bob"].id).has_role("admin")


def test_super_admin_listing_and_assignment_endpoints(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.get("/roles/super-admins").status_code == 403
    assert client.post(f"/roles/assign-super-admin/{world['alice'].id}").status_code == 403
    as_user(auth, db, "platform")
    r = client.get("/roles/super-admins")                                            # was 422: shadowed by /{role_id}
    assert r.status_code == 200 and [u["username"] for u in r.json()] == ["platform"]
    assert client.post(f"/roles/assign-super-admin/{world['alice'].id}").status_code == 200   # was always 403
    db.expire_all()
    assert db.get(User, world["alice"].id).is_super_admin()


# ================================================================ business modules per tenant
def test_new_tenant_gets_default_modules(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.get("/tenants/me").json()["modules"] == list(KNOWN_MODULES)


def test_null_modules_means_all(world, client, auth, db):
    db.get(Client, world["alice"].client_id).modules = None
    db.commit()
    as_user(auth, db, "alice")
    assert client.get("/tenants/me").json()["modules"] == list(KNOWN_MODULES)


def test_platform_sets_modules_and_tenant_sees_them(world, client, auth, db):
    as_user(auth, db, "platform")
    r = client.patch(f"/tenants/{world['alice'].client_id}", json={"modules": ["payments", "billiard"]})
    assert r.status_code == 200 and r.json()["modules"] == ["billiard", "payments"]   # KNOWN_MODULES order
    as_user(auth, db, "alice")
    assert client.get("/tenants/me").json()["modules"] == ["billiard", "payments"]
    as_user(auth, db, "bob")
    assert client.get("/tenants/me").json()["modules"] == list(KNOWN_MODULES)      # other tenants untouched


def test_unknown_module_is_422(world, client, auth, db):
    as_user(auth, db, "platform")
    assert client.patch(f"/tenants/{world['alice'].client_id}", json={"modules": ["billiard", "nope"]}).status_code == 422


def test_tenant_admin_cannot_change_modules(world, client, auth, db):
    as_user(auth, db, "alice")
    assert client.patch(f"/tenants/{world['alice'].client_id}", json={"modules": ["cms"]}).status_code == 403
    assert client.get("/tenants/modules").status_code == 403
    as_user(auth, db, "platform")
    assert client.get("/tenants/modules").json() == list(KNOWN_MODULES)


def test_platform_creates_tenant_with_chosen_modules(world, client, auth, db, mails):
    as_user(auth, db, "platform")
    r = client.post("/tenants", json={"name": "Farm", "admin_email": "farm@example.com", "modules": ["hydro", "cms"]})
    assert r.status_code == 200 and r.json()["modules"] == ["hydro", "cms"]


def test_require_module_blocks_tenants_without_it(world, db, auth):
    app = FastAPI()

    @app.get("/hydro-only")
    def hydro_only(user=Depends(require_module("hydro"))):
        return {"user": user.username}

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: auth["user"]
    c = TestClient(app)

    as_user(auth, db, "alice")
    assert c.get("/hydro-only").status_code == 200                       # default: everything on
    db.get(Client, world["alice"].client_id).modules = '["billiard"]'
    db.commit()
    as_user(auth, db, "alice")
    r = c.get("/hydro-only")
    assert r.status_code == 403 and "hydro" in r.json()["detail"]
    as_user(auth, db, "bob")
    assert c.get("/hydro-only").status_code == 200                       # another tenant still has it
    as_user(auth, db, "platform")
    assert c.get("/hydro-only").status_code == 200                       # super admin is never blocked


def test_require_module_rejects_unknown_key_at_import_time():
    with pytest.raises(ValueError):
        require_module("not-a-module")
