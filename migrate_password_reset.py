# migrate_password_reset.py
# One-off, idempotent: moves the password reset tables to the hashed-code / reset-token design.
# The old password_reset_codes table (clear 6-digit codes, no expiry column) is dropped and recreated:
# its rows are 10-minute codes, so nothing of value is lost (users simply request a new code).
# Run once on existing databases:  python migrate_password_reset.py   (a fresh database gets it from init_db)
from sqlalchemy import inspect, text

import app.init_db  # noqa: F401  (registers every model)
from app.database import Base, engine
from app.user.models.password_reset import PasswordResetCode, PasswordResetToken


def main() -> None:
    insp = inspect(engine)
    if "password_reset_codes" in insp.get_table_names():
        columns = {c["name"] for c in insp.get_columns("password_reset_codes")}
        if "code_hash" not in columns:
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE password_reset_codes"))
            print("Dropped the old password_reset_codes table (clear-text codes).")
    Base.metadata.create_all(engine, tables=[PasswordResetCode.__table__, PasswordResetToken.__table__])
    print("password_reset_codes and password_reset_tokens are up to date.")


if __name__ == "__main__":
    main()
