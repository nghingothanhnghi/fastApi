# app/user/utils/module_access.py
# Business modules are switched on per tenant by the platform admin (PATCH /tenants/{id} {"modules": [...]}).
# A business router protects itself with ONE line and gets the authenticated user back, like get_current_user:
#
#   router = APIRouter(prefix="/tables", dependencies=[Depends(require_module("billiard"))])
#   ...or per endpoint:  current_user: User = Depends(require_module("hydro"))
#
# A tenant without the module gets 403; the platform super admin is never blocked.
from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.user.models.client import Client
from app.user.models.user import User
from app.user.utils.tenant import KNOWN_MODULES, load_modules
from app.user.utils.token import get_current_user


def require_module(module: str):
    if module not in KNOWN_MODULES:
        raise ValueError(f"Unknown module '{module}'. Add it to KNOWN_MODULES in app/user/utils/tenant.py")

    def dependency(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
        if current_user.is_super_admin():
            return current_user
        tenant = db.get(Client, current_user.client_id)
        if tenant is not None and module not in load_modules(tenant.modules):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=f"The '{module}' module is not enabled for your organization"
            )
        return current_user

    return dependency
