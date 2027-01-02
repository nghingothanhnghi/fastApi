# app/tests/conftest.py
# Tests must never touch the database in .env. Some code paths open their own sessions
# (mock sensor readings, startup seeding), so the whole run gets a temporary database.
# This runs before any test imports the app; load_dotenv() does not override it.
import atexit
import os
import shutil
import tempfile

_directory = tempfile.mkdtemp(prefix="farm-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_directory}/tests.db"
atexit.register(shutil.rmtree, _directory, ignore_errors=True)

import app.init_db  # noqa: E402,F401  (loads every model)
from app.database import Base, engine  # noqa: E402

Base.metadata.create_all(engine)
