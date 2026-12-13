# app/user/routes/password_reset_router.py
# Same 3 routes as before (/forgot, /verify-code, /reset). Rules live in password_reset_service.
# What changed: /verify-code now also returns a single-use reset_token, and /reset needs that token
# (no more email + new_password alone). The spec paths /reset/request, /reset/verify, /reset/confirm are aliases.
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.utils.email import send_reset_code_email
from app.user.schemas.password_reset import PasswordResetRequest, PasswordResetVerify, PasswordResetConfirm
from app.user.services.password_reset_service import password_reset_service, PasswordResetError

router = APIRouter(prefix="/password", tags=["Password Reset"])


@router.post("/forgot")
@router.post("/reset/request", include_in_schema=False)
def request_reset_code(
    data: PasswordResetRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):
    # Same answer whether the email exists, is inactive, or is rate limited.
    code = password_reset_service.request_code(db, data.email)
    if code:
        background_tasks.add_task(send_reset_code_email, data.email, code)

    return {"msg": "If that email is registered, a reset code has been sent"}


@router.post("/verify-code")
@router.post("/reset/verify", include_in_schema=False)
def verify_code(data: PasswordResetVerify, db: Session = Depends(get_db)):
    try:
        token, expires_in = password_reset_service.verify_code(db, data.email, data.code)
    except PasswordResetError:
        raise HTTPException(status_code=400, detail="Invalid or expired code")
    return {"msg": "Code verified", "reset_token": token, "token_type": "reset", "expires_in": expires_in}


@router.post("/reset")
@router.post("/reset/confirm", include_in_schema=False)
def reset_password(data: PasswordResetConfirm, db: Session = Depends(get_db)):
    try:
        password_reset_service.confirm_password(db, data.reset_token, data.new_password)
    except PasswordResetError:
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")
    return {"msg": "Password reset successful"}

