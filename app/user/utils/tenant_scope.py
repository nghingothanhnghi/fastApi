# app/user/utils/tenant_scope.py
# Automatic tenant isolation for a whole request (used by the product and CMS modules).
#
#   class Table(TenantOwned, Base): ...        -> the rows belong to one tenant
#   db.info[TENANT_KEY] = tenant_id            -> set by a router dependency
#
# From then on every ORM select / bulk update / bulk delete on a TenantOwned model only touches that tenant's rows
# (another tenant's row is simply "not found"), and new rows are stamped with the tenant. A session without the key
# (background jobs, scripts) is not filtered.
import os
from typing import Optional

from fastapi import Depends
from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

from app.database import get_db
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.utils.tenant import TenantMixin
from app.user.utils.token import get_current_user, get_current_user_optional

TENANT_KEY = "tenant_id"


class TenantOwned(TenantMixin):
    """Marker: rows of this model are filtered by the session's tenant."""


@event.listens_for(Session, "do_orm_execute")
def _filter_by_tenant(state):
    tenant_id = state.session.info.get(TENANT_KEY)
    if tenant_id is None or state.is_column_load or state.is_relationship_load:
        return  # relationship loads inherit the criteria from the query that loaded the parent
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(
            with_loader_criteria(TenantOwned, lambda cls: cls.client_id == tenant_id, include_aliases=True)
        )


@event.listens_for(Session, "before_flush")
def _stamp_tenant(session, flush_context, instances):
    tenant_id = session.info.get(TENANT_KEY)
    if tenant_id is None:
        return
    for obj in session.new:
        if isinstance(obj, TenantOwned):
            obj.client_id = tenant_id


def platform_client_id(db: Session) -> Optional[str]:
    """The platform's own tenant (the super admin's). Its CMS content is what anonymous visitors see."""
    configured = os.getenv("PLATFORM_CLIENT_ID")
    if configured:
        return configured
    row = (
        db.query(User.client_id)
        .join(UserRole, UserRole.user_id == User.id)
        .join(Role, Role.id == UserRole.role_id)
        .filter(Role.name == "super_admin")
        .order_by(User.id)
        .first()
    )
    return row[0] if row else None


def own_tenant_scope(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    """Login required: the caller only sees their own tenant's rows (the super admin too)."""
    db.info[TENANT_KEY] = current_user.client_id


def public_tenant_scope(
    current_user: Optional[User] = Depends(get_current_user_optional), db: Session = Depends(get_db)
) -> None:
    """Public reads: signed-in users get their own tenant's content, anonymous visitors the platform's."""
    tenant_id = current_user.client_id if current_user else platform_client_id(db)
    db.info[TENANT_KEY] = tenant_id or ""  # no platform tenant yet: show nothing, never everything
