# app/user/utils/ws_auth.py
# Login + module check for WebSockets (no Authorization header there): connect with ?token=<JWT>.
from typing import Optional, Tuple

from fastapi import HTTPException

from app.database import SessionLocal
from app.user.utils.module_access import require_module
from app.user.utils.token import get_current_user


def check_ws_access(token: Optional[str], module: str) -> Tuple[Optional[int], Optional[str]]:
    """(user_id, None) when allowed, else (None, reason). Same rules as the HTTP dependencies."""
    if not token:
        return None, "Missing token"
    db = SessionLocal()                               # short-lived: a socket must not hold a connection
    try:
        user = get_current_user(token=token, db=db)
        require_module(module)(current_user=user, db=db)
        return user.id, None
    except HTTPException as e:
        return None, str(e.detail)
    finally:
        db.close()
