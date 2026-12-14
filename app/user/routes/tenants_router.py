# app/user/routes/tenants_router.py
# /tenants/me*      : the caller's own tenant (members read it, admins rename it)
# /tenants, /tenants/{id} : platform-level management of ALL tenants (super admin only)
# NOTE: /me is declared before /{tenant_id} so "me" is never read as a tenant id.
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.user.enums.role_enum import RoleEnum
from app.user.models.user import User
from app.user.schemas.tenant import TenantCreate, TenantOut, TenantPlatformUpdate, TenantRename
from app.user.services.tenant_service import tenant_service
from app.user.utils.tenant import KNOWN_MODULES, load_modules
from app.user.services.invite_service import InviteConflict, InviteError, invite_service
from app.user.utils.role_requirements import require_roles
from app.user.utils.token import get_current_user
from app.utils.invite_email import send_invite_email

router = APIRouter(prefix="/tenants", tags=["Tenants"])

require_platform_admin = require_roles()   # no role listed: only the always-allowed SUPER_ADMIN passes


def _to_out(tenant, user_count: Optional[int] = None) -> TenantOut:
    return TenantOut(
        id=tenant.id, name=tenant.name, is_active=tenant.is_active, owner_user_id=tenant.owner_user_id,
        created_at=tenant.created_at, modules=load_modules(tenant.modules), user_count=user_count,
    )


def _tenant_out(db: Session, tenant) -> TenantOut:
    return _to_out(tenant, tenant_service.user_counts(db, [tenant.id]).get(tenant.id, 0))


@router.get("/me", response_model=TenantOut)
def get_my_tenant(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    tenant = tenant_service.get(db, current_user.client_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return _tenant_out(db, tenant)


@router.put("/me", response_model=TenantOut)
def rename_my_tenant(
    data: TenantRename,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    tenant = tenant_service.get(db, current_user.client_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return _tenant_out(db, tenant_service.update(db, tenant, name=data.name))


# ---------------------------------------------------------------- platform super admin
@router.get("", response_model=List[TenantOut])
def list_tenants(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    search: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_platform_admin),
):
    tenants = tenant_service.list(db, skip=skip, limit=limit, search=search)
    counts = tenant_service.user_counts(db, [c.id for c in tenants])
    return [_to_out(c, counts.get(c.id, 0)) for c in tenants]


@router.get("/modules", response_model=List[str])
def list_known_modules(current_user: User = Depends(require_platform_admin)):
    """Business modules that can be switched on for a tenant."""
    return list(KNOWN_MODULES)


@router.post("", response_model=TenantOut)
def create_tenant(
    data: TenantCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_platform_admin),
):
    """Create a tenant and invite its first admin by e-mail."""
    tenant = tenant_service.create(db, data.name, modules=data.modules)
    try:
        invite, token, _ = invite_service.create_invite(
            db, current_user, data.admin_email, RoleEnum.ADMIN.value, client_id=tenant.id
        )
    except InviteConflict:
        raise HTTPException(status_code=409, detail="This e-mail already belongs to a user")
    except InviteError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if invite:
        background_tasks.add_task(
            send_invite_email, invite.email, tenant.name, token, "Tenant administrator", current_user.username
        )
    return _tenant_out(db, tenant)


@router.get("/{tenant_id}", response_model=TenantOut)
def get_tenant(tenant_id: str, db: Session = Depends(get_db), current_user: User = Depends(require_platform_admin)):
    tenant = tenant_service.get(db, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return _tenant_out(db, tenant)


@router.patch("/{tenant_id}", response_model=TenantOut)
def update_tenant(
    tenant_id: str,
    data: TenantPlatformUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_platform_admin),
):
    """Rename a tenant, suspend/reactivate it, or change its enabled business modules.
    A suspended tenant's members cannot use their tokens."""
    tenant = tenant_service.get(db, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return _tenant_out(db, tenant_service.update(db, tenant, name=data.name, is_active=data.is_active, modules=data.modules))
