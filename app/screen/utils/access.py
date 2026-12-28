# app/screen/utils/access.py
# Screens follow the Android rules: signed in, tenant active, `android` module, own device.
from app.android_system.services.device_ownership import can_access
from app.android_system.utils.access import require_android_user, require_own_device
from app.database import SessionLocal
from app.user.utils.token import get_current_user
from app.user.utils.ws_auth import check_ws_access

require_screen_user = require_android_user


def check_stream_access(token: str | None, device_serial: str) -> str | None:
    """Returns a refusal reason, or None if allowed."""
    _, reason = check_ws_access(token, "android")
    if reason:
        return reason
    db = SessionLocal()
    try:
        return None if can_access(db, get_current_user(token=token, db=db), device_serial) else f"Device {device_serial} not found"
    finally:
        db.close()
