# app/user/routes/members_router.py
# People of the caller's tenant: grant/remove roles and deactivate/reactivate. The target must belong to the
# caller's tenant (404 otherwise); the platform super admin may manage any tenant.
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.user.enums.role_enum import RoleEnum
from app.user.models.user import User
from app.user.schemas.tenant import MemberRoleAssign, MemberStatus
from app.user.schemas.invite import InviteMessage
from app.user.services.member_service import member_service
from app.user.utils.role_requirements import require_roles

router = APIRouter(prefix="/members", tags=["Tenant Members"])


@router.post("/{user_id}/roles", response_model=InviteMessage)
def assign_role(
    user_id: int,
    data: MemberRoleAssign,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    member_service.assign_role(db, current_user, user_id, data.role)
    return {"msg": "Role assigned"}


@router.delete("/{user_id}/roles/{role_name}", response_model=InviteMessage)
def remove_role(
    user_id: int,
    role_name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    member_service.remove_role(db, current_user, user_id, role_name)
    return {"msg": "Role removed"}


@router.patch("/{user_id}/status", response_model=InviteMessage)
def set_member_status(
    user_id: int,
    data: MemberStatus,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    member_service.set_active(db, current_user, user_id, data.is_active)
    return {"msg": "Member activated" if data.is_active else "Member deactivated"}


@router.delete("/{user_id}", response_model=InviteMessage)
def remove_member(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    """Remove someone who joined from another organisation. Their account is kept."""
    member_service.remove_member(db, current_user, user_id)
    return {"msg": "Member removed"}
