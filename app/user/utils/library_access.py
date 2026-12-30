# app/user/utils/library_access.py
# Shared library data (plants, growth plans, stages, recipes) is read by every
# organisation and written only by platform System Administrators.
from fastapi import Depends

from app.user.enums.role_enum import RoleEnum
from app.user.utils.role_requirements import require_roles

LIBRARY_ADMIN = [Depends(require_roles(RoleEnum.SUPER_ADMIN))]
