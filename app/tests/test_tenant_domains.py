import pytest
import os
import subprocess
import sys
from pathlib import Path
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401 - registers models with Base
from app.database import Base
from app.user.models.client import Client
from app.user.services.tenant_domain_service import TenantDomainService, normalize_hostname

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture()
def tenants(db):
    db.add_all([Client(id="a", name="Tenant A"), Client(id="b", name="Tenant B")])
    db.commit()


def test_normalize_hostname_rejects_ips_and_normalizes_port():
    assert normalize_hostname("Farm-A.Example.Test.:443") == "farm-a.example.test"
    with pytest.raises(ValueError):
        normalize_hostname("127.0.0.1")


def test_domains_are_isolated_by_tenant(db, tenants):
    service = TenantDomainService(txt_lookup=lambda _: ())
    domain = service.create(db, "a", "Farm-A.Example.Test.")
    assert domain.hostname == "farm-a.example.test"
    assert service.list_for_tenant(db, "a") == [domain]
    assert service.list_for_tenant(db, "b") == []
    with pytest.raises(Exception) as missing:
        service.get_for_tenant(db, "b", domain.id)
    assert getattr(missing.value, "status_code", None) == 404


def test_verification_and_primary_rules(db):
    service = TenantDomainService(txt_lookup=lambda _: ())
    first = service.create(db, "a", "farm-a.example.test")
    with pytest.raises(Exception) as unverified:
        service.update(db, first, is_primary=True, enabled=None)
    assert getattr(unverified.value, "status_code", None) == 422

    expected = service.expected_value(first)
    service.txt_lookup = lambda _: [expected]
    active = service.verify(db, first)
    assert active.status == "active"
    assert service.update(db, active, is_primary=True, enabled=None).is_primary is True

    second = service.create(db, "a", "www.farm-a.example.test")
    service.txt_lookup = lambda _: [service.expected_value(second)]
    second = service.verify(db, second)
    second = service.update(db, second, is_primary=True, enabled=None)
    db.refresh(active)
    assert second.is_primary is True and active.is_primary is False


def test_migration_creates_tenant_domains_on_an_existing_database(tmp_path):
    path = tmp_path / "old.db"
    old = create_engine(f"sqlite:///{path}")
    with old.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE clients (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL)")
    old.dispose()

    environment = {**os.environ, "DATABASE_URL": f"sqlite:///{path}"}
    for _ in range(2):
        result = subprocess.run(
            [sys.executable, "migrate_tenant_domains.py"], cwd=REPO, env=environment,
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr

    check = create_engine(f"sqlite:///{path}")
    try:
        assert "tenant_domains" in inspect(check).get_table_names()
        columns = {column["name"] for column in inspect(check).get_columns("tenant_domains")}
        assert {"client_id", "hostname", "status", "verification_token", "is_primary"} <= columns
    finally:
        check.dispose()

