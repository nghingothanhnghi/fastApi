# The batch ownership migration must only assign what it can prove.
from datetime import date

import pytest
from sqlalchemy import create_engine, text

import app.init_db  # noqa: F401
import migrate_batch_ownership as migration
from app.database import Base


@pytest.fixture()
def legacy(tmp_path, monkeypatch):
    """A database from before the change: plant_batches has no client_id."""
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX ix_plant_batches_client_id"))
        conn.execute(text("ALTER TABLE plant_batches DROP COLUMN client_id"))
        conn.execute(text("INSERT INTO clients (id, name, is_active) VALUES ('A', 'Farm A', 1), ('B', 'Farm B', 1)"))
        for key, client in ((1, "A"), (2, "B"), (3, None), (4, "gone")):
            conn.execute(text("INSERT INTO devices_hydro (id, name, device_id, user_id, client_id) "
                              "VALUES (:i, 'd', :d, 1, :c)"), {"i": key, "d": f"esp{key}", "c": client})
        for batch, zone in ((1, 1), (2, 2), (3, 3), (4, 4), (5, None), (6, 99)):
            conn.execute(text("INSERT INTO plant_batches (id, zone_id, start_date) VALUES (:i, :z, :s)"),
                         {"i": batch, "z": zone, "s": str(date.today())})
    monkeypatch.setattr(migration, "engine", engine)
    return engine


def _owners(engine):
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT id, client_id FROM plant_batches ORDER BY id")).all())


def test_check_changes_nothing(legacy, capsys):
    assert migration.main(["--check"]) == 1
    assert not migration.has_column()
    out = capsys.readouterr().out
    assert "batches: 2 to fill, 4 without an owner." in out


def test_only_zone_owners_are_filled_and_reruns_are_safe(legacy):
    for _ in range(2):
        assert migration.main([]) == 0
        assert _owners(legacy) == {1: "A", 2: "B", 3: None, 4: None, 5: None, 6: None}


def test_manual_assignment(legacy):
    migration.main(["--assign", "5=B"])
    assert _owners(legacy)[5] == "B"
    for bad in ("5=nobody", "99=A", "1=B"):          # unknown organisation, unknown batch, not your zone
        with pytest.raises(SystemExit):
            migration.main(["--assign", bad])
    assert _owners(legacy)[1] in (None, "A")
