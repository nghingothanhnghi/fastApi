# app/hydro_system/routes/schedule_router.py

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List
from app.hydro_system.helpers.permissions import require_equipment_editor
from app.database import get_db
from app.hydro_system.schemas.schedule import (
    HydroScheduleCreate,
    HydroScheduleUpdate,
    HydroScheduleOut,
)
from app.hydro_system.services.schedule_service import hydro_schedule_service
from app.hydro_system.helpers.access import require_actuator, require_schedule
from app.user.models.user import User
from app.user.utils.token import get_current_user

from fastapi import Depends
from app.user.utils.module_access import require_module

router = APIRouter(dependencies=[Depends(require_module("hydro"))], prefix="/schedules", tags=["Hydro - Schedules"])

@router.post("/", response_model=HydroScheduleOut, dependencies=[Depends(require_equipment_editor)])
def create_schedule(schedule_in: HydroScheduleCreate, db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)):
    require_actuator(db, current_user, schedule_in.actuator_id)
    return hydro_schedule_service.create_schedule(db, schedule_in)

@router.get("/{schedule_id}", response_model=HydroScheduleOut)
def read_schedule(schedule_id: int, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)):
    return require_schedule(db, current_user, schedule_id)

@router.get("/actuator/{actuator_id}", response_model=List[HydroScheduleOut])
def list_schedules_by_actuator(actuator_id: int, db: Session = Depends(get_db),
                               current_user: User = Depends(get_current_user)):
    require_actuator(db, current_user, actuator_id)
    return hydro_schedule_service.get_schedules_by_actuator(db, actuator_id)

@router.patch("/{schedule_id}", response_model=HydroScheduleOut, dependencies=[Depends(require_equipment_editor)])
def patch_schedule(schedule_id: int, schedule_in: HydroScheduleUpdate, db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)):
    require_schedule(db, current_user, schedule_id)
    schedule = hydro_schedule_service.update_schedule(db, schedule_id, schedule_in)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return schedule

@router.delete("/{schedule_id}", dependencies=[Depends(require_equipment_editor)])
def delete_schedule(schedule_id: int, db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)):
    require_schedule(db, current_user, schedule_id)
    success = hydro_schedule_service.delete_schedule(db, schedule_id)
    if not success:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {"detail": "Schedule deleted successfully"}


@router.post("/bulk", response_model=List[HydroScheduleOut], dependencies=[Depends(require_equipment_editor)])
def create_schedules_bulk(schedules_in: List[HydroScheduleCreate], db: Session = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    for schedule in schedules_in:          # check every target before creating any
        require_actuator(db, current_user, schedule.actuator_id)
    return [hydro_schedule_service.create_schedule(db, s) for s in schedules_in]