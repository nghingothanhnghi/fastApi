# app/user/services/invite_service.py
# Staff invitations. A tenant admin invites an e-mail address with a role; the invitee opens the mailed link,
# picks a username and password, and becomes a member of that tenant.
#
#   create_invite  -> (invite, clear_token, tenant). The answer is the same whether or not the e-mail already has an
#                     account elsewhere, so an admin cannot learn that.
#   accept_as_existing -> a signed-in account with that e-mail joins the tenant
#   lookup_invite  -> what the accept screen shows (e-mail, tenant name, role)
#   accept_invite  -> creates the user inside the invite's tenant, single use, atomic
#
# Token: secrets.token_urlsafe(32), stored only as a SHA-256 hash. Nothing here logs a token.
from app.utils.clock import utcnow
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.user.models.client import Client
from app.user.models.invite import UserInvite
from app.user.models.membership import Membership, MembershipRole
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.services import tenant_context
from app.user.utils.security import hash_password
from app.user.utils.tenant import TENANT_ASSIGNABLE_ROLES, resolve_client_id

INVITE_TTL = timedelta(days=int(os.getenv("INVITE_EXPIRE_DAYS", "7")))
MAX_INVITES_PER_EMAIL_PER_DAY = int(os.getenv("INVITE_MAX_PER_EMAIL_PER_DAY", "3"))


class InviteError(Exception):
    """Invalid, expired, used or not allowed. The message is safe to show to the caller."""


class InviteConflict(InviteError):
    """The person (or username) already exists. Maps to HTTP 409."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _run(db: Session, stmt):
    # Bulk UPDATEs run in the database only (see password_reset_service._run for the reason).
    return db.execute(stmt, execution_options={"synchronize_session": False})


def normalize_email(email: str) -> str:
    return email.strip().lower()


def invite_status(invite: UserInvite) -> str:
    if invite.accepted_at is not None:
        return "accepted"
    if invite.revoked_at is not None:
        return "revoked"
    if _aware(invite.expires_at) <= _now():
        return "expired"
    return "pending"


class InviteService:

    # ------------------------------------------------------------------ create
    @staticmethod
    def create_invite(
        db: Session, inviter: User, email: str, role_name: str, client_id: Optional[str] = None
    ) -> Tuple[Optional[UserInvite], Optional[str], Client]:
        email = normalize_email(email)
        tenant_id = resolve_client_id(inviter, client_id)
        tenant = db.get(Client, tenant_id)
        if tenant is None or not tenant.is_active:
            raise InviteError("This tenant is not available")
        if role_name not in TENANT_ASSIGNABLE_ROLES:
            raise InviteError("This role cannot be granted by invitation")
        if db.scalar(select(Role.id).where(Role.name == role_name, Role.is_active.is_(True))) is None:
            raise InviteError("This role does not exist yet. Ask the platform admin to create it")

        existing = db.scalar(select(User).where(func.lower(User.email) == email))
        if existing is not None:
            # An account from another tenant is invited like anyone else; it accepts while signed in.
            if tenant_context.is_member(db, existing, tenant_id):
                raise InviteConflict("This person is already a member of the tenant")

        now = _now()
        sent_today = db.scalar(
            select(func.count(UserInvite.id)).where(
                UserInvite.client_id == tenant_id, UserInvite.email == email,
                UserInvite.created_at >= now - timedelta(days=1),
            )
        )
        if sent_today >= MAX_INVITES_PER_EMAIL_PER_DAY:
            raise InviteError("Too many invitations were sent to this address today")

        # A new invitation replaces any earlier pending one for the same person and tenant.
        _run(db, update(UserInvite).where(
            UserInvite.client_id == tenant_id, UserInvite.email == email,
            UserInvite.accepted_at.is_(None), UserInvite.revoked_at.is_(None),
        ).values(revoked_at=now))

        token = secrets.token_urlsafe(32)
        invite = UserInvite(
            client_id=tenant_id, email=email, role_name=role_name, token_hash=_hash_token(token),
            invited_by_id=inviter.id, created_at=now, expires_at=now + INVITE_TTL,
        )
        db.add(invite)
        db.commit()
        db.refresh(invite)
        return invite, token, tenant

    # ------------------------------------------------------------------ list / revoke (tenant admin)
    @staticmethod
    def list_invites(db: Session, tenant_id: str, only_pending: bool = False) -> List[UserInvite]:
        rows = list(db.scalars(
            select(UserInvite).where(UserInvite.client_id == tenant_id).order_by(UserInvite.id.desc()).limit(200)
        ))
        return [r for r in rows if not only_pending or invite_status(r) == "pending"]

    @staticmethod
    def revoke_invite(db: Session, tenant_id: str, invite_id: int) -> bool:
        changed = _run(db, update(UserInvite).where(
            UserInvite.id == invite_id, UserInvite.client_id == tenant_id,
            UserInvite.accepted_at.is_(None), UserInvite.revoked_at.is_(None),
        ).values(revoked_at=_now())).rowcount
        db.commit()
        return changed == 1

    # ------------------------------------------------------------------ public: lookup + accept
    @staticmethod
    def _load_usable(db: Session, token: str) -> Tuple[UserInvite, Client]:
        row = db.scalar(select(UserInvite).where(UserInvite.token_hash == _hash_token(token)))
        if row is None or invite_status(row) != "pending":
            raise InviteError("Invalid or expired invitation")
        tenant = db.get(Client, row.client_id)
        if tenant is None or not tenant.is_active:
            raise InviteError("Invalid or expired invitation")
        return row, tenant

    @staticmethod
    def lookup_invite(db: Session, token: str) -> Tuple[UserInvite, Client]:
        return InviteService._load_usable(db, token)

    @staticmethod
    def has_account(db: Session, email: str) -> bool:
        return db.scalar(select(User.id).where(func.lower(User.email) == email)) is not None

    @staticmethod
    def accept_as_existing(db: Session, token: str, user: User) -> Client:
        """A signed-in person joins another tenant. Needs both the mailed token and the matching account."""
        row, tenant = InviteService._load_usable(db, token)
        if normalize_email(user.email) != row.email:
            raise InviteError("This invitation was sent to a different e-mail address")
        role = db.scalar(select(Role).where(Role.name == row.role_name, Role.is_active.is_(True)))
        if role is None or role.name not in TENANT_ASSIGNABLE_ROLES:
            raise InviteError("Invalid or expired invitation")
        if tenant_context.is_member(db, user, tenant.id):
            raise InviteConflict("You are already a member of this organisation")
        now = _now()
        try:
            claimed = _run(db, update(UserInvite).where(
                UserInvite.id == row.id, UserInvite.accepted_at.is_(None), UserInvite.revoked_at.is_(None),
                UserInvite.expires_at > now,
            ).values(accepted_at=now)).rowcount
            if claimed != 1:
                raise InviteError("Invalid or expired invitation")
            membership = Membership(user_id=user.id, client_id=tenant.id)
            db.add(membership)
            db.flush()
            db.add(MembershipRole(
                membership_id=membership.id, role_id=role.id, assigned_by=row.invited_by_id or user.id,
                assigned_at=utcnow(),
            ))
            if role.name == "admin" and tenant.owner_user_id is None:
                tenant.owner_user_id = user.id
            db.commit()
            return tenant
        except IntegrityError:
            db.rollback()
            raise InviteConflict("You are already a member of this organisation")
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def accept_invite(
        db: Session, token: str, username: str, password: str,
        first_name: Optional[str] = None, last_name: Optional[str] = None, phone_number: Optional[str] = None,
    ) -> User:
        row, tenant = InviteService._load_usable(db, token)
        role = db.scalar(select(Role).where(Role.name == row.role_name, Role.is_active.is_(True)))
        if role is None:
            raise InviteError("Invalid or expired invitation")

        username = username.strip()
        if db.scalar(select(User.id).where(func.lower(User.username) == username.lower())) is not None:
            raise InviteConflict("Username already taken")
        if InviteService.has_account(db, row.email):
            raise InviteConflict("An account with this e-mail already exists. Sign in to accept the invitation.")

        now = _now()
        try:
            claimed = _run(db, update(UserInvite).where(          # single use, safe against parallel requests
                UserInvite.id == row.id, UserInvite.accepted_at.is_(None), UserInvite.revoked_at.is_(None),
                UserInvite.expires_at > now,
            ).values(accepted_at=now)).rowcount
            if claimed != 1:
                raise InviteError("Invalid or expired invitation")

            user = User(
                client_id=row.client_id, username=username, email=row.email,
                first_name=first_name, last_name=last_name, phone_number=phone_number,
                hashed_password=hash_password(password), created_by_id=row.invited_by_id, is_active=True,
            )
            db.add(user)
            db.flush()
            db.add(UserRole(
                user_id=user.id, role_id=role.id, assigned_by=row.invited_by_id or user.id,
                assigned_at=utcnow(),
            ))
            if row.role_name == "admin" and tenant.owner_user_id is None:
                tenant.owner_user_id = user.id                       # first admin of a platform-created tenant
            db.commit()
            db.refresh(user)
            return user
        except IntegrityError:
            db.rollback()                                          # also releases the invite claim
            raise InviteConflict("Username or email is already taken")
        except Exception:
            db.rollback()
            raise


invite_service = InviteService()
