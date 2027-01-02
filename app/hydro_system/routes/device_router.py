# app/hydro_system/routes/device_router.py

from fastapi import APIRouter, Query, Depends, Body, Path
from sqlalchemy.orm import Session
from typing import Optional, List

from app.hydro_system.helpers.permissions import require_equipment_admin, require_equipment_editor, can_edit_equipment
from app.database import get_db
from app.user.utils.token import get_current_user
from app.user.utils.role_requirements import require_roles
from app.user.enums.role_enum import RoleEnum
from app.user.models.user import User
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.schemas.device import (
    HydroDeviceCreate, HydroDeviceUpdate, HydroDeviceOut
)
from app.hydro_system.controllers import device_controller
from app.hydro_system.services.device_service import hydro_device_service
from app.user.utils.tenant import resolve_client_id



device_router = APIRouter()

# ========================
# 📦 DEVICE (ESP32) CRUD ENDPOINTS
# ========================
@device_router.get("", response_model=List[HydroDeviceOut])
def get_devices(
    user_id: Optional[int] = Query(None),
    client_id: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all devices or filter by user_id or client_id. 
    Defaults to current user's client_id if none provided.
    SuperAdmin can view all devices.
    """
    if current_user.is_super_admin():
        return device_controller.get_all_devices(db, skip=skip, limit=limit)

    if user_id is not None:
        return [d for d in hydro_device_service.get_visible_devices(db, current_user) if d.user_id == user_id]

    resolve_client_id(current_user, client_id)   # 404 for another tenant
    if not current_user.client_id:               # no organisation: never list every unassigned device
        return hydro_device_service.get_visible_devices(db, current_user)[skip:skip + limit]

    return device_controller.get_devices_by_client(db, current_user.client_id, skip=skip, limit=limit)


@device_router.get("/{device_id}", response_model=HydroDeviceOut)
def get_device(
    device_id: int = Path(..., gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get a device by ID"""
    device = device_controller.get_device(db, device_id)
    device_controller._ensure_device_access(device, current_user)
    return device


@device_router.post("", response_model=HydroDeviceOut, status_code=201)
def create_device(
    device_in: HydroDeviceCreate = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a new device and auto-assign current user's user_id and client_id"""
    # Inject authenticated user details
    device_in.user_id = current_user.id
    device_in.client_id = current_user.client_id
    """Create a new device"""
    if not can_edit_equipment(current_user):
        device_controller.refuse_new_device(db, device_in.device_id, current_user)
    return device_controller.create_device(db, device_in)


@device_router.put("/{device_id}", response_model=HydroDeviceOut)
def update_device(
    device_id: int = Path(..., gt=0),
    updates: HydroDeviceUpdate = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update an existing device"""
    """Update an existing device. Restricted to the device's owner,
    same-client users, or SUPER_ADMIN - see
    device_controller._ensure_device_access."""
    if not can_edit_equipment(current_user):
        return device_controller.unchanged_device(db, device_id, updates, current_user)
    return device_controller.update_device(db, device_id, updates, current_user)


@device_router.delete("/{device_id}", dependencies=[Depends(require_equipment_admin)])
def delete_device(
    device_id: int = Path(..., gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete a device by ID. Same ownership restriction as update."""
    return device_controller.delete_device(db, device_id, current_user)

@device_router.post("/{device_id}/activate", dependencies=[Depends(require_equipment_editor)])
def activate_device(
    device_id: int = Path(..., gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    ):
    """Activate a specific device (enable heartbeat + hardware activation)"""
    return device_controller.activate_device(db, device_id, current_user)
 
@device_router.post("/{device_id}/deactivate", dependencies=[Depends(require_equipment_editor)])
def deactivate_device(
    device_id: int = Path(..., gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    ):
    """Deactivate a specific device (disable heartbeat + shut down hardware)"""
    return device_controller.deactivate_device(db, device_id, current_user)

@device_router.post("/location/{location}/control")
def control_devices_by_location(
    location: str = Path(..., min_length=1),
    on: bool = Query(..., description="true to turn ON, false to turn OFF"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Control all devices at a specific location (turns on/off all actuators on those devices)"""
    return device_controller.control_devices_by_location(db, location, on, current_user)
