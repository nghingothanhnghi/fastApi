"""
One-off, idempotent: make products and CMS content belong to a tenant.

    python migrate_product_cms_tenant.py

- adds client_id to the product and CMS tables
- gives every existing row to the super admin's tenant (set PLATFORM_CLIENT_ID to choose another)
- SKUs, slugs, tag names and menu locations become unique per tenant instead of for everyone

Works on SQLite and PostgreSQL. BACK UP THE DATABASE FIRST and stop the API while it runs.
"""
import sys

from sqlalchemy import UniqueConstraint, inspect, text
from sqlalchemy.schema import CreateTable

import app.init_db  # noqa: F401  (registers every model)
from app.database import Base, SessionLocal, engine
from app.user.utils.tenant_scope import platform_client_id

TABLES = [
    "cms_categories", "cms_tags", "cms_media", "cms_posts", "cms_menus", "cms_menu_items",
    "products", "product_variants",
]


def _uniques(table):
    """The per-tenant unique constraints the model wants: {name: [columns]}."""
    return {c.name: [col.name for col in c.columns] for c in table.constraints
            if isinstance(c, UniqueConstraint) and "client_id" in [col.name for col in c.columns]}


def _is_done(conn, table):
    insp = inspect(conn)
    column = next((c for c in insp.get_columns(table.name) if c["name"] == "client_id"), None)
    if column is None or column["nullable"]:
        return False
    have = {u["name"] for u in insp.get_unique_constraints(table.name)}
    return set(_uniques(table)) <= have


def _add_and_fill(conn, table, client_id):
    if "client_id" not in {c["name"] for c in inspect(conn).get_columns(table.name)}:
        conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN client_id VARCHAR"))
    return conn.execute(
        text(f"UPDATE {table.name} SET client_id = :c WHERE client_id IS NULL"), {"c": client_id}
    ).rowcount


def _rebuild_sqlite(conn, table):
    """SQLite cannot drop a unique constraint, so the table is recreated from the model."""
    name, new = table.name, f"{table.name}__new"
    old_columns = [c["name"] for c in inspect(conn).get_columns(name)]
    unknown = set(old_columns) - set(table.columns.keys())
    if unknown:
        raise RuntimeError(f"{name} has columns the model does not know: {sorted(unknown)}; not touching it")
    ddl = str(CreateTable(table).compile(conn)).replace(f"CREATE TABLE {name} ", f"CREATE TABLE {new} ", 1)
    columns = ", ".join(conn.dialect.identifier_preparer.quote(c) for c in old_columns)  # "order" is reserved
    conn.execute(text(ddl))
    conn.execute(text(f"INSERT INTO {new} ({columns}) SELECT {columns} FROM {name}"))
    conn.execute(text(f"DROP TABLE {name}"))
    conn.execute(text(f"ALTER TABLE {new} RENAME TO {name}"))
    for index in table.indexes:
        index.create(conn)


def _alter_postgres(conn, table):
    name = table.name
    wanted = _uniques(table)
    old_single = [[c for c in cols if c != "client_id"] for cols in wanted.values()]
    insp = inspect(conn)
    for constraint in insp.get_unique_constraints(name):
        if constraint["column_names"] in old_single:
            conn.execute(text(f'ALTER TABLE {name} DROP CONSTRAINT "{constraint["name"]}"'))
    for index in inspect(conn).get_indexes(name):
        if index["unique"] and index["column_names"] in old_single:
            conn.execute(text(f'DROP INDEX "{index["name"]}"'))
    conn.execute(text(f"ALTER TABLE {name} ALTER COLUMN client_id SET NOT NULL"))
    have = {u["name"] for u in inspect(conn).get_unique_constraints(name)}
    for constraint_name, columns in wanted.items():
        if constraint_name not in have:
            conn.execute(text(f"ALTER TABLE {name} ADD CONSTRAINT {constraint_name} UNIQUE ({', '.join(columns)})"))
    existing = {i["name"] for i in inspect(conn).get_indexes(name)}
    for index in table.indexes:
        if index.name not in existing:
            index.create(conn)


def _report_packages(conn, client_id):
    """Packages of other tenants that include a product which is no longer theirs."""
    if not inspect(conn).has_table("billiard_package_items"):
        return
    rows = conn.execute(text(
        "SELECT p.client_id, p.name, pr.name FROM billiard_package_items i "
        "JOIN billiard_packages p ON p.id = i.package_id JOIN products pr ON pr.id = i.product_id "
        "WHERE p.client_id <> pr.client_id"
    )).fetchall()
    if rows:
        print("\nWARNING: these packages include products of another tenant. Edit them and pick the tenant's own products:")
        for tenant, package, product in rows:
            print(f"  tenant {tenant}: package '{package}' includes '{product}'")


def migrate(bind=engine, client_id=None):
    if client_id is None:
        with SessionLocal(bind=bind) as db:
            client_id = platform_client_id(db)
    if not client_id:
        sys.exit("No super admin found. Create one first, or set PLATFORM_CLIENT_ID.")
    print(f"Existing products and CMS content go to tenant {client_id}")

    sqlite = bind.dialect.name == "sqlite"
    with bind.connect() as conn:
        if sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")  # only works outside a transaction
            conn.commit()
        with conn.begin():  # all or nothing
            if sqlite:
                conn.exec_driver_sql("BEGIN")  # pysqlite would otherwise commit each DDL statement
            for name in TABLES:
                table = Base.metadata.tables[name]
                if not inspect(conn).has_table(name):
                    table.create(conn)
                    print(f"  {name}: created")
                elif _is_done(conn, table):
                    print(f"  {name}: already done")
                else:
                    rows = _add_and_fill(conn, table, client_id)
                    (_rebuild_sqlite if sqlite else _alter_postgres)(conn, table)
                    print(f"  {name}: {rows} existing rows assigned")
            _report_packages(conn, client_id)
    print("Done.")


if __name__ == "__main__":
    migrate()
