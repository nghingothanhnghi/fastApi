# app/hydro_system/routes/system_router.py
# Description: This module defines the API endpoints for controlling the hydroponic system.
from fastapi import APIRouter, Query, Depends, Body, Path, HTTPException
from app.database import get_db
from app.core.i18n.dependency import get_translator
from app.core.i18n.translator import Translator
from app.user.utils.token import get_current_user
from app.user.models.user import User
from sqlalchemy.orm import Session
# Import controllers with aliases for clarity
from app.hydro_system.controllers import (
    system_controller, actuator_controller
)
from app.hydro_system.schemas.actuator import HydroActuatorStateReport

from typing import Optional, List
from app.hydro_system.routes.actuator_logs_router import actuator_log_router
from app.hydro_system.routes.device_router import device_router
from app.hydro_system.helpers.actuator_helper import validate_actuator_access

from app.hydro_system.services.device_config_service import device_config_service
from app.hydro_system.services.actuator_service import hydro_actuator_service
from app.hydro_system.controllers.device_controller import _ensure_device_access
from app.hydro_system.services.device_service import hydro_device_service

from fastapi import Depends
from app.user.utils.module_access import require_module

from app.user.enums.role_enum import RoleEnum
from app.user.utils.role_requirements import require_roles
# One scheduler serves every tenant, so only the platform may start or stop it
_SUPER_ADMIN = [Depends(require_roles(RoleEnum.SUPER_ADMIN))]

router = APIRouter(dependencies=[Depends(require_module("hydro"))], prefix="/hydro", tags=["Hydro System"])
router.include_router(actuator_log_router, prefix="/actuator-logs")
router.include_router(device_router, prefix="/devices")

# --- System Status ---
@router.get("/status")
def get_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    device_id: Optional[int] = Query(None)
):
    return system_controller.get_system_status(
        db=db, user=current_user, device_id=device_id
    )


@router.post("/actuator/{actuator_id}/reported-state", summary="Acknowledge applied actuator state")
def report_actuator_state(
    actuator_id: int,
    report: HydroActuatorStateReport,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    actuator = hydro_actuator_service.get_actuator(db, actuator_id)
    if not actuator:
        raise HTTPException(status_code=404, detail="Actuator not found")
    _ensure_device_access(actuator.device, current_user)
    return actuator_controller.report_actuator_state(
        db=db,
        actuator_id=actuator_id,
        device_id=report.device_id,
        reported_state=report.reported_state,
        error=report.error,
    )

@router.get("/config", summary="Compact config for ESP32")
def get_device_config(
    device_id: str = Query(..., description="External device_id, e.g. esp32-dev-001"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    device = hydro_device_service.get_device_by_external_id(db, device_id)
    if not device:
        raise HTTPException(404, "Device not found")
    _ensure_device_access(device, current_user)

    return device_config_service.get_compact_config(db, device_id)

# --- Emergency Controls ---
@router.post("/emergency-stop")
def emergency_stop(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    result = system_controller.emergency_stop(db=db, user_id=current_user.id)
    return result


@router.post("/actuator/{actuator_id}/on", summary="Turn actuator ON by ID")
def turn_actuator_on(
    actuator_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    validate_actuator_access(db, actuator_id, current_user)

    return system_controller.control_actuator_by_id(
        db, actuator_id=actuator_id, on=True
    )

@router.post("/actuator/{actuator_id}/off", summary="Turn actuator OFF by ID")
def turn_actuator_off(
    actuator_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    validate_actuator_access(db, actuator_id, current_user)

    return system_controller.control_actuator_by_id(
        db, actuator_id=actuator_id, on=False
    )

@router.post("/actuator/{actuator_id}/stop", summary="Send STOP command (sliding door mid-travel halt)")
def stop_actuator(
    actuator_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    validate_actuator_access(db, actuator_id, current_user)
    return system_controller.stop_actuator_by_id(db, actuator_id=actuator_id)


@router.post("/actuator/{actuator_id}/manual", summary="Set actuator manual mode")
def set_manual_mode(
    actuator_id: int,
    state: Optional[bool] = Body(None, embed=True),  # true / false / null
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    translator: Translator = Depends(get_translator),
):
    """
    state:
      true  -> force ON
      false -> force OFF
      null  -> AUTO mode (back to automation)
    """
    validate_actuator_access(db, actuator_id, current_user)

    result = system_controller.set_manual_mode(db, actuator_id, state)

    return {
            "success": True,
            "data": result,
            "message": translator.t("actuator.manual_mode_updated"),
    }

# --- Scheduler Control ---
@router.post("/scheduler/start", dependencies=_SUPER_ADMIN)
def start_schedule(
    current_user: User = Depends(get_current_user),
    device_id: Optional[int] = Query(None)
):
    """Start the sensor data collection scheduler"""
    system_controller.scheduler_control("start", user_id=current_user.id, device_id=device_id)
    return {"status": "Scheduler started", "device_id": device_id}


@router.post("/scheduler/stop", dependencies=_SUPER_ADMIN)
def stop_schedule(
    current_user: User = Depends(get_current_user),
    device_id: Optional[int] = Query(None)
):
    """Stop the sensor data collection scheduler"""
    system_controller.scheduler_control("stop", user_id=current_user.id, device_id=device_id)
    return {"status": "Scheduler stopped", "device_id": device_id}


@router.post("/scheduler/restart", dependencies=_SUPER_ADMIN)
def restart_schedule(
    current_user: User = Depends(get_current_user),
    device_id: Optional[int] = Query(None)
):
    """Restart the sensor data collection scheduler"""
    system_controller.scheduler_control("restart", user_id=current_user.id, device_id=device_id)
    return {"status": "Scheduler restarted", "device_id": device_id}


