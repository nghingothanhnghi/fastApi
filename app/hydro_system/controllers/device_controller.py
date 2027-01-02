# app/hydro_system/controllers/hydro_device_controller.py
# Define your controller functions device (esp32 controller)
from fastapi import HTTPException
from sqlalchemy.orm import Session
from app.hydro_system.services.device_service import hydro_device_service
from app.hydro_system.schemas.device import HydroDeviceCreate, HydroDeviceUpdate
from app.hydro_system.models.device import HydroDevice
from app.user.models.user import User
from app.user.enums.role_enum import RoleEnum
from app.core.logging_config import get_logger

logger = get_logger(__name__)

def _ensure_device_access(device: HydroDevice, current_user: User) -> None:
    """
    Ownership/tenant check for a single device, mirroring the pattern
    actuator_controller.validate_actuator_access already uses for
    actuator routes. SUPER_ADMIN bypasses (same rule get_devices()
    already applies for listing). Everyone else must own the device
    outright (user_id match) or belong to the same client/tenant
    (client_id match, when the device has one).
 
    Call this in every single-device write path (update, delete,
    activate/deactivate) - GET-by-id is intentionally left alone here
    since read access wasn't the reported gap, but the same check
    should probably be added there too if devices are meant to be
    private per-tenant rather than just not-writable-by-others.
    """
    if current_user.is_super_admin():
        return
    if current_user.owns_personally(device.user_id, device.client_id):
        return
    if device.client_id is not None and device.client_id == current_user.client_id:
        return
    raise HTTPException(status_code=403, detail="Not authorized for this device")

def create_device(db: Session, device_in: HydroDeviceCreate) -> HydroDevice:
    return hydro_device_service.create_device(db, device_in)

# A controller board signs in as a person who may not be allowed to edit equipment.
# On every boot it re-registers itself and re-sends its location. Neither changes anything,
# so these two answer as before; anything that would write is refused.
_EDITORS_ONLY = "Only an administrator or manager can add or edit equipment"

def refuse_new_device(db: Session, device_id: str, current_user: User) -> None:
    existing = db.query(HydroDevice).filter(HydroDevice.device_id == device_id).first()
    if existing:
        _ensure_device_access(existing, current_user)
        raise HTTPException(status_code=400, detail="Device ID already exists.")
    raise HTTPException(status_code=403, detail=_EDITORS_ONLY)

def unchanged_device(db: Session, device_id: int, updates: HydroDeviceUpdate, current_user: User) -> HydroDevice:
    device = get_device(db, device_id)
    _ensure_device_access(device, current_user)
    changes = updates.model_dump(exclude_unset=True)
    if any(getattr(device, name, None) != value for name, value in changes.items()):
        raise HTTPException(status_code=403, detail=_EDITORS_ONLY)
    return device

def get_or_create_default_device(db: Session) -> HydroDevice:
    return hydro_device_service.get_or_create_default_device(db)

def get_device(db: Session, device_id: int) -> HydroDevice:
    device = hydro_device_service.get_device(db, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device

def get_devices_by_user(db: Session, user_id: int):
    devices = hydro_device_service.get_devices_by_user(db, user_id)
    return devices or []   # Always return a list

def get_devices_by_client(db: Session, client_id: str, skip: int = 0, limit: int = 100):
    devices = hydro_device_service.get_devices_by_client(db, client_id, skip=skip, limit=limit)
    return devices or []


def get_all_devices(db: Session, skip: int = 0, limit: int = 100):
    devices = hydro_device_service.get_all_devices(db, skip, limit)
    return devices or []

def update_device(db: Session, device_id: int, updates: HydroDeviceUpdate, current_user: User):
    device = hydro_device_service.get_device(db, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    _ensure_device_access(device, current_user)
    if not current_user.is_super_admin() and "client_id" in updates.model_fields_set:
        if updates.client_id not in (None, device.client_id):
            raise HTTPException(status_code=403, detail="Only the platform can move a device to another organisation")
        updates.model_fields_set.discard("client_id")      # an empty value must not clear the owner
    return hydro_device_service.update_device(db, device, updates)
 
def delete_device(db: Session, device_id: int, current_user: User):
    device = hydro_device_service.get_device(db, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    _ensure_device_access(device, current_user)
    hydro_device_service.delete_device(db, device, current_user.is_super_admin())
    return {"detail": "Device deleted successfully"}
 
# Activation helpers
def activate_device(db: Session, device_id: int, current_user: User):
    device = hydro_device_service.get_device(db, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    _ensure_device_access(device, current_user)
    return hydro_device_service.set_device_active(db, device_id, True)
 
def deactivate_device(db: Session, device_id: int, current_user: User):
    device = hydro_device_service.get_device(db, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    _ensure_device_access(device, current_user)
    return hydro_device_service.set_device_active(db, device_id, False)


# High-level device control (delegates to service)
def control_devices_by_location(db: Session, location: str, on: bool, current_user: User) -> dict:
    return hydro_device_service.control_devices_by_location(db, location, on, current_user)
