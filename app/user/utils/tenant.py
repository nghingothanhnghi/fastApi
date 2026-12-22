# app/user/utils/tenant.py
# Building blocks for tenant isolation. Use these in EVERY module that owns tenant data:
#
#   class Table(TenantMixin, Base): ...                       -> adds an indexed, NOT NULL client_id column
#   tenant_id = resolve_client_id(current_user, client_id)      -> the tenant this request acts on
#   query = query.filter(Table.client_id == tenant_id)          -> every read AND write is filtered by it
#   ensure_same_tenant(current_user, row.client_id)             -> 404 when a row belongs to another tenant
#
# Rules: a tenant member always acts on their own tenant (a different requested id is "not found", not "forbidden",
# so the existence of other tenants' data is not revealed). The platform super admin may act on any tenant.
import json
import os
from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy import Column, String

from app.user.enums.role_enum import RoleEnum

# Roles a tenant admin may hand out inside their own tenant. super_admin is platform-level and never in this set.
TENANT_ASSIGNABLE_ROLES = frozenset({
    RoleEnum.ADMIN.value,
    RoleEnum.MANAGER.value,
    RoleEnum.MODERATOR.value,
    RoleEnum.USER.value,
})


# Business modules a platform admin can switch on/off per tenant. The key is what a router passes to
# require_module("..."). Add a key here when you add a new business module.
KNOWN_MODULES = ("billiard", "payments", "product", "hydro", "cms", "ai_vision", "jackpot", "android", "camera", "data_pipeline")


def default_modules() -> List[str]:
    """Modules a NEW tenant gets. Override with DEFAULT_TENANT_MODULES="billiard,payments,product"."""
    raw = os.getenv("DEFAULT_TENANT_MODULES")
    if not raw:
        return list(KNOWN_MODULES)
    return [m for m in (x.strip() for x in raw.split(",")) if m in KNOWN_MODULES]


def load_modules(stored: Optional[str]) -> List[str]:
    """Stored JSON list -> list. NULL (tenants created before modules existed) means "everything"."""
    if not stored:
        return list(KNOWN_MODULES)
    try:
        enabled = set(json.loads(stored))
    except (ValueError, TypeError):
        return list(KNOWN_MODULES)
    return [m for m in KNOWN_MODULES if m in enabled]            # always in KNOWN_MODULES order


def dump_modules(modules: List[str]) -> str:
    return json.dumps(sorted(set(modules)))


class TenantMixin:
    """Add to a model to make its rows belong to one tenant."""
    client_id = Column(String, index=True, nullable=False)


def resolve_client_id(current_user, requested: Optional[str] = None) -> str:
    """The tenant a request acts on: always the caller's own, unless the caller is the platform super admin."""
    if requested and requested != current_user.client_id:
        if current_user.is_super_admin():
            return requested
        raise HTTPException(status_code=404, detail="Not found")
    return current_user.client_id


def ensure_same_tenant(current_user, client_id: str) -> None:
    """Raise 404 unless the resource belongs to the caller's tenant (the platform super admin passes)."""
    if current_user.is_super_admin():
        return
    if client_id != current_user.client_id:
        raise HTTPException(status_code=404, detail="Not found")
