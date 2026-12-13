# app/user/schemas/password_reset.py
# Schemas for the 3-step password reset (request code -> verify code -> confirm new password).
from pydantic import BaseModel, EmailStr, Field, field_validator


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetVerify(BaseModel):
    email: EmailStr
    code: str = Field(..., pattern=r"^\d{6}$", description="6-digit code from the email")


class PasswordResetVerifyResponse(BaseModel):
    reset_token: str
    token_type: str = "reset"
    expires_in: int = Field(..., description="Seconds the token stays valid")


class PasswordResetConfirm(BaseModel):
    reset_token: str = Field(..., min_length=20, max_length=200)
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _bcrypt_limit(cls, v: str) -> str:
        # bcrypt only uses the first 72 bytes; refuse longer input instead of silently truncating it.
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password is too long (max 72 bytes)")
        return v


class PasswordResetMessage(BaseModel):
    msg: str
