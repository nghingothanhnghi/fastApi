# app/user/user.py
# This module contains functions for user management operations such as creating, updating, deleting users,
# and handling password reset codes. It interacts with the database using SQLAlchemy ORM.
from app.utils.clock import utcnow
from fastapi import HTTPException
from app.user.models.client import Client
from app.user.utils.tenant import default_modules, dump_modules

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload
from app.user.models.user import User
from app.user.enums.role_enum import RoleEnum
from app.user.services.role_service import RoleService 
from app.user.models.role import Role
from app.user.models.user_role import UserRole
from app.user.services import tenant_context
from app.hydro_system.models.device import HydroDevice
from app.user.schemas.user import UserCreate, UserUpdate
from app.user.utils.security import hash_password
from datetime import datetime
from typing import List
import string
from uuid import uuid4
from sqlalchemy.exc import IntegrityError
from app.user.models.system_init import SystemInitLock

def get_user(db: Session, user_id: int):
    return (
        db.query(User)
        .options(
            joinedload(User.created_by),
            joinedload(User.user_roles).joinedload(UserRole.role)
        )
        .filter(User.id == user_id)
        .first()
    )

def get_user_by_username(db: Session, username: str):
    return (
        db.query(User)
        .options(
            joinedload(User.created_by),
            joinedload(User.user_roles).joinedload(UserRole.role)
        )
        .filter(User.username == username)
        .first()
    )

def get_users_by_client(db: Session, client_id: str, skip: int = 0, limit: int = 100):
    users = (
        db.query(User)
        .options(joinedload(User.user_roles).joinedload(UserRole.role))  # Optional: eager load roles
        .filter(User.id.in_(tenant_context.member_ids(client_id)))
        .offset(skip)
        .limit(limit)
        .all()
    )
    return [tenant_context.view_in(db, u, client_id) for u in users]

def get_user_by_email(db: Session, email: str):
    return db.query(User).filter(User.email == email).first()

def get_all_users(db: Session):
    return (
        db.query(User)
        .options(
            joinedload(User.user_roles).joinedload(UserRole.role)  # ✅ Load roles deeply
        )
        .all()
    )

# def create_user(
#     db: Session, 
#     user: UserCreate,
#     current_user: User | None  # None = anonymous (bootstrap OR public self-signup)
#     ):

#     role_service = RoleService(db)
#     is_bootstrap = False

#     if current_user is None:
#         # Try to atomically claim the "first user" slot.
#         try:
#             db.add(SystemInitLock(id=1))
#             db.flush()
#             is_bootstrap = True
#         except IntegrityError:
#             # Lock already claimed -> this is just a normal public
#             # self-signup, not the first user. Fall through.
#             db.rollback()
#             is_bootstrap = False

#     hashed_pw = hash_password(user.password)

#     user_data = user.dict()
#     user_data.pop("password")

#     # Bootstrap and public self-signup both get their own fresh client_id;
#     # admin-created users inherit the admin's client_id.
#     user_data["client_id"] = current_user.client_id if current_user else str(uuid4())
#     user_data["created_by_id"] = current_user.id if current_user else None

#     db_user = User(**user_data, hashed_password=hashed_pw)
#     db.add(db_user)
#     db.flush()  # Required to get db_user.id

#     if is_bootstrap:
#         role_service.create_default_roles()
#         super_admin_role = db.query(Role).filter_by(name=RoleEnum.SUPER_ADMIN).first()
#         db.add(UserRole(
#             user_id=db_user.id,
#             role_id=super_admin_role.id,
#             assigned_by=db_user.id,
#             assigned_at=utcnow()
#         ))
#     else:
#         user_role = db.query(Role).filter_by(name=RoleEnum.USER).first()
#         if user_role:
#             db.add(UserRole(
#                 user_id=db_user.id,
#                 role_id=user_role.id,
#                 assigned_by=(current_user.id if current_user else db_user.id),
#                 assigned_at=utcnow()
#             ))

#     db.commit()
#     db.refresh(db_user)
#     return db_user

def create_user(
    db: Session,
    user: UserCreate,
    current_user: User | None  # None = anonymous: bootstrap (first ever user) OR a new tenant signing up
    ):

    # Case-insensitive: the unique constraint alone would let Anna@x.com and anna@x.com both register.
    # Checked before anything is written, so a refused signup leaves no organisation behind.
    email = str(user.email).strip().lower()
    if db.query(User.id).filter(func.lower(User.email) == email).first():
        raise HTTPException(status_code=400, detail="Email already exists")

    role_service = RoleService(db)
    is_bootstrap = False

    if current_user is None:
        # Try to atomically claim the "first user" slot.
        try:
            db.add(SystemInitLock(id=1))
            db.flush()
            is_bootstrap = True
        except IntegrityError:
            # Lock already claimed -> this is a tenant registering itself, not the first user.
            db.rollback()
            is_bootstrap = False

    user_data = user.model_dump()
    password = user_data.pop("password")
    tenant_name = (user_data.pop("tenant_name", None) or "").strip()
    requested_client_id = user_data.pop("client_id", None)

    new_tenant = None
    if current_user is None:
        # A public signup always creates a NEW tenant (tenant); the signer becomes its admin.
        if not is_bootstrap and not tenant_name:
            raise HTTPException(status_code=400, detail="tenant_name is required to register a tenant")
        client_id = str(uuid4())
        new_tenant = Client(
            id=client_id, name=tenant_name or "Default Tenant", is_active=True,
            modules=dump_modules(default_modules()),      # business modules this tenant may use
        )
        db.add(new_tenant)
    elif current_user.is_super_admin() and requested_client_id:
        # Platform super admin may create a user inside any existing tenant.
        if db.get(Client, requested_client_id) is None:
            raise HTTPException(status_code=404, detail="Tenant not found")
        client_id = requested_client_id
    else:
        # Tenant admins can only create users inside their own tenant.
        client_id = current_user.client_id

    user_data["client_id"] = client_id
    user_data["created_by_id"] = current_user.id if current_user else None
    user_data["email"] = str(user_data["email"]).strip().lower()

    db_user = User(**user_data, hashed_password=hash_password(password))
    db.add(db_user)
    db.flush()  # Required to get db_user.id

    if new_tenant is not None:
        new_tenant.owner_user_id = db_user.id

    if is_bootstrap:
        role_service.create_default_roles()
        super_admin_role = db.query(Role).filter_by(name=RoleEnum.SUPER_ADMIN).first()
        db.add(UserRole(
            user_id=db_user.id, role_id=super_admin_role.id,
            assigned_by=db_user.id, assigned_at=utcnow()
        ))
    else:
        # New tenant -> its founder is the tenant (tenant) admin; user created by an admin -> plain user.
        role_name = RoleEnum.ADMIN if current_user is None else RoleEnum.USER
        role = db.query(Role).filter_by(name=role_name).first()
        if role:
            db.add(UserRole(
                user_id=db_user.id, role_id=role.id,
                assigned_by=(current_user.id if current_user else db_user.id),
                assigned_at=utcnow()
            ))

    db.commit()
    db.refresh(db_user)
    return db_user

def update_user(db: Session, user_id: int, user_update: UserUpdate):
    user = get_user(db, user_id)
    if not user:
        return None

    update_data = user_update.model_dump(exclude_unset=True)
    
    if "password" in update_data and update_data["password"]:
        from app.user.utils.security import hash_password
        update_data["hashed_password"] = hash_password(update_data.pop("password"))
    
    for key, value in update_data.items():
        setattr(user, key, value)
    db.commit()
    db.refresh(user)
    return user


def _hand_over_guest_devices(db: Session, user: User) -> None:
    """Deleting an account cascades to its devices. Those of OTHER tenants are first given to that tenant."""
    rows = db.query(HydroDevice.client_id).join(Client, Client.id == HydroDevice.client_id).filter(
        HydroDevice.user_id == user.id, HydroDevice.client_id != user.home_client_id
    ).distinct().all()
    for (client_id,) in rows:
        tenant = db.get(Client, client_id)
        heirs = db.query(User).filter(User.id.in_(tenant_context.member_ids(client_id)), User.id != user.id).all()
        heirs.sort(key=lambda u: (
            u.id != tenant.owner_user_id,
            not any(r.name == RoleEnum.ADMIN.value for r in tenant_context.roles_in(db, u, client_id)),
            not u.is_active, u.id,
        ))
        if not heirs:
            raise ValueError("This account owns devices of another organisation that has nobody to take them over.")
        db.query(HydroDevice).filter(HydroDevice.user_id == user.id, HydroDevice.client_id == client_id) \
            .update({HydroDevice.user_id: heirs[0].id}, synchronize_session=False)
    db.expire(user, ["devices_hydro"])          # otherwise the cascade still sees the handed-over rows


def delete_user(db: Session, user_id: int):

    user = get_user(db, user_id)
    if not user:
        raise Exception("User not found.")

    if user.is_super_admin():
        remaining = (
            db.query(User)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .filter(Role.name == RoleEnum.SUPER_ADMIN, User.id != user_id)
            .count()
        )
        if remaining == 0:
            raise ValueError("Cannot delete the last remaining Super Admin.")

    if tenant_context.is_only_admin_somewhere(db, user):
        raise ValueError("Cannot delete the last admin of this tenant.")

    total_users = db.query(User).count()
    if total_users <= 1:
        raise ValueError("Cannot delete the only remaining user in the system.")

    _hand_over_guest_devices(db, user)
    db.delete(user)
    db.commit()
    return user
