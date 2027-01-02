# app/tests/conftest.py
# Tests must not depend on, or act on, the settings in .env: a developer's billing flags
# would change expected results, and real mail or API keys must never be used.
# This runs before any test imports the app.
import atexit
import os
import shutil
import tempfile

import dotenv

# Drop whatever .env (or a shell that sourced it) provides, then stop the app loading it.
for _name in dotenv.dotenv_values(dotenv.find_dotenv(usecwd=True)):
    os.environ.pop(_name, None)
for _name in list(os.environ):
    if _name.startswith(("BILLIARD_", "USE_MOCK_")) or _name == "DEFAULT_TENANT_MODULES":
        del os.environ[_name]
dotenv.load_dotenv = lambda *args, **kwargs: False

# Some code paths open their own sessions (mock sensor readings, startup seeding),
# so the whole run gets a temporary database.
_directory = tempfile.mkdtemp(prefix="farm-tests-")
atexit.register(shutil.rmtree, _directory, ignore_errors=True)
os.environ.update(
    DATABASE_URL=f"sqlite:///{_directory}/tests.db",
    SECRET_KEY="test-only",
    OPENAI_API_KEY="test",
    MAIL_USERNAME="test",
    MAIL_PASSWORD="test",
    MAIL_FROM="tests@example.com",
)

import app.init_db  # noqa: E402,F401  (loads every model)
from app.database import Base, engine  # noqa: E402

Base.metadata.create_all(engine)
