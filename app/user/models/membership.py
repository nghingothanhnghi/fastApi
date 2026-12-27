# app/user/models/membership.py
# Phase 2 step 1: a person can belong to several tenants, with roles PER tenant.
#
# Transition rule: users.client_id + user_roles are still the source of truth. Everything written there is mirrored
# here by the flush listener below, so the two never drift while old code keeps running. Nothing reads these tables
# for authorization yet (that arrives with the selected-tenant context).
#
# The mirror sees ORM writes (session.add / session.delete). Bulk query.update()/delete() and raw SQL bypass it;
# `python migrate_memberships.py` repairs such drift.
#
# client_id has no foreign key, like users.client_id: the seeded super admin has no `clients` row.
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, delete, event, func, insert, select
from sqlalchemy.orm import Session

from app.database import Base
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole


class Membership(Base):
    __tablename__ = "memberships"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "client_id", name="uq_membership_user_client"),)


class MembershipRole(Base):
    __tablename__ = "membership_roles"

    id = Column(Integer, primary_key=True)
    membership_id = Column(Integer, ForeignKey("memberships.id", ondelete="CASCADE"), nullable=False, index=True)
    role_id = Column(Integer, ForeignKey("roles.id", ondelete="CASCADE"), nullable=False, index=True)
    assigned_at = Column(DateTime(timezone=True), server_default=func.now())
    assigned_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    __table_args__ = (UniqueConstraint("membership_id", "role_id", name="uq_membership_role"),)


def ensure_membership(connection, user_id: int, client_id: str) -> int:
    """The id of this person's membership in this tenant, creating it when missing."""
    table = Membership.__table__
    found = connection.execute(
        select(table.c.id).where(table.c.user_id == user_id, table.c.client_id == client_id)
    ).scalar()
    if found is not None:
        return found
    return connection.execute(insert(table).values(user_id=user_id, client_id=client_id)).inserted_primary_key[0]


def _home_tenant(connection, user_id: int):
    return connection.execute(select(User.__table__.c.client_id).where(User.__table__.c.id == user_id)).scalar()


def _delete_roles(connection, *criteria) -> None:
    connection.execute(delete(MembershipRole.__table__).where(*criteria))


@event.listens_for(Session, "after_flush")
def _mirror_legacy_writes(session, flush_context):
    """Copy this flush's User / UserRole / Role changes into memberships, in the same transaction."""
    new = [o for o in session.new if isinstance(o, (User, UserRole))]
    deleted = [o for o in session.deleted if isinstance(o, (User, UserRole, Role))]
    if not new and not deleted:
        return
    connection = session.connection()
    memberships, roles = Membership.__table__, MembershipRole.__table__

    for obj in deleted:
        if isinstance(obj, UserRole):
            home = select(memberships.c.id).where(
                memberships.c.user_id == obj.user_id, memberships.c.client_id == _home_tenant(connection, obj.user_id)
            )
            _delete_roles(connection, roles.c.role_id == obj.role_id, roles.c.membership_id.in_(home))
        elif isinstance(obj, Role):
            _delete_roles(connection, roles.c.role_id == obj.id)
    for obj in deleted:
        if isinstance(obj, User):
            # Explicit: SQLite does not enforce ON DELETE CASCADE here and may reuse the id.
            own = select(memberships.c.id).where(memberships.c.user_id == obj.id)
            _delete_roles(connection, roles.c.membership_id.in_(own))
            connection.execute(delete(memberships).where(memberships.c.user_id == obj.id))

    for obj in new:
        if isinstance(obj, User):
            ensure_membership(connection, obj.id, obj.client_id)
    for obj in new:
        if isinstance(obj, UserRole):
            client_id = _home_tenant(connection, obj.user_id)
            if client_id is None:
                continue
            membership_id = ensure_membership(connection, obj.user_id, client_id)
            exists = connection.execute(select(roles.c.id).where(
                roles.c.membership_id == membership_id, roles.c.role_id == obj.role_id
            )).scalar()
            if exists is None:
                connection.execute(insert(roles).values(
                    membership_id=membership_id, role_id=obj.role_id, assigned_by=obj.assigned_by
                ))
