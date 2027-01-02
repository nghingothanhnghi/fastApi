# app/user/utils/permission_catalog.py
# What the UI asks before it shows a page or a button. Each key mirrors the rule the server
# enforces on the matching routes, so the frontend never has to compare role names.
# Change the rule on a route -> change it here too.
from app.billiard.utils.permissions import ALL_PERMISSIONS as BILLIARD_PERMISSIONS, has_billiard_permission
from app.user.enums.role_enum import RoleEnum

ADMIN = (RoleEnum.ADMIN.value,)
MANAGER = (RoleEnum.ADMIN.value, RoleEnum.MANAGER.value)
EDITOR = (RoleEnum.ADMIN.value, RoleEnum.MODERATOR.value)

# Granted by role, like require_roles() on the routes. super_admin always passes.
ROLE_GRANTS = {
    "tenant.admin": ADMIN,          # admin-only pages (scheduler health, role assignment)
    "tenant.update": ADMIN,
    "members.manage": ADMIN,        # members, invitations, GET /users
    "product.manage": MANAGER,
    "hydro.emergency_release": MANAGER,
    "hydro.equipment.edit": MANAGER,    # add/edit devices, actuators, schedules, thresholds, batches, irrigation
    "hydro.equipment.delete": ADMIN,    # delete devices, actuators and batches
    "billiard.manage": MANAGER,
    "cms.content.edit": EDITOR,
    "cms.content.admin": ADMIN,
}

# Checked with User.has_permission() on the routes (role `permissions`, including "*").
STORED = ("tenant.domain.manage",)


# The routes behind these keys also sit behind require_module(); a switched-off module grants nothing.
MODULE_OF = {
    "product.manage": "product",
    "hydro.emergency_release": "hydro",
    "hydro.equipment.edit": "hydro",
    "hydro.equipment.delete": "hydro",
    "billiard.manage": "billiard",
    "cms.content.edit": "cms",
    "cms.content.admin": "cms",
    **{key: "billiard" for key in BILLIARD_PERMISSIONS},
}


def granted_permissions(user, modules) -> set[str]:
    """`modules`: those enabled for the tenant the user acts in (ignored for super_admin)."""
    super_admin = user.is_super_admin()
    granted = {key for key, roles in ROLE_GRANTS.items() if super_admin or any(user.has_role(r) for r in roles)}
    granted.update(key for key in STORED if user.has_permission(key))
    granted.update(key for key in BILLIARD_PERMISSIONS if has_billiard_permission(user, key))
    if not super_admin:
        granted = {key for key in granted if key not in MODULE_OF or MODULE_OF[key] in modules}
    return granted
