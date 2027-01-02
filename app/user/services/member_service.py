# app/user/services/member_service.py
# Managing the people of ONE tenant: grant/remove a role, deactivate/reactivate. Every call first proves that
# the target belongs to the caller's tenant (404 otherwise). The platform super admin may manage any tenant.
# Guards: a tenant can never lose its last active admin, nobody deactivates themselves, and only the platform
# super admin may touch a super_admin account or hand out the super_admin role.
from app.utils.clock import utcnow
from datetime import datetime
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.user.enums.role_enum import RoleEnum
from app.user.models.membership import MembershipRole
from app.user.models.user import User
from app.user.services import tenant_context
from app.user.services.role_service import RoleService
from app.user.utils.tenant import TENANT_ASSIGNABLE_ROLES


class MemberService:

    @staticmethod
    def _get_member(db: Session, actor: User, user_id: int) -> User:
        """The target, seen as they are in the actor's tenant (the super admin reaches anyone, at home)."""
        target = db.get(User, user_id)
        member = target is not None and tenant_context.is_member(db, target, actor.client_id)
        if target is None or (not member and not actor.is_super_admin()):
            raise HTTPException(status_code=404, detail="User not found")
        tenant_context.view_in(db, target, actor.client_id if member else target.home_client_id)
        if target.is_super_admin() and not actor.is_super_admin():
            raise HTTPException(status_code=403, detail="Only the platform super admin can manage this account")
        return target

    @staticmethod
    def _guest_role(db: Session, target: User, role_id: int):
        membership = tenant_context.membership_of(db, target.id, target.client_id)
        return membership, db.query(MembershipRole).filter(
            MembershipRole.membership_id == membership.id, MembershipRole.role_id == role_id
        ).one_or_none()

    @staticmethod
    def assign_role(db: Session, actor: User, user_id: int, role_name: str):
        target = MemberService._get_member(db, actor, user_id)
        if role_name not in TENANT_ASSIGNABLE_ROLES and not actor.is_super_admin():
            raise HTTPException(status_code=403, detail="You cannot grant this role")
        service = RoleService(db)
        role = service.get_role_by_name(role_name)
        if role is None:
            raise HTTPException(status_code=404, detail="Role not found")
        if not target.is_guest:
            return service.assign_role_to_user(
                target.id, role.id, assigned_by=actor.id, assigner_is_super_admin=actor.is_super_admin()
            )
        if not role.is_active or role.scope != "tenant":
            raise HTTPException(status_code=403, detail="You cannot grant this role")
        membership, existing = MemberService._guest_role(db, target, role.id)
        if existing is not None:
            raise HTTPException(status_code=400, detail=f"User already has role '{role.name}'")
        row = MembershipRole(
            membership_id=membership.id, role_id=role.id, assigned_by=actor.id, assigned_at=utcnow()
        )
        db.add(row)
        db.commit()
        return SimpleNamespace(                      # same shape as a UserRole
            id=row.id, user_id=target.id, role_id=role.id, assigned_at=row.assigned_at, assigned_by=actor.id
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
                and not tenant_context.has_other_active_admin(db, target.client_id, target.id):
            raise HTTPException(status_code=400, detail="A tenant must keep at least one active admin")
        if target.is_guest:
            _, row = MemberService._guest_role(db, target, role.id)
            if row is None:
                raise HTTPException(status_code=404, detail="The user does not have this role")
            db.delete(row)
            db.commit()
        elif not service.remove_role_from_user(target.id, role.id):
            raise HTTPException(status_code=404, detail="The user does not have this role")

    @staticmethod
    def set_active(db: Session, actor: User, user_id: int, is_active: bool) -> User:
        target = MemberService._get_member(db, actor, user_id)
        if target.id == actor.id:
            raise HTTPException(status_code=400, detail="You cannot change your own status")
        # is_active switches the whole account, so only its home tenant (or the platform) may change it.
        if target.is_guest and not actor.is_super_admin():
            raise HTTPException(
                status_code=403,
                detail="This account belongs to another organisation. Remove it from yours instead.",
            )
        # Only the home tenant's own last admin is protected. Another tenant granting this person its admin role
        # must never stop their home tenant from switching the account off.
        if not is_active and any(r.name in tenant_context.ADMIN_ROLES for r in target.home_roles) \
                and not tenant_context.has_other_active_admin(db, target.home_client_id, target.id):
            raise HTTPException(status_code=400, detail="A tenant must keep at least one active admin")
        target.is_active = is_active
        db.commit()
        db.refresh(target)
        return target

    @staticmethod
    def remove_member(db: Session, actor: User, user_id: int) -> None:
        """Take a guest out of the actor's tenant. The account and its home tenant are untouched."""
        target = MemberService._get_member(db, actor, user_id)
        if target.id == actor.id:
            raise HTTPException(status_code=400, detail="You cannot remove yourself")
        if not target.is_guest:
            raise HTTPException(status_code=400, detail="This account was created in this organisation")
        if target.is_active and any(r.name == RoleEnum.ADMIN.value for r in target.roles) \
                and not tenant_context.has_other_active_admin(db, target.client_id, target.id):
            raise HTTPException(status_code=400, detail="A tenant must keep at least one active admin")
        membership = tenant_context.membership_of(db, target.id, target.client_id)
        db.query(MembershipRole).filter(MembershipRole.membership_id == membership.id).delete()
        db.delete(membership)
        db.commit()


member_service = MemberService()
