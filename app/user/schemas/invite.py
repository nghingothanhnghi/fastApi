# app/user/schemas/invite.py
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.user.utils.password_policy import validate_password


class InviteCreate(BaseModel):
    email: EmailStr
    role: str = Field("user", min_length=2, max_length=50)
    client_id: Optional[str] = None              # only the platform super admin may target another tenant


class InviteOut(BaseModel):
    id: int
    email: str
    role_name: str
    status: str                                  # pending | accepted | revoked | expired
    created_at: datetime
    expires_at: datetime


class InviteLookup(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)


class InviteLookupOut(BaseModel):
    email: str
    tenant_name: str
    role: str
    existing_account: bool = False   # True: sign in, then POST /invites/accept-existing


class InviteAccept(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)
    username: str = Field(..., min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(..., max_length=128)
    first_name: Optional[str] = Field(None, max_length=100)
    last_name: Optional[str] = Field(None, max_length=100)
    phone_number: Optional[str] = Field(None, max_length=30)

    @field_validator("password")
    @classmethod
    def _password_policy(cls, v: str) -> str:
        return validate_password(v)


class InviteMessage(BaseModel):
    msg: str
