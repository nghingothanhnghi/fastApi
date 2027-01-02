# app/hydro_system/helpers/permissions.py
# Who may change hydroponic equipment, inside the organisation they are acting in.
# Ownership is checked separately (helpers/access.py); both must pass.
#   delete devices and actuators ............ admin
#   add and edit devices, actuators, schedules, thresholds .. admin, manager
#   view, switch on/off, Emergency Stop ..... every member
# super_admin always passes. Keep permission_catalog.py in step.
from app.user.enums.role_enum import RoleEnum
from app.user.utils.role_requirements import require_roles

EQUIPMENT_EDITORS = (RoleEnum.ADMIN, RoleEnum.MANAGER)

require_equipment_editor = require_roles(*EQUIPMENT_EDITORS)
require_equipment_admin = require_roles(RoleEnum.ADMIN)


def can_edit_equipment(user) -> bool:
    return user.is_super_admin() or any(user.has_role(role) for role in EQUIPMENT_EDITORS)
