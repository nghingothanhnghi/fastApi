# app/hydro_system/helpers/access.py
# Organisation ownership checks for hydroponic data. Everything operational is
# owned through a HydroDevice (actuator -> device, schedule -> actuator ->
# device, batch -> zone device), so each check walks to the device and applies
# the same rule the Devices routes use. Ids sent by the client are never trusted.
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.hydro_system.controllers.device_controller import _ensure_device_access
from app.hydro_system.models.actuator import HydroActuator
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.models.irrigation import IrrigationSession
from app.hydro_system.models.plant_batch import PlantBatch
from app.hydro_system.models.schedule import HydroSchedule
from app.hydro_system.services.device_service import hydro_device_service
from app.user.models.user import User


def visible_device_ids(db: Session, user: User) -> Optional[list[int]]:
    """Ids the user may see in lists. None means no restriction (platform super admin)."""
    if user.is_super_admin():
        return None
    return [d.id for d in hydro_device_service.get_visible_devices(db, user)]


def require_device(db: Session, user: User, device_id: int) -> HydroDevice:
    device = db.get(HydroDevice, device_id) if device_id is not None else None
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    _ensure_device_access(device, user)
    return device


def _require_through_device(device: Optional[HydroDevice], user: User) -> None:
    if user.is_super_admin():
        return
    if device is None:                 # orphaned row: nobody can be shown to own it
        raise HTTPException(status_code=403, detail="Not authorized for this resource")
    _ensure_device_access(device, user)


def require_actuator(db: Session, user: User, actuator_id: int) -> HydroActuator:
    actuator = db.get(HydroActuator, actuator_id)
    if not actuator:
        raise HTTPException(status_code=404, detail="Actuator not found")
    _require_through_device(actuator.device, user)
    return actuator


def require_schedule(db: Session, user: User, schedule_id: int) -> HydroSchedule:
    schedule = db.get(HydroSchedule, schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")
    actuator = db.get(HydroActuator, schedule.actuator_id)
    _require_through_device(actuator.device if actuator else None, user)
    return schedule


def require_session(db: Session, user: User, session_id: int) -> IrrigationSession:
    session = db.get(IrrigationSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Irrigation session not found")
    device = session.actuator.device if session.actuator else None
    _require_through_device(device, user)
    if device and session.zone_id != device.id:
        _require_through_device(db.get(HydroDevice, session.zone_id), user)
    return session


def require_batch(db: Session, user: User, batch_id: int) -> PlantBatch:
    batch = db.get(PlantBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if user.is_super_admin():
        return batch
    if batch.zone_id is not None and batch.device is not None:
        _ensure_device_access(batch.device, user)        # the zone decides, not the stored column
    elif not (batch.client_id and batch.client_id == user.client_id):
        raise HTTPException(status_code=403, detail="Not authorized for this batch")
    return batch


def batch_scope(db: Session, user: User):
    """SQL condition for the batches a user may see. None means no restriction."""
    ids = visible_device_ids(db, user)
    if ids is None:
        return None
    on_own_zone = PlantBatch.zone_id.in_(ids)
    if not user.client_id:
        return on_own_zone
    return or_(on_own_zone, and_(PlantBatch.zone_id.is_(None), PlantBatch.client_id == user.client_id))
