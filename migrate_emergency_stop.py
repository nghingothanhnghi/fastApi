"""Idempotent schema migration for the organisation emergency stop.

    python migrate_emergency_stop.py

Only creates new tables. For SQLite a timestamped copy of the database is made first.
"""
import os
import shutil
from datetime import datetime

from sqlalchemy import inspect

import app.init_db  # noqa: F401 - registers every model
from app.database import Base, engine
from app.hydro_system.models.emergency_stop import (
    HydroDeviceHeartbeat, HydroEmergencyStop, HydroEmergencyStopResult,
)

TABLES = [HydroEmergencyStop.__table__, HydroEmergencyStopResult.__table__, HydroDeviceHeartbeat.__table__]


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
    Base.metadata.create_all(engine, tables=TABLES, checkfirst=True)
    missing = {t.name for t in TABLES} - set(inspect(engine).get_table_names())
    if missing:
        raise RuntimeError(f"tables not created: {sorted(missing)}")
    print("emergency stop migration complete")


if __name__ == "__main__":
    main()
