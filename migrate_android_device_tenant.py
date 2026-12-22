"""Idempotent migration: tenant ownership of Android devices.

Adds devices.client_id (nullable) and its index. Existing devices start without an owner, so only the platform
super admin sees them until assigned: PUT /devices/{serial}/tenant?client_id=...
Backs up SQLite first. Safe to run twice.
"""
import os
import shutil
from datetime import datetime

from sqlalchemy import inspect, text

from app.database import engine


def main():
    if engine.url.get_backend_name() == "sqlite" and engine.url.database and os.path.exists(engine.url.database):
        backup = f"{engine.url.database}.bak-{datetime.now():%Y%m%d%H%M%S}"
        shutil.copy2(engine.url.database, backup)
        print("backup:", backup)

    if "client_id" not in {c["name"] for c in inspect(engine).get_columns("devices")}:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE devices ADD COLUMN client_id VARCHAR"))
            conn.execute(text("CREATE INDEX ix_devices_client_id ON devices (client_id)"))
        print("added devices.client_id")
    print("done")


if __name__ == "__main__":
    main()
