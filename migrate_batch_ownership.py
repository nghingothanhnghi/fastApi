#!/usr/bin/env python3
"""migrate_batch_ownership.py

Adds plant_batches.client_id and records which organisation owns each batch.
Run from the project root, BEFORE starting the new code:

    python migrate_batch_ownership.py --check              # read-only report, changes nothing
    python migrate_batch_ownership.py                      # add the column and fill what can be proven
    python migrate_batch_ownership.py --assign 7=CLIENT_ID # set an owner by hand (repeatable)

A batch gets an owner only from its zone: the zone's device must belong to an existing organisation.
Everything else stays empty, is listed with the reason, and is visible to System Administrators only
until assigned. Nothing is guessed. Idempotent; SQLite databases are copied first.
"""
import os
import shutil
import sys
from datetime import datetime

from sqlalchemy import inspect, text

import app.init_db  # noqa: F401  (registers every model)
from app.database import engine


def _backup_sqlite() -> None:
    path = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not path or not os.path.exists(path):
        print("take a database backup first if you have not")
        return
    backup = f"{path}.bak-{datetime.now():%Y%m%d%H%M%S}"
    with engine.connect() as conn:                       # fold the WAL into the file before copying it
        conn.exec_driver_sql("PRAGMA wal_checkpoint(FULL)")
    shutil.copy2(path, backup)
    print("backup:", backup)


def has_column() -> bool:
    return "client_id" in {c["name"] for c in inspect(engine).get_columns("plant_batches")}


def add_column() -> None:
    with engine.begin() as conn:
        if not has_column():
            conn.execute(text("ALTER TABLE plant_batches ADD COLUMN client_id VARCHAR"))
            print("plant_batches: added client_id")
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_plant_batches_client_id ON plant_batches (client_id)"))


def _hints(conn, batch_id: int) -> str:
    """Other records that point at the batch. Shown to help a person decide, never applied."""
    if not inspect(engine).has_table("ai_vision_plants"):
        return ""
    rows = conn.execute(text("SELECT DISTINCT client_id FROM ai_vision_plants "
                             "WHERE hydro_batch_id = :b AND client_id IS NOT NULL"), {"b": batch_id})
    found = [r[0] for r in rows]
    return f" (vision plants of {', '.join(found)} link to it)" if found else ""


def plan(conn):
    """([(batch_id, client_id)] that can be proven, [(batch_id, reason)] that cannot)."""
    owner_column = "b.client_id" if has_column() else "NULL"
    rows = conn.execute(text(f"""
        SELECT b.id, b.zone_id, {owner_column} AS owner, d.id AS device, d.client_id AS device_client,
               c.id AS client
        FROM plant_batches b
        LEFT JOIN devices_hydro d ON d.id = b.zone_id
        LEFT JOIN clients c ON c.id = d.client_id
        ORDER BY b.id""")).mappings().all()
    proven, unresolved = [], []
    for row in rows:
        if row["client"] is not None:
            if row["owner"] != row["client"]:            # the zone always wins
                proven.append((row["id"], row["client"]))
            continue
        if row["owner"] is not None:
            continue                                     # assigned earlier
        if row["zone_id"] is None:
            reason = "has no zone"
        elif row["device"] is None:
            reason = f"zone {row['zone_id']} no longer exists"
        else:
            reason = f"zone {row['zone_id']} belongs to no known organisation"
        unresolved.append((row["id"], reason + _hints(conn, row["id"])))
    return proven, unresolved


def assign(conn, batch_id: int, client_id: str) -> None:
    if not conn.execute(text("SELECT 1 FROM clients WHERE id = :c"), {"c": client_id}).first():
        raise SystemExit(f"no organisation with id {client_id!r}")
    row = conn.execute(text("SELECT d.client_id FROM plant_batches b "
                            "LEFT JOIN devices_hydro d ON d.id = b.zone_id WHERE b.id = :b"), {"b": batch_id}).first()
    if row is None:
        raise SystemExit(f"no batch with id {batch_id}")
    if row[0] and row[0] != client_id:
        raise SystemExit(f"batch {batch_id} sits on a zone of organisation {row[0]!r}; move the device or batch first")
    conn.execute(text("UPDATE plant_batches SET client_id = :c WHERE id = :b"), {"c": client_id, "b": batch_id})
    print(f"batch {batch_id} -> {client_id}")


def parse_assignments(argv):
    pairs = []
    for i, arg in enumerate(argv):
        if arg == "--assign":
            batch, sep, client = (argv[i + 1] if i + 1 < len(argv) else "").partition("=")
            if not sep or not batch.isdigit() or not client:
                raise SystemExit("usage: --assign BATCH_ID=CLIENT_ID")
            pairs.append((int(batch), client))
    return pairs


def main(argv) -> int:
    check_only = "--check" in argv
    assignments = parse_assignments(argv)
    if check_only and assignments:
        raise SystemExit("--check changes nothing; run --assign without it")
    if not check_only:
        _backup_sqlite()
        add_column()
        with engine.begin() as conn:                     # one transaction
            for batch_id, client_id in assignments:
                assign(conn, batch_id, client_id)
            for batch_id, client_id in plan(conn)[0]:
                conn.execute(text("UPDATE plant_batches SET client_id = :c WHERE id = :b"),
                             {"c": client_id, "b": batch_id})
                print(f"batch {batch_id} -> {client_id} (from its zone)")
    with engine.connect() as conn:
        proven, unresolved = plan(conn)
    for batch_id, client_id in proven:
        print(f"would set: batch {batch_id} -> {client_id}")
    for batch_id, reason in unresolved:
        print(f"no owner: batch {batch_id} {reason}")
    print(f"batches: {len(proven)} to fill, {len(unresolved)} without an owner.")
    return 1 if check_only and (proven or unresolved) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
