# app/user/routes/roles_router.py
# Roles are PLATFORM-level (shared by every tenant), so:
#   * creating / editing / deleting / toggling roles and initialising defaults -> super admin only
#   * granting or removing a role on a person -> only inside the caller's own tenant (super admin: any tenant),
#     through member_service, which also keeps every tenant's last admin and protects super_admin accounts
#   * listing users of a role / reading another user's roles -> scoped to the caller's tenant
from fastapi import APIRouter, Depends, HTTPException, status, Query, Path
from sqlalchemy.orm import Session
from typing import List, Optional
import logging

from app.database import get_db
from app.user.utils.token import get_current_user
from app.user.utils.permission_catalog import granted_permissions
from app.user.utils.role_requirements import require_roles
from app.user.models.user import User
from app.user.services.role_service import RoleService
from app.user.services.member_service import member_service
from app.user.models.client import Client
from app.user.utils.tenant import KNOWN_MODULES, TENANT_ASSIGNABLE_ROLES, load_modules
from app.user.services import tenant_context
from app.user.schemas.role import (
    RoleCreate, RoleUpdate, RoleOut, RoleWithUsers,
    UserRoleCreate, UserRoleOut, UserRoleWithDetails,
    BulkRoleAssignment, BulkRoleRemoval
)
from app.user.schemas.user import UserWithRoles
from app.user.enums.role_enum import RoleEnum


router = APIRouter(prefix="/roles", tags=["Roles"])
logger = logging.getLogger(__name__)

def get_role_service(db: Session = Depends(get_db)) -> RoleService:
    return RoleService(db)

# Role CRUD Operations (platform level: super admin only)
@router.post("/", response_model=RoleOut)
def create_role(
    role_data: RoleCreate,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    """Create a new role (Super Admin only: roles are shared by all tenants)"""
    try:
        role = role_service.create_role(role_data, current_user.id)
        logger.info(f"Role created: {role.name} by user {current_user.id}")
        return role
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create role: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create role"
        )

@router.get("", response_model=List[RoleOut])
def get_all_roles(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    active_only: bool = Query(True),
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(get_current_user)
):
    """Get all roles with pagination (tenant members only see the roles a tenant admin may hand out)"""
    roles = role_service.get_all_roles(skip=skip, limit=limit, active_only=active_only)
    if not current_user.is_super_admin():
        roles = [r for r in roles if r.name in TENANT_ASSIGNABLE_ROLES]
    logger.info(f"Retrieved {len(roles)} roles for user {current_user.id}")
    return roles

# NOTE: declared BEFORE "/{role_id}", otherwise "/roles/super-admins" is read as role_id="super-admins" (422).
@router.get("/super-admins", response_model=List[UserWithRoles])
def get_super_admins(
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    """Get all users with super admin role (Super Admin only)"""
    super_admin_role = role_service.get_role_by_name("super_admin")
    if not super_admin_role:
        return []

    users = role_service.get_users_with_role(super_admin_role.id)
    return users

@router.get("/{role_id}", response_model=RoleOut)
def get_role(
    role_id: int,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(get_current_user)
):
    """Get a specific role by ID"""
    role = role_service.get_role_by_id(role_id)
    if not role or (not current_user.is_super_admin() and role.name not in TENANT_ASSIGNABLE_ROLES):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not found"
        )
    return role

@router.put("/{role_id}", response_model=RoleOut)
def update_role(
    role_id: int,
    role_update: RoleUpdate,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    target = role_service.get_role_by_id(role_id)
    if target and target.is_system_role:
        if role_update.is_active is not None:
            raise HTTPException(400, "Use the dedicated toggle endpoint for system roles")
        if target.name == RoleEnum.SUPER_ADMIN.value and not current_user.is_super_admin():
            raise HTTPException(403, "Only a Super Admin may modify the Super Admin role")

    role = role_service.update_role(role_id, role_update)
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not found"
        )
    logger.info(f"Role updated: {role.name} by user {current_user.id}")
    return role

@router.delete("/{role_id}")
def delete_role(
    role_id: int,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    """Delete a role (Super Admin only)"""
    success = role_service.delete_role(role_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not found"
        )
    logger.info(f"Role deleted: {role_id} by user {current_user.id}")
    return {"detail": "Role deleted successfully"}

# Role Assignment Operations (inside the caller's tenant)
@router.post("/assign", response_model=UserRoleOut)
def assign_role_to_user(
    assignment: UserRoleCreate,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN))
):
    """Assign a role to a user of your tenant (Admin); a Super Admin may assign in any tenant"""
    role = role_service.get_role_by_id(assignment.role_id)
    if not role or not role.is_active:
        raise HTTPException(404, f"Active role with ID {assignment.role_id} not found")
    user_role = member_service.assign_role(role_service.db, current_user, assignment.user_id, role.name)
    logger.info(f"Role {assignment.role_id} assigned to user {assignment.user_id} by {current_user.id}")
    return user_role

@router.delete("/assign/{user_id}/{role_id}")
def remove_role_from_user(
    user_id: int,
    role_id: int,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN))
):
    """Remove a role from a user of your tenant (Admin); a tenant always keeps at least one admin"""
    role = role_service.get_role_by_id(role_id)
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role assignment not found"
        )
    member_service.remove_role(role_service.db, current_user, user_id, role.name)
    logger.info(f"Role {role_id} removed from user {user_id} by {current_user.id}")
    return {"detail": "Role removed successfully"}

@router.get("/user/{user_id}", response_model=List[RoleOut])
def get_user_roles(
    user_id: int,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(get_current_user)
):
    """Get all roles for a specific user (yourself, or a user of your tenant if you are an admin)"""
    if user_id != current_user.id:
        if not current_user.is_admin():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to view this user's roles"
            )
        target = role_service.db.get(User, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="User not found")
        if current_user.is_super_admin():
            return target.home_roles
        if not tenant_context.is_member(role_service.db, target, current_user.client_id):
            raise HTTPException(status_code=404, detail="Not found")
        return tenant_context.roles_in(role_service.db, target, current_user.client_id)

    return current_user.roles

@router.get("/{role_id}/users", response_model=List[UserWithRoles])
def get_users_with_role(
    role_id: int,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN))
):
    """Get the users with a specific role (Admin: your tenant only; Super Admin: all tenants)"""
    users = role_service.get_users_with_role(role_id)
    if not current_user.is_super_admin():
        db, tenant_id = role_service.db, current_user.client_id
        members = db.query(User).filter(User.id.in_(tenant_context.member_ids(tenant_id))).all()
        users = [
            tenant_context.view_in(db, u, tenant_id) for u in members
            if any(r.id == role_id for r in tenant_context.roles_in(db, u, tenant_id))
        ]
    return users

# Bulk Operations (every pair goes through the same tenant checks as the single endpoints)
@router.post("/bulk-assign")
def bulk_assign_roles(
    bulk_assignment: BulkRoleAssignment,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN))
):
    """Bulk assign roles to multiple users of your tenant (Admin)"""
    if current_user.is_super_admin():
        results = role_service.bulk_assign_roles(bulk_assignment, current_user.id)
    else:
        results = {"successful_assignments": [], "failed_assignments": [], "total_processed": 0}
        for user_id in bulk_assignment.user_ids:
            for role_id in bulk_assignment.role_ids:
                try:
                    role = role_service.get_role_by_id(role_id)
                    if not role or not role.is_active:
                        raise HTTPException(404, f"Active role with ID {role_id} not found")
                    user_role = member_service.assign_role(role_service.db, current_user, user_id, role.name)
                    results["successful_assignments"].append(
                        {"user_id": user_id, "role_id": role_id, "assignment_id": user_role.id}
                    )
                except HTTPException as e:
                    role_service.db.rollback()
                    results["failed_assignments"].append(
                        {"user_id": user_id, "role_id": role_id, "error": str(e.detail)}
                    )
                results["total_processed"] += 1
    logger.info(f"Bulk role assignment completed by user {current_user.id}: {results['total_processed']} processed")
    return results

@router.post("/bulk-remove")
def bulk_remove_roles(
    bulk_removal: BulkRoleRemoval,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN))
):
    """Bulk remove roles from multiple users of your tenant (Admin)"""
    if current_user.is_super_admin():
        results = role_service.bulk_remove_roles(bulk_removal)
    else:
        results = {"successful_removals": [], "failed_removals": [], "total_processed": 0}
        for user_id in bulk_removal.user_ids:
            for role_id in bulk_removal.role_ids:
                try:
                    role = role_service.get_role_by_id(role_id)
                    if not role:
                        raise HTTPException(404, "Role assignment not found")
                    member_service.remove_role(role_service.db, current_user, user_id, role.name)
                    results["successful_removals"].append({"user_id": user_id, "role_id": role_id})
                except HTTPException as e:
                    role_service.db.rollback()
                    results["failed_removals"].append(
                        {"user_id": user_id, "role_id": role_id, "error": str(e.detail)}
                    )
                results["total_processed"] += 1
    logger.info(f"Bulk role removal completed by user {current_user.id}: {results['total_processed']} processed")
    return results

# Utility Endpoints
@router.post("/initialize-defaults")
def initialize_default_roles(
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    """Initialize default system roles (Super Admin only)"""
    created_roles = role_service.create_default_roles()
    logger.info(f"Default roles initialized by user {current_user.id}: {len(created_roles)} roles created")
    return {
        "detail": f"Created {len(created_roles)} default roles",
        "roles": [{"id": role.id, "name": role.name} for role in created_roles]
    }

@router.get("/my/roles", response_model=List[RoleOut])
def get_my_roles(
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(get_current_user)
):
    """Get current user's roles"""
    return current_user.roles

@router.get("/my/permissions")
def get_my_permissions(
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    tenant = db.get(Client, current_user.client_id)
    permissions = granted_permissions(current_user, KNOWN_MODULES if tenant is None else load_modules(tenant.modules))
    for role in current_user.roles:
        permissions.update(role_service.get_role_permissions_list(role.id))
    return {"permissions": list(permissions)}


@router.patch("/toggle/{role_id}", response_model=RoleOut)
def toggle_role_active(
    role_id: int = Path(..., gt=0),
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    logger.info(f"User {current_user.id} toggled active state for role ID {role_id}")
    return role_service.toggle_role_active(role_id)


# Super Admin specific endpoints
@router.post("/assign-super-admin/{user_id}")
def assign_super_admin_role(
    user_id: int,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    """Assign super admin role to a user (Super Admin only)"""
    super_admin_role = role_service.get_role_by_name("super_admin")
    if not super_admin_role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Super admin role not found"
        )

    # assigner_is_super_admin=True: without it the service always refuses, even for a super admin
    user_role = role_service.assign_role_to_user(
        user_id, super_admin_role.id, current_user.id, assigner_is_super_admin=True
    )
    logger.info(f"Super admin role assigned to user {user_id} by {current_user.id}")
    return {"detail": "Super admin role assigned successfully", "user_role": user_role}

@router.delete("/remove-super-admin/{user_id}")
def remove_super_admin_role(
    user_id: int,
    role_service: RoleService = Depends(get_role_service),
    current_user: User = Depends(require_roles(RoleEnum.SUPER_ADMIN))
):
    """Remove super admin role from a user (Super Admin only)"""
    # Prevent removing super admin from self
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot remove super admin role from yourself"
        )

    super_admin_role = role_service.get_role_by_name("super_admin")
    if not super_admin_role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Super admin role not found"
        )

    success = role_service.remove_role_from_user(user_id, super_admin_role.id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Super admin role assignment not found"
        )

    logger.info(f"Super admin role removed from user {user_id} by {current_user.id}")
    return {"detail": "Super admin role removed successfully"}
