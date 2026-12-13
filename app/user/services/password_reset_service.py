# app/user/services/password_reset_service.py
# Business rules of the 3-step password reset. No HTTP and no e-mail here (the router sends the mail),
# so every rule can be tested directly. The service commits, because each step is one atomic unit.
#
#   request_code   -> returns the clear code to mail, or None (unknown/inactive e-mail, cooldown, hourly cap)
#   verify_code    -> checks code, expiry and attempt limit; consumes the code; returns a single-use reset token
#   confirm_password -> consumes the token and changes the password in ONE transaction
#
# Secrets: the code is stored as HMAC-SHA256(SECRET_KEY, email + code); the token as SHA-256 of 256 random bits.
# Nothing here logs or prints a code or a token.
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.user.models.password_reset import PasswordResetCode, PasswordResetToken
from app.user.models.user import User
from app.user.utils.security import hash_password
from app.user.utils.token import SECRET_KEY

CODE_TTL = timedelta(minutes=int(os.getenv("PASSWORD_RESET_CODE_MINUTES", "10")))     # 5 to 10 minutes
TOKEN_TTL = timedelta(minutes=int(os.getenv("PASSWORD_RESET_TOKEN_MINUTES", "10")))
MAX_ATTEMPTS = int(os.getenv("PASSWORD_RESET_MAX_ATTEMPTS", "5"))                      # wrong guesses per code
RESEND_COOLDOWN = timedelta(seconds=int(os.getenv("PASSWORD_RESET_RESEND_SECONDS", "60")))
MAX_REQUESTS_PER_HOUR = int(os.getenv("PASSWORD_RESET_MAX_PER_HOUR", "5"))             # codes per e-mail per hour


def _run(db: Session, stmt):
    """Run a bulk UPDATE/DELETE in the database only. The WHERE (consumed_at IS NULL, attempts < max, expiry)
    is what enforces single use and limits, and it must not be re-evaluated in Python against session objects
    (their datetimes may be naive or aware depending on the database, which raises TypeError)."""
    return db.execute(stmt, execution_options={"synchronize_session": False})


class PasswordResetError(Exception):
    """A code or token is wrong, expired, used or locked. One type on purpose: the caller must not learn which."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    """SQLite returns naive datetimes (stored as UTC); PostgreSQL returns aware ones."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _hash_code(email: str, code: str) -> str:
    # A 6-digit code has only 10^6 values, so a plain hash would be brute-forced in milliseconds if the table
    # leaked. The HMAC key lives outside the database; binding the e-mail stops a hash being replayed elsewhere.
    return hmac.new(SECRET_KEY.encode(), f"reset-code:{email}:{code}".encode(), hashlib.sha256).hexdigest()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()   # the token is 256 random bits: no key or salt needed


class PasswordResetService:

    # ------------------------------------------------------------------ step 1
    @staticmethod
    def request_code(db: Session, email: str) -> Optional[str]:
        """Create a code for an active user. Returns the clear code to send, or None when nothing must be sent.
        The caller answers the same way in every case, so the response never reveals which one happened."""
        email = normalize_email(email)
        user = db.scalar(select(User).where(func.lower(User.email) == email, User.is_active.is_(True)))
        if user is None:
            return None

        now = _now()
        recent = [
            _aware(t) for t in db.scalars(
                select(PasswordResetCode.created_at).where(
                    PasswordResetCode.email == email, PasswordResetCode.created_at >= now - timedelta(hours=1)
                )
            )
        ]
        if recent and max(recent) > now - RESEND_COOLDOWN:      # resend cooldown
            return None
        if len(recent) >= MAX_REQUESTS_PER_HOUR:                # hourly cap
            return None

        # Only the newest code is valid: kill every earlier one.
        _run(db, 
            update(PasswordResetCode)
            .where(PasswordResetCode.email == email, PasswordResetCode.consumed_at.is_(None))
            .values(consumed_at=now)
        )
        code = f"{secrets.randbelow(10 ** 6):06d}"
        db.add(PasswordResetCode(
            email=email, code_hash=_hash_code(email, code), created_at=now, expires_at=now + CODE_TTL,
        ))
        db.commit()
        return code

    # ------------------------------------------------------------------ step 2
    @staticmethod
    def verify_code(db: Session, email: str, code: str) -> tuple[str, int]:
        """Check the code and, if right, consume it and return (reset_token, seconds_valid).
        Raises PasswordResetError for unknown e-mail, wrong/expired/used code and too many attempts alike."""
        email = normalize_email(email)
        now = _now()
        row = db.scalar(
            select(PasswordResetCode)
            .where(PasswordResetCode.email == email, PasswordResetCode.consumed_at.is_(None))
            .order_by(PasswordResetCode.id.desc())
            .limit(1)
        )
        if row is None or _aware(row.expires_at) <= now:
            raise PasswordResetError()

        # Count the attempt BEFORE comparing, atomically, so parallel guesses cannot exceed the limit.
        counted = _run(db, 
            update(PasswordResetCode)
            .where(PasswordResetCode.id == row.id, PasswordResetCode.attempts < MAX_ATTEMPTS,
                   PasswordResetCode.consumed_at.is_(None))
            .values(attempts=PasswordResetCode.attempts + 1)
        ).rowcount
        db.commit()                                              # the attempt is kept even when the guess is wrong
        if counted != 1:
            raise PasswordResetError()

        if not hmac.compare_digest(row.code_hash, _hash_code(email, code)):
            raise PasswordResetError()

        user = db.scalar(select(User).where(func.lower(User.email) == email, User.is_active.is_(True)))
        if user is None:
            raise PasswordResetError()

        # Invalidate the code (single use). If a parallel request already consumed it, this one loses.
        consumed = _run(db, 
            update(PasswordResetCode)
            .where(PasswordResetCode.id == row.id, PasswordResetCode.consumed_at.is_(None))
            .values(consumed_at=now)
        ).rowcount
        if consumed != 1:
            db.rollback()
            raise PasswordResetError()

        # One live token per user: a new verification replaces any earlier token.
        _run(db, 
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user.id, PasswordResetToken.consumed_at.is_(None))
            .values(consumed_at=now)
        )
        token = secrets.token_urlsafe(32)
        db.add(PasswordResetToken(
            user_id=user.id, email=email, token_hash=_hash_token(token), created_at=now, expires_at=now + TOKEN_TTL,
        ))
        db.commit()
        return token, int(TOKEN_TTL.total_seconds())

    # ------------------------------------------------------------------ step 3
    @staticmethod
    def confirm_password(db: Session, reset_token: str, new_password: str) -> None:
        """Consume the token and set the new password in one transaction (both happen or neither)."""
        now = _now()
        row = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == _hash_token(reset_token)))
        if row is None or row.consumed_at is not None or _aware(row.expires_at) <= now:
            raise PasswordResetError()

        try:
            claimed = _run(db,                                 # single use, safe against parallel requests
                update(PasswordResetToken)
                .where(PasswordResetToken.id == row.id, PasswordResetToken.consumed_at.is_(None),
                       PasswordResetToken.expires_at > now)
                .values(consumed_at=now)
            ).rowcount
            if claimed != 1:
                raise PasswordResetError()

            user = db.scalar(select(User).where(User.id == row.user_id, User.is_active.is_(True)))
            if user is None:
                raise PasswordResetError()
            user.hashed_password = hash_password(new_password)

            # Everything else that could still reset this account dies with this reset.
            _run(db, 
                update(PasswordResetToken)
                .where(PasswordResetToken.user_id == user.id, PasswordResetToken.consumed_at.is_(None))
                .values(consumed_at=now)
            )
            _run(db, 
                update(PasswordResetCode)
                .where(PasswordResetCode.email == row.email, PasswordResetCode.consumed_at.is_(None))
                .values(consumed_at=now)
            )
            db.commit()
        except Exception:
            db.rollback()
            raise

    # ------------------------------------------------------------------ housekeeping
    @staticmethod
    def purge_expired(db: Session, older_than: timedelta = timedelta(days=1)) -> int:
        """Delete dead rows (for a scheduler job). Keeps the last day so the hourly cap still sees recent codes."""
        cutoff = _now() - older_than
        n = _run(db, PasswordResetCode.__table__.delete().where(PasswordResetCode.expires_at < cutoff)).rowcount
        n += _run(db, PasswordResetToken.__table__.delete().where(PasswordResetToken.expires_at < cutoff)).rowcount
        db.commit()
        return n


password_reset_service = PasswordResetService()