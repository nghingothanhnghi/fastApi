# app/user/routes/auth_router.py

from app.utils.clock import utcnow
from datetime import timezone
from datetime import datetime
from typing import List

from fastapi import APIRouter, HTTPException, Depends
from jose import jwt
from pydantic import BaseModel
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.database import get_db
from app.user import user as crud_user
from app.user.models.user import User
from app.user.schemas.user import UserOut, UserWithRoles
from app.user.schemas.token import Token
from app.user.utils.security import verify_password
from app.user.models.client import Client
from app.user.services import tenant_context
from app.user.utils.token import ALGORITHM, SECRET_KEY, create_access_token, get_current_user, oauth2_scheme

router = APIRouter(prefix="/auth", tags=["Auth"])

@router.post("/login", response_model=Token)
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = crud_user.get_user_by_username(db, form_data.username)
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    # Checked after the password, so only the account's owner learns that it is deactivated.
    tenant_context.ensure_account_active(user)

    access_token = create_access_token(data=tenant_context.login_claims(db, user))
    return {"access_token": access_token, "token_type": "bearer"}

@router.get("/me", response_model=UserWithRoles)
def read_users_me(current_user: User = Depends(get_current_user)):
    return current_user


class TenantChoice(BaseModel):
    client_id: str
    name: str
    is_active: bool
    is_home: bool
    is_current: bool
    roles: List[str]


class SwitchTenant(BaseModel):
    client_id: str


@router.get("/my-tenants", response_model=List[TenantChoice])
def my_tenants(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The tenants the caller can switch between."""
    return tenant_context.list_tenants(db, current_user)


@router.post("/switch-tenant", response_model=Token)
def switch_tenant(
    data: SwitchTenant,
    token: str = Depends(oauth2_scheme),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """A new token acting in another of the caller's tenants. It expires when the old one would have."""
    tenant = db.get(Client, data.client_id)
    if tenant is None or not tenant_context.is_member(db, current_user, data.client_id):
        raise HTTPException(status_code=404, detail="Tenant not found")
    if not tenant.is_active and not current_user.is_super_admin():
        raise HTTPException(status_code=403, detail="This tenant is suspended")
    expires = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])["exp"]
    claims = {"sub": current_user.username}
    if data.client_id != current_user.home_client_id:
        claims["cid"] = data.client_id
    new_token = create_access_token(claims, expires_delta=datetime.fromtimestamp(expires, timezone.utc).replace(tzinfo=None) - utcnow())
    return {"access_token": new_token, "token_type": "bearer"}
