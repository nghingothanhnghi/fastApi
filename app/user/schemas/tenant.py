# app/user/schemas/tenant.py
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.user.utils.tenant import KNOWN_MODULES


def _check_modules(value):
    if value is None:
        return value
    unknown = [m for m in value if m not in KNOWN_MODULES]
    if unknown:
        raise ValueError(f"Unknown module(s): {unknown}. Known: {list(KNOWN_MODULES)}")
    return value


class TenantOut(BaseModel):
    id: str
    name: str
    is_active: bool
    owner_user_id: Optional[int] = None
    created_at: Optional[datetime] = None
    modules: List[str] = Field(default_factory=list)      # enabled business modules, for hiding menus
    user_count: Optional[int] = None

    model_config = {"from_attributes": True}


class TenantRename(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)


class TenantCreate(BaseModel):
    """Platform super admin creates a tenant and invites its first admin."""
    name: str = Field(..., min_length=2, max_length=100)
    admin_email: EmailStr
    modules: Optional[List[str]] = None             # default: DEFAULT_TENANT_MODULES

    _validate_modules = field_validator("modules")(_check_modules)


class TenantPlatformUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=100)
    is_active: Optional[bool] = None            # False = suspend the tenant
    modules: Optional[List[str]] = None         # which business modules the tenant may use

    _validate_modules = field_validator("modules")(_check_modules)


class TenantDomainCreate(BaseModel):
    hostname: str = Field(..., min_length=1, max_length=253)


class TenantDomainUpdate(BaseModel):
    is_primary: Optional[bool] = None
    enabled: Optional[bool] = None


class TenantDomainVerification(BaseModel):
    method: str
    record_name: str
    expected_value: str


class TenantDomainOut(BaseModel):
    id: str
    hostname: str
    status: str
    is_primary: bool
    verified_at: Optional[datetime] = None
    verification: TenantDomainVerification


class MemberRoleAssign(BaseModel):
    role: str = Field(..., min_length=2, max_length=50)


class MemberStatus(BaseModel):
    is_active: bool
