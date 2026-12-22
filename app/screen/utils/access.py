# app/screen/utils/access.py
# One place for "may this user see screens?": signed in, tenant active, `android` module, own device.
from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.android_system.services.device_ownership import can_access
from app.database import SessionLocal, get_db
from app.user.models.user import User
from app.user.utils.module_access import require_module
from app.user.utils.token import get_current_user

require_screen_user = require_module("android")


def require_own_device(
    device_serial: str, current_user: User = Depends(require_screen_user), db: Session = Depends(get_db)
) -> User:
    """404 for another tenant's phone, so its existence is not revealed."""
    if not can_access(db, current_user, device_serial):
        raise HTTPException(status_code=404, detail=f"Device {device_serial} not found")
    return current_user


def check_stream_access(token: str | None, device_serial: str) -> str | None:
    """Same rules for WebSockets (no Authorization header there). Returns a refusal reason, or None if allowed."""
    if not token:
        return "Missing token"
    db = SessionLocal()
    try:
        user = get_current_user(token=token, db=db)
        require_screen_user(current_user=user, db=db)
        require_own_device(device_serial, current_user=user, db=db)
        return None
    except HTTPException as e:
        return str(e.detail)
    finally:
        db.close()
