# Phase 2 steps 1-3: memberships mirror users.client_id + user_roles, and the migration backfills them.
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401
import migrate_memberships as migration
from app.database import Base
from app.user.models.membership import Membership, MembershipRole
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.services.role_service import RoleService


@pytest.fixture()
def engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    yield engine
    engine.dispose()


@pytest.fixture()
def db(engine):
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    RoleService(session).create_default_roles()
    yield session
    session.close()


def _user(db, name, client_id="c1"):
    user = User(client_id=client_id, username=name, email=f"{name}@example.com", hashed_password="x")
    db.add(user)
    db.commit()
    return user


def _role(db, name):
    return db.scalar(select(Role).where(Role.name == name))


def _rows(db):
    query = select(Membership.user_id, Membership.client_id, MembershipRole.role_id).outerjoin(
        MembershipRole, MembershipRole.membership_id == Membership.id
    )
    return {tuple(r) for r in db.execute(query)}


def test_only_super_admin_is_platform_scoped(db):
    assert {r.name for r in db.scalars(select(Role)) if r.scope == "platform"} == {"super_admin"}


def test_new_user_and_role_changes_are_mirrored(db):
    user, admin = _user(db, "a"), _role(db, "admin")
    assert _rows(db) == {(user.id, "c1", None)}

    service = RoleService(db)
    service.assign_role_to_user(user.id, admin.id)
    assert _rows(db) == {(user.id, "c1", admin.id)}

    assert service.remove_role_from_user(user.id, admin.id)
    assert _rows(db) == {(user.id, "c1", None)}


def test_rolled_back_writes_leave_nothing(db):
    db.add(User(client_id="c1", username="r", email="r@example.com", hashed_password="x"))
    db.flush()
    db.rollback()
    assert _rows(db) == set()


def test_deleting_a_user_or_role_cleans_up(db):
    user, other = _user(db, "a"), _user(db, "b")
    custom = Role(name="vip", display_name="VIP")
    db.add(custom)
    db.commit()
    for u in (user, other):
        db.add(UserRole(user_id=u.id, role_id=custom.id))
    db.commit()

    db.delete(user)
    db.commit()
    assert _rows(db) == {(other.id, "c1", custom.id)}

    db.delete(custom)
    db.commit()
    assert _rows(db) == {(other.id, "c1", None)}


def test_backfill_repairs_drift_and_is_repeatable(db, engine):
    user, plain, admin, member = _user(db, "a"), _user(db, "b", "c2"), _role(db, "admin"), _role(db, "user")
    db.add(UserRole(user_id=user.id, role_id=admin.id, assigned_by=plain.id))
    db.commit()
    expected = {(user.id, "c1", admin.id), (plain.id, "c2", None)}
    # Writes that bypass the ORM, as old code or a manual fix would.
    db.execute(text("DELETE FROM membership_roles"))
    db.execute(text("DELETE FROM memberships"))
    db.execute(text("INSERT INTO memberships (user_id, client_id) VALUES (999, 'gone'), (:u, 'c2')"), {"u": plain.id})
    db.execute(text("INSERT INTO membership_roles (membership_id, role_id) SELECT id, :r FROM memberships WHERE user_id = :u"),
               {"r": member.id, "u": plain.id})
    db.commit()

    for _ in range(2):
        with engine.begin() as conn:
            migration.backfill(conn)
        with engine.connect() as conn:
            assert migration.differences(conn) == (set(), set())
        assert _rows(db) == expected
    assert db.scalar(select(MembershipRole.assigned_by)) == plain.id


def test_migration_upgrades_an_old_database(engine, monkeypatch):
    with engine.begin() as conn:                         # the schema before this change
        Base.metadata.create_all(conn)
        conn.execute(text("DROP TABLE membership_roles"))
        conn.execute(text("DROP TABLE memberships"))
        conn.execute(text("ALTER TABLE roles DROP COLUMN scope"))
        conn.execute(text("ALTER TABLE roles DROP COLUMN client_id"))
        conn.execute(text("INSERT INTO roles (id, name, display_name, is_active, is_system_role) "
                          "VALUES (1, 'super_admin', 'S', 1, 1), (2, 'admin', 'A', 1, 1)"))
        conn.execute(text("INSERT INTO users (id, client_id, username, email, hashed_password, is_active) "
                          "VALUES (1, 'c1', 'a', 'a@example.com', 'x', 1)"))
        conn.execute(text("INSERT INTO user_roles (user_id, role_id) VALUES (1, 1), (1, 2)"))
    monkeypatch.setattr(migration, "engine", engine)

    assert migration.main(check_only=True) == 1
    assert migration.main(check_only=False) == 0
    assert migration.main(check_only=False) == 0
    assert migration.main(check_only=True) == 0
    with engine.connect() as conn:
        assert dict(conn.execute(text("SELECT name, scope FROM roles")).all()) == {"super_admin": "platform", "admin": "tenant"}
        assert conn.execute(text("SELECT COUNT(*) FROM memberships")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM membership_roles")).scalar() == 2
