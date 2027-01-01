# app/user/services/tenant_context.py
# Which tenant a request acts in, and who belongs to a tenant (Phase 2 step 5).
#
# Home tenant (users.client_id): roles still come from user_roles, the legacy source of truth.
# Any other tenant ("guest"): roles come ONLY from that membership, plus platform-scope roles (super_admin).
# Home-tenant rights never carry into another tenant.
from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy import select, union
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.user.enums.role_enum import RoleEnum
from app.user.models.client import Client
from app.user.models.membership import Membership, MembershipRole
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole

ADMIN_ROLES = (RoleEnum.ADMIN.value, RoleEnum.SUPER_ADMIN.value)


def membership_of(db: Session, user_id: int, client_id: str) -> Optional[Membership]:
    return db.scalar(select(Membership).where(Membership.user_id == user_id, Membership.client_id == client_id))


def is_member(db: Session, user: User, client_id: str) -> bool:
    return user.home_client_id == client_id or membership_of(db, user.id, client_id) is not None


def roles_in(db: Session, user: User, client_id: str) -> List[Role]:
    """The person's active roles when acting in this tenant."""
    if client_id == user.home_client_id:
        return user.home_roles
    platform = [r for r in user.home_roles if r.scope == "platform"]
    granted = db.scalars(
        select(Role)
        .join(MembershipRole, MembershipRole.role_id == Role.id)
        .join(Membership, Membership.id == MembershipRole.membership_id)
        .where(Membership.user_id == user.id, Membership.client_id == client_id,
               Role.is_active.is_(True), Role.scope == "tenant")
    )
    return platform + list(granted)


def act_in(db: Session, user: User, client_id: str) -> None:
    """Make user.client_id and user.roles answer for this tenant. Nothing is written to the database."""
    if client_id == user.home_client_id:
        user.__dict__.pop("_active_client_id", None)
        user.__dict__.pop("_active_roles", None)
        return
    user.__dict__["_active_roles"] = roles_in(db, user, client_id)
    user.__dict__["_active_client_id"] = client_id


def view_in(db: Session, user: User, client_id: str) -> User:
    """Show ANOTHER person as they are in this tenant. The signed-in user's own context is left alone."""
    if not user.__dict__.get("_is_actor"):
        act_in(db, user, client_id)
        if user.is_guest:                       # who created them belongs to their home tenant
            set_committed_value(user, "created_by", None)
    return user


def ensure_account_active(user: User) -> None:
    """No token for a deactivated account, whichever way the person signs in."""
    if not user.is_active:
        raise HTTPException(status_code=403, detail="This account is deactivated. Contact your administrator.")


def login_claims(db: Session, user: User) -> dict:
    """Token claims at sign-in. A suspended home tenant must not lock someone out of their other tenants."""
    claims = {"sub": user.username}
    home = db.get(Client, user.home_client_id)
    if home is None or home.is_active or user.is_super_admin():
        return claims
    for client_id in tenant_ids_of(db, user)[1:]:
        other = db.get(Client, client_id)
        if other is not None and other.is_active:
            return {**claims, "cid": client_id}
    return claims


def member_ids(client_id: str):
    """SELECT of the ids of everyone in this tenant, for `User.id.in_(...)`."""
    return union(
        select(User.id).where(User.client_id == client_id),
        select(Membership.user_id).where(Membership.client_id == client_id),
    )


def member_counts(db: Session, client_ids: List[str]) -> dict:
    pairs = union(
        select(User.client_id.label("client_id"), User.id.label("user_id")).where(User.client_id.in_(client_ids)),
        select(Membership.client_id, Membership.user_id).where(Membership.client_id.in_(client_ids)),
    ).subquery()
    counts: dict = {}
    for client_id, _ in db.execute(select(pairs)):
        counts[client_id] = counts.get(client_id, 0) + 1
    return counts


def has_other_active_admin(db: Session, client_id: str, exclude_user_id: int) -> bool:
    criteria = (User.is_active.is_(True), User.id != exclude_user_id, Role.name.in_(ADMIN_ROLES), Role.is_active.is_(True))
    at_home = (
        select(User.id).join(UserRole, UserRole.user_id == User.id).join(Role, Role.id == UserRole.role_id)
        .where(User.client_id == client_id, *criteria)
    )
    as_guest = (
        select(User.id).join(Membership, Membership.user_id == User.id)
        .join(MembershipRole, MembershipRole.membership_id == Membership.id)
        .join(Role, Role.id == MembershipRole.role_id)
        .where(Membership.client_id == client_id, User.client_id != client_id, *criteria)
    )
    return any(db.execute(q.limit(1)).first() is not None for q in (at_home, as_guest))


def tenant_ids_of(db: Session, user: User) -> List[str]:
    others = db.scalars(
        select(Membership.client_id)
        .where(Membership.user_id == user.id, Membership.client_id != user.home_client_id)
        .order_by(Membership.id)
    )
    return [user.home_client_id, *others]


def is_only_admin_somewhere(db: Session, user: User) -> bool:
    """Would some tenant be left without an active admin if this account went away?"""
    return any(
        any(r.name in ADMIN_ROLES for r in roles_in(db, user, client_id))
        and not has_other_active_admin(db, client_id, user.id)
        for client_id in tenant_ids_of(db, user)
    )


def list_tenants(db: Session, user: User) -> List[dict]:
    """The tenants this person can switch between."""
    result = []
    for client_id in tenant_ids_of(db, user):
        tenant = db.get(Client, client_id)
        if tenant is None:
            continue
        result.append({
            "client_id": client_id, "name": tenant.name, "is_active": tenant.is_active,
            "is_home": client_id == user.home_client_id, "is_current": client_id == user.client_id,
            "roles": sorted(r.name for r in roles_in(db, user, client_id)),
        })
    return result
