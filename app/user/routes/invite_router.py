# app/user/routes/invite_router.py
# Staff invitations. Tenant admins manage them; the two public endpoints are used from the e-mailed link.
#   POST   /invites          invite an e-mail with a role (admin of the tenant, or platform super admin)
#   GET    /invites          the tenant's invitations
#   DELETE /invites/{id}     revoke a pending invitation
#   POST   /invites/lookup   public: what does this token invite me to?
#   POST   /invites/accept   public: choose username + password and join the tenant
#   POST   /invites/accept-existing   signed in: an existing account joins the tenant
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.user.enums.role_enum import RoleEnum
from app.user.models.user import User
from app.user.schemas.invite import (
    InviteAccept, InviteCreate, InviteLookup, InviteLookupOut, InviteMessage, InviteOut,
)
from app.user.services.invite_service import InviteConflict, InviteError, invite_service, invite_status
from app.user.utils.role_requirements import require_roles
from app.user.utils.tenant import resolve_client_id
from app.user.utils.token import get_current_user
from app.utils.invite_email import send_invite_email

router = APIRouter(prefix="/invites", tags=["Invitations"])

_ROLE_LABELS = {"admin": "Tenant administrator", "manager": "Manager", "moderator": "Moderator", "user": "Staff"}


@router.post("", response_model=InviteMessage)
def create_invite(
    data: InviteCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    try:
        invite, token, tenant = invite_service.create_invite(
            db, current_user, data.email, data.role, client_id=data.client_id
        )
    except InviteConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except InviteError as e:
        raise HTTPException(status_code=400, detail=str(e))

    background_tasks.add_task(
        send_invite_email, invite.email, tenant.name, token,
        _ROLE_LABELS.get(invite.role_name, invite.role_name), current_user.username,
    )
    return {"msg": "Invitation sent"}


@router.get("", response_model=List[InviteOut])
def list_invites(
    pending_only: bool = Query(False),
    client_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    tenant_id = resolve_client_id(current_user, client_id)
    return [
        InviteOut(
            id=i.id, email=i.email, role_name=i.role_name, status=invite_status(i),
            created_at=i.created_at, expires_at=i.expires_at,
        )
        for i in invite_service.list_invites(db, tenant_id, only_pending=pending_only)
    ]


@router.delete("/{invite_id}", response_model=InviteMessage)
def revoke_invite(
    invite_id: int,
    client_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN)),
):
    tenant_id = resolve_client_id(current_user, client_id)
    if not invite_service.revoke_invite(db, tenant_id, invite_id):
        raise HTTPException(status_code=404, detail="Invitation not found")
    return {"msg": "Invitation revoked"}


# ---------------------------------------------------------------- public (token holder)
@router.post("/lookup", response_model=InviteLookupOut)
def lookup_invite(data: InviteLookup, db: Session = Depends(get_db)):
    try:
        invite, tenant = invite_service.lookup_invite(db, data.token)
    except InviteError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "email": invite.email, "tenant_name": tenant.name, "role": invite.role_name,
        "existing_account": invite_service.has_account(db, invite.email),
    }


@router.post("/accept", response_model=InviteMessage)
def accept_invite(data: InviteAccept, db: Session = Depends(get_db)):
    try:
        invite_service.accept_invite(
            db, data.token, data.username, data.password,
            first_name=data.first_name, last_name=data.last_name, phone_number=data.phone_number,
        )
    except InviteConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except InviteError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"msg": "Account created. You can now sign in."}


@router.post("/accept-existing", response_model=InviteMessage)
def accept_invite_as_existing_user(
    data: InviteLookup, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    try:
        tenant = invite_service.accept_as_existing(db, data.token, current_user)
    except InviteConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except InviteError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"msg": f"You joined {tenant.name}. Switch to it to start working there."}
