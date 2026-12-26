"""Idempotent schema migration for tenant custom domains.

Run once before deploying the tenant-domain API against an existing database:

    python migrate_tenant_domains.py

For SQLite, the script makes a timestamped copy of the database first.  It is
safe to run repeatedly and works for SQLite and PostgreSQL.
"""
import os
import shutil
from datetime import datetime

from sqlalchemy import inspect

from app.database import Base, engine
from app.user.models.client import Client  # noqa: F401 - resolves the foreign key target
from app.user.models.tenant_domain import TenantDomain


def _backup_sqlite() -> None:
    if engine.url.get_backend_name() != "sqlite" or not engine.url.database:
        return
    database_path = engine.url.database
    if not os.path.exists(database_path):
        return
    backup_path = f"{database_path}.bak-{datetime.now():%Y%m%d%H%M%S}"
    shutil.copy2(database_path, backup_path)
    print("backup:", backup_path)


def main() -> None:
    _backup_sqlite()

    # New deployments and deployed databases take the same path.  ``checkfirst``
    # keeps the operation idempotent and also creates the partial primary-domain
    # index declared on the model.
    Base.metadata.create_all(engine, tables=[TenantDomain.__table__], checkfirst=True)

    inspector = inspect(engine)
    columns = {column["name"] for column in inspector.get_columns("tenant_domains")}
    required = {
        "id", "client_id", "hostname", "status", "verification_token",
        "is_primary", "verified_at", "created_at", "updated_at",
    }
    missing = required - columns
    if missing:
        raise RuntimeError(f"tenant_domains was created without required columns: {sorted(missing)}")
    print("tenant_domains migration complete")


if __name__ == "__main__":
    main()
