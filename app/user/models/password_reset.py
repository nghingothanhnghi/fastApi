# app/user/models/password_reset.py
# Two short-lived tables for the 3-step password reset:
#   password_reset_codes   the 6-digit code mailed to the user (stored only as an HMAC, never in clear)
#   password_reset_tokens  the single-use token handed out after the code was verified (stored only as a SHA-256)
# Rows are never reused: a row is "dead" once consumed_at is set or expires_at has passed.
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String

from app.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PasswordResetCode(Base):
    __tablename__ = "password_reset_codes"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, nullable=False, index=True)            # normalised: stripped + lower-case
    code_hash = Column(String(64), nullable=False)                 # HMAC-SHA256 hex, bound to the email
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)   # set on success OR when replaced by a newer code


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    email = Column(String, nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)   # SHA-256 hex of the raw token
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)
