#!/usr/bin/env python3
"""migrate_multitenant.py

One-off, idempotent. Run once on an existing database, from the project root:

    python migrate_multitenant.py                   # create tables + a tenant row for every existing client_id
    python migrate_multitenant.py --promote-owners  # also give the ADMIN role to the owner of a tenant that has no admin

What it does
  1. Creates the `clients` and `user_invites` tables (nothing else is changed or dropped).
  2. For every distinct users.client_id without a tenant row, creates one. The tenant id IS the client_id, so no user
     row is rewritten. Name = "<first username>'s tenant", owner = the oldest user of that client_id. Rename it later
     with PUT /tenants/me (tenant admin) or PATCH /tenants/{id} (platform super admin).
  3. Reports tenants that have no active admin (nobody could invite staff there).
"""
import sys

from sqlalchemy import inspect, text

import app.init_db  # noqa: F401  (registers every model)
from app.database import Base, SessionLocal, engine
from app.user.enums.role_enum import RoleEnum
from app.user.models.client import Client
from app.user.models.invite import UserInvite
from app.user.models.role import Role
from app.user.models.user import User
from app.user.utils.tenant import KNOWN_MODULES, dump_modules
from app.user.models.user_role import UserRole


def main(promote_owners: bool) -> None:
    Base.metadata.create_all(engine, tables=[Client.__table__, UserInvite.__table__])
    # `clients` may already exist from an earlier run of this script: add the modules column when it is missing.
    if "modules" not in {c["name"] for c in inspect(engine).get_columns("clients")}:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE clients ADD COLUMN modules TEXT"))
        print("clients: added the modules column.")
    db = SessionLocal()
    try:
        known = {cid for (cid,) in db.query(Client.id)}
        created = 0
        for (cid,) in db.query(User.client_id).distinct():
            if cid in known:
                continue
            owner = db.query(User).filter(User.client_id == cid).order_by(User.id).first()
            db.add(Client(id=cid, name=f"{owner.username}'s tenant", is_active=True, owner_user_id=owner.id,
                          modules=dump_modules(KNOWN_MODULES)))
            created += 1
        db.commit()
        print(f"clients: {created} created, {len(known)} already existed.")
        backfilled = db.query(Client).filter(Client.modules.is_(None)).update({Client.modules: dump_modules(KNOWN_MODULES)})
        db.commit()
        if backfilled:
            print(f"clients: {backfilled} tenants had no module list; enabled all modules for them (change with PATCH /tenants/{{id}}).")

        admin_roles = {r.id: r.name for r in db.query(Role).filter(Role.name.in_([RoleEnum.ADMIN.value, RoleEnum.SUPER_ADMIN.value]))}
        admin_role_id = next((rid for rid, name in admin_roles.items() if name == RoleEnum.ADMIN.value), None)
        for tenant in db.query(Client).all():
            has_admin = (
                db.query(User.id).join(UserRole, UserRole.user_id == User.id)
                .filter(User.client_id == tenant.id, User.is_active.is_(True), UserRole.role_id.in_(list(admin_roles) or [-1]))
                .first()
            )
            if has_admin:
                continue
            print(f"WARNING: tenant '{tenant.name}' ({tenant.id}) has no active admin.")
            if promote_owners and admin_role_id and tenant.owner_user_id:
                db.add(UserRole(user_id=tenant.owner_user_id, role_id=admin_role_id, assigned_by=tenant.owner_user_id))
                print("  -> gave the ADMIN role to its owner.")
        db.commit()
    finally:
        db.close()
    print("Multi-tenant tables are up to date.")


if __name__ == "__main__":
    main(promote_owners="--promote-owners" in sys.argv)
