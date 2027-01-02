# app/tests/signed_in.py
# A throwaway in-memory database with one signed-in farm admin, for tests that go through the real app.
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.init_db  # noqa: F401  (loads every model)
from app.database import Base, get_db
from app.user.models.client import Client
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.services import tenant_context
from app.user.utils.security import hash_password
from app.user.utils.token import create_access_token

CLIENT_ID = "test-client"


@contextmanager
def signed_in_app(api):
    """Points `api` at the in-memory database. Yields (Session, user_id, token)."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)

    with Session() as db:
        db.add(Client(id=CLIENT_ID, name="Test farm", is_active=True))
        role = Role(name="admin", display_name="Admin")
        user = User(client_id=CLIENT_ID, username="farmer", email="farmer@example.com",
                    hashed_password=hash_password("Passw0rd!x"))
        db.add_all([role, user])
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))
        db.commit()
        user_id = user.id
        token = create_access_token(tenant_context.login_claims(db, user))

    def session_per_request():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    previous = api.dependency_overrides.get(get_db)
    api.dependency_overrides[get_db] = session_per_request
    try:
        yield Session, user_id, token
    finally:
        if previous:
            api.dependency_overrides[get_db] = previous
        else:
            api.dependency_overrides.pop(get_db, None)
        engine.dispose()
