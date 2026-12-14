# app/user/models/invite.py
# Invitation of a staff member into one tenant. The token is only ever stored as a SHA-256 hash.
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String

from app.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class UserInvite(Base):
    __tablename__ = "user_invites"

    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String, index=True, nullable=False)       # the tenant the person will join
    email = Column(String, index=True, nullable=False)           # normalised (lower case)
    role_name = Column(String, nullable=False)                   # role granted on acceptance
    token_hash = Column(String(64), unique=True, nullable=False)
    invited_by_id = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_now, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
