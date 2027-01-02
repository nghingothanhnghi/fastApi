# app/utils/token.py
# Token-related functions
from app.utils.clock import utcnow
import os
from datetime import datetime, timedelta
from jose import JWTError, jwt

from fastapi import Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from dotenv import load_dotenv

from app.database import get_db
from app.user import user as crud_user
from app.user.models.user import User
from app.user.models.client import Client
from app.user.services import tenant_context

# Load environment variables
load_dotenv()

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    raise ValueError(
        "SECRET_KEY is not set in the environment. "
        "Refusing to start with an insecure fallback JWT signing key."
    )

ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 43200))


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

def create_access_token(data: dict, expires_delta: timedelta = None):
    to_encode = data.copy()
    expire = utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

def ensure_tenant_active(db: Session, user: User) -> None:
    """A suspended tenant cannot use the API. The platform super admin is never locked out."""
    if user.is_super_admin():
        return
    tenant = db.get(Client, user.client_id)
    if tenant is not None and not tenant.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This tenant is suspended")


def apply_selected_tenant(db: Session, user: User, payload: dict) -> None:
    """Honour the token's tenant ("cid"), only while the person is still a member of it."""
    selected = payload.get("cid") or user.home_client_id
    if selected != user.home_client_id and not tenant_context.is_member(db, user, selected):
        # Never fall back to the home tenant: the caller would write there believing it is the selected one.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="You are no longer a member of the selected tenant. Sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    tenant_context.act_in(db, user, selected)
    user.__dict__["_is_actor"] = True


def get_current_user(
        token: str = Depends(oauth2_scheme), 
        db: Session = Depends(get_db)
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    # user = crud_user.get_user_by_username(db, username)
    # if not user or not user.is_active:
    #     raise credentials_exception  # ✅ Ensure we raise here
    # return user

    user = crud_user.get_user_by_username(db, username)
    if not user or not user.is_active:
        raise credentials_exception
    apply_selected_tenant(db, user, payload)
    ensure_tenant_active(db, user)
    return user


def get_current_user_optional(request: Request, db: Session = Depends(get_db)) -> User | None:
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return None

    token = auth_header[len("Bearer "):]
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            return None
    except JWTError:
        return None

    # user = crud_user.get_user_by_username(db, username)
    # return user

    user = crud_user.get_user_by_username(db, username)
    if user is not None and not user.is_active:
        return None
    if user is not None:
        apply_selected_tenant(db, user, payload)
        ensure_tenant_active(db, user)
    return user


def require_permission(permission: str):
    """Dependency factory to check for specific permissions"""
    def permission_checker(current_user: User = Depends(get_current_user)) -> User:
        if not current_user.has_permission(permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission}' required"
            )
        return current_user
    return permission_checker
