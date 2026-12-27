#!/usr/bin/env python3
"""migrate_memberships.py  (Phase 2 steps 1-3)

Run from the project root, BEFORE starting the new code (the Role model needs the new columns):

    python migrate_memberships.py            # add tables/columns, then backfill from users + user_roles
    python migrate_memberships.py --check    # read-only: report differences, exit 1 when there are any

Idempotent. users.client_id and user_roles are not modified. Home-tenant memberships are made to match them
exactly, so run it again after a rollback to older code. SQLite databases are copied first.
"""
import os
import shutil
import sys
from datetime import datetime

from sqlalchemy import inspect, select, text

import app.init_db  # noqa: F401  (registers every model)
from app.database import Base, engine
from app.user.models.membership import Membership, MembershipRole, ensure_membership
from app.user.models.user import User
from app.user.models.user_role import UserRole

USERS, USER_ROLES = User.__table__, UserRole.__table__
MEMBERSHIPS, MEMBERSHIP_ROLES = Membership.__table__, MembershipRole.__table__


def _backup_sqlite() -> None:
    path = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not path or not os.path.exists(path):
        return
    backup = f"{path}.bak-{datetime.now():%Y%m%d%H%M%S}"
    with engine.connect() as conn:                       # fold the WAL into the file before copying it
        conn.exec_driver_sql("PRAGMA wal_checkpoint(FULL)")
    shutil.copy2(path, backup)
    print("backup:", backup)


def _upgrade_schema() -> None:
    Base.metadata.create_all(engine, tables=[MEMBERSHIPS, MEMBERSHIP_ROLES], checkfirst=True)
    existing = {c["name"] for c in inspect(engine).get_columns("roles")}
    with engine.begin() as conn:
        if "scope" not in existing:
            conn.execute(text("ALTER TABLE roles ADD COLUMN scope VARCHAR(20) NOT NULL DEFAULT 'tenant'"))
            print("roles: added scope")
        if "client_id" not in existing:
            conn.execute(text("ALTER TABLE roles ADD COLUMN client_id VARCHAR"))
            print("roles: added client_id")
        conn.execute(text("UPDATE roles SET scope = 'platform' WHERE name = 'super_admin'"))


def _expected(conn) -> set:
    """(user_id, client_id, role_id or None) as the legacy tables say it."""
    query = select(USERS.c.id, USERS.c.client_id, USER_ROLES.c.role_id).select_from(
        USERS.outerjoin(USER_ROLES, USER_ROLES.c.user_id == USERS.c.id)
    )
    return {tuple(row) for row in conn.execute(query)}


def _actual(conn) -> set:
    """The same shape from the new tables, limited to home tenants and to memberships of deleted users."""
    query = select(MEMBERSHIPS.c.user_id, MEMBERSHIPS.c.client_id, MEMBERSHIP_ROLES.c.role_id).select_from(
        MEMBERSHIPS.outerjoin(MEMBERSHIP_ROLES, MEMBERSHIP_ROLES.c.membership_id == MEMBERSHIPS.c.id)
        .outerjoin(USERS, USERS.c.id == MEMBERSHIPS.c.user_id)
    ).where((USERS.c.id.is_(None)) | (USERS.c.client_id == MEMBERSHIPS.c.client_id))
    return {tuple(row) for row in conn.execute(query)}


def differences(conn) -> tuple[set, set]:
    """(missing from memberships, extra in memberships)."""
    expected, actual = _expected(conn), _actual(conn)
    return expected - actual, actual - expected


def backfill(conn) -> None:
    missing, extra = differences(conn)
    for user_id, client_id, role_id in extra:
        if role_id is None:
            continue
        own = select(MEMBERSHIPS.c.id).where(MEMBERSHIPS.c.user_id == user_id, MEMBERSHIPS.c.client_id == client_id)
        conn.execute(MEMBERSHIP_ROLES.delete().where(
            MEMBERSHIP_ROLES.c.role_id == role_id, MEMBERSHIP_ROLES.c.membership_id.in_(own)
        ))
    # memberships of users that no longer exist
    orphans = select(MEMBERSHIPS.c.id).where(~MEMBERSHIPS.c.user_id.in_(select(USERS.c.id)))
    conn.execute(MEMBERSHIP_ROLES.delete().where(MEMBERSHIP_ROLES.c.membership_id.in_(orphans)))
    conn.execute(MEMBERSHIPS.delete().where(~MEMBERSHIPS.c.user_id.in_(select(USERS.c.id))))

    assignments = {(r.user_id, r.role_id): r for r in conn.execute(select(USER_ROLES))}
    for user_id, client_id, role_id in missing:
        membership_id = ensure_membership(conn, user_id, client_id)
        if role_id is None:
            continue
        old = assignments[(user_id, role_id)]
        conn.execute(MEMBERSHIP_ROLES.insert().values(
            membership_id=membership_id, role_id=role_id, assigned_by=old.assigned_by, assigned_at=old.assigned_at
        ))


def main(check_only: bool) -> int:
    if not check_only:
        _backup_sqlite()
        _upgrade_schema()
        with engine.begin() as conn:                     # one transaction: all of the backfill or none of it
            backfill(conn)
    elif not inspect(engine).has_table("memberships"):
        print("memberships does not exist yet: run python migrate_memberships.py")
        return 1
    with engine.connect() as conn:
        missing, extra = differences(conn)
    for label, rows in (("missing", missing), ("extra", extra)):
        for user_id, client_id, role_id in sorted(rows, key=str):
            print(f"{label}: user {user_id}, tenant {client_id}, role {role_id}")
    print(f"memberships: {len(missing)} missing, {len(extra)} extra.")
    return 1 if missing or extra else 0


if __name__ == "__main__":
    sys.exit(main(check_only="--check" in sys.argv))
