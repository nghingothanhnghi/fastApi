"""Idempotent migration: index for the manager sessions list (GET /sessions).

Adds the index ix_table_sessions_status_payment_end on table_sessions (status, payment_state, end_time).
No data changes. Backs up SQLite first. Safe to run twice.
"""
import os
import shutil
from datetime import datetime

from sqlalchemy import inspect, text

from app.database import engine

INDEX = "ix_table_sessions_status_payment_end"


def main():
    if engine.url.get_backend_name() == "sqlite" and engine.url.database and os.path.exists(engine.url.database):
        backup = f"{engine.url.database}.bak-{datetime.now():%Y%m%d%H%M%S}"
        shutil.copy2(engine.url.database, backup)
        print("backup:", backup)

    if INDEX not in {i["name"] for i in inspect(engine).get_indexes("table_sessions")}:
        with engine.begin() as conn:
            conn.execute(text(f"CREATE INDEX {INDEX} ON table_sessions (status, payment_state, end_time)"))
        print("created", INDEX)
    print("done")


if __name__ == "__main__":
    main()
