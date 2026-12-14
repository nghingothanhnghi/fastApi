# app/user/services/member_service.py
# Managing the people of ONE tenant: grant/remove a role, deactivate/reactivate. Every call first proves that
# the target belongs to the caller's tenant (404 otherwise). The platform super admin may manage any tenant.
# Guards: a tenant can never lose its last active admin, nobody deactivates themselves, and only the platform
# super admin may touch a super_admin account or hand out the super_admin role.
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.user.enums.role_enum import RoleEnum
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.services.role_service import RoleService
from app.user.utils.tenant import TENANT_ASSIGNABLE_ROLES

ADMIN_ROLES = (RoleEnum.ADMIN.value, RoleEnum.SUPER_ADMIN.value)


class MemberService:

    @staticmethod
    def _get_member(db: Session, actor: User, user_id: int) -> User:
        target = db.get(User, user_id)
        if target is None or (not actor.is_super_admin() and target.client_id != actor.client_id):
            raise HTTPException(status_code=404, detail="User not found")
        if target.is_super_admin() and not actor.is_super_admin():
            raise HTTPException(status_code=403, detail="Only the platform super admin can manage this account")
        return target

    @staticmethod
    def _has_other_active_admin(db: Session, client_id: str, exclude_user_id: int) -> bool:
        return db.query(User.id).join(UserRole, UserRole.user_id == User.id).join(Role, Role.id == UserRole.role_id) \
            .filter(
                User.client_id == client_id, User.is_active.is_(True), User.id != exclude_user_id,
                Role.name.in_(ADMIN_ROLES), Role.is_active.is_(True),
            ).first() is not None

    @staticmethod
    def assign_role(db: Session, actor: User, user_id: int, role_name: str):
        target = MemberService._get_member(db, actor, user_id)
        if role_name not in TENANT_ASSIGNABLE_ROLES and not actor.is_super_admin():
            raise HTTPException(status_code=403, detail="You cannot grant this role")
        service = RoleService(db)
        role = service.get_role_by_name(role_name)
        if role is None:
            raise HTTPException(status_code=404, detail="Role not found")
        return service.assign_role_to_user(
            target.id, role.id, assigned_by=actor.id, assigner_is_super_admin=actor.is_super_admin()
        )

    @staticmethod
    def remove_role(db: Session, actor: User, user_id: int, role_name: str) -> None:
        target = MemberService._get_member(db, actor, user_id)
        if role_name not in TENANT_ASSIGNABLE_ROLES and not actor.is_super_admin():
            raise HTTPException(status_code=403, detail="You cannot remove this role")
        service = RoleService(db)
        role = service.get_role_by_name(role_name)
        if role is None:
            raise HTTPException(status_code=404, detail="Role not found")
        if role_name == RoleEnum.ADMIN.value and target.is_active \
                and not MemberService._has_other_active_admin(db, target.client_id, target.id):
            raise HTTPException(status_code=400, detail="A tenant must keep at least one active admin")
        if not service.remove_role_from_user(target.id, role.id):
            raise HTTPException(status_code=404, detail="The user does not have this role")

    @staticmethod
    def set_active(db: Session, actor: User, user_id: int, is_active: bool) -> User:
        target = MemberService._get_member(db, actor, user_id)
        if target.id == actor.id:
            raise HTTPException(status_code=400, detail="You cannot change your own status")
        if not is_active and target.is_admin() \
                and not MemberService._has_other_active_admin(db, target.client_id, target.id):
            raise HTTPException(status_code=400, detail="A tenant must keep at least one active admin")
        target.is_active = is_active
        db.commit()
        db.refresh(target)
        return target


member_service = MemberService()
