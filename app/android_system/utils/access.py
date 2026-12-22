# app/android_system/utils/access.py
# One place for "may this user use this phone?": signed in, tenant active, `android` module, own device.
from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.android_system.services.device_ownership import can_access
from app.database import get_db
from app.user.models.user import User
from app.user.utils.module_access import require_module

require_android_user = require_module("android")


def require_own_device(
    device_serial: str, current_user: User = Depends(require_android_user), db: Session = Depends(get_db)
) -> User:
    """404 for another tenant's phone, so its existence is not revealed."""
    if not can_access(db, current_user, device_serial):
        raise HTTPException(status_code=404, detail=f"Device {device_serial} not found")
    return current_user
