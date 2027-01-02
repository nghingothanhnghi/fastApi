# app/hydro_system/routes/sensor_router.py
# This file defines the API endpoints for managing sensor data in the hydroponics system.
from fastapi import APIRouter, Depends, Query
from app.hydro_system.helpers.permissions import require_equipment_editor
from app.database import get_db
from sqlalchemy.orm import Session
from app.hydro_system.schemas.sensor_data import SensorDataSchema, SensorDataCreateSchema
from app.hydro_system.controllers import sensor_data_controller as controller
from app.hydro_system.helpers.access import require_device, visible_device_ids
from app.user.models.user import User
from app.user.utils.token import get_current_user
from typing import Optional
from app.core.logging_config import get_logger

logger = get_logger(__name__)

from fastapi import Depends
from app.user.utils.module_access import require_module

router = APIRouter(dependencies=[Depends(require_module("hydro"))], prefix="/sensor", tags=["Sensor Data"])

@router.get("/data", response_model=list[SensorDataSchema])
def get_latest_sensor_data(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Get the latest sensor data readings"""
    return controller.get_latest_sensor_data(db, visible_device_ids(db, current_user))

# @router.get("/thresholds")
# def get_thresholds():
#     """Get current sensor thresholds for automation rules"""
#     return controller.get_thresholds()

@router.get("/thresholds/{device_id}")
def get_device_thresholds(
    device_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_device(db, current_user, device_id)
    return controller.get_device_thresholds(
        db,
        device_id,
    )

# @router.post("/thresholds")
# def update_thresholds(thresholds: dict):
#     """Update sensor thresholds for automation rules"""
#     new = controller.update_thresholds(thresholds)
#     return {"message": "Thresholds updated", "new": new}

@router.post("/thresholds/{device_id}", dependencies=[Depends(require_equipment_editor)])
def update_device_thresholds(
    device_id: int,
    thresholds: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_device(db, current_user, device_id)
    device = controller.update_device_thresholds(
        db,
        device_id,
        thresholds,
    )

    return {
        "message": "Thresholds updated",
        "device_id": device.id,
        "thresholds": device.thresholds,
    }

@router.post("/data", response_model=SensorDataSchema)
def create_sensor_data(payload: SensorDataCreateSchema, db: Session = Depends(get_db),
                       current_user: User = Depends(get_current_user)):
    """Submit new sensor data reading"""
    return controller.create_sensor_data(payload, db, current_user)

@router.get("/water-level/status")
def get_water_level_status(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Get current water level status with analysis and recommendations"""
    return controller.get_current_water_status(db, visible_device_ids(db, current_user))

@router.get("/water-level/history", response_model=list[SensorDataSchema])
def get_water_level_history(
    hours: int = Query(24, description="Number of hours of history to retrieve", ge=1, le=168),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get water level history for the specified number of hours (max 7 days)"""
    return controller.get_water_level_history(db, hours, visible_device_ids(db, current_user))

@router.get("/water-level/consumption")
def get_water_consumption_analysis(
    hours: int = Query(24, description="Number of hours to analyze", ge=1, le=168),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Analyze water consumption rate and predict when tank will be empty"""
    return controller.get_water_consumption_rate(db, hours, visible_device_ids(db, current_user))