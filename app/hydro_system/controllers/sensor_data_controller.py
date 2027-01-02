# app/hydro_system/controllers/sensor_data_controller.py
# This file defines business logic and database interaction for managing sensor data
from app.utils.clock import utcnow
from fastapi import HTTPException
from sqlalchemy.orm import Session
from datetime import datetime, timedelta

from app.hydro_system.services import emergency_stop_service
from app.hydro_system.models.sensor_data import SensorData
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.schemas import sensor_data
from app.hydro_system.schemas.sensor_data import SensorDataCreateSchema
from app.hydro_system.config import DEFAULT_THRESHOLDS, WATER_LEVEL_CONFIG
from app.hydro_system.rules_engine import get_water_level_status, check_rules
from app.hydro_system.services.threshold_service import threshold_service
from app.hydro_system.services.automation_service import automation_service
from app.hydro_system.services.device_service import hydro_device_service
from app.hydro_system.controllers.device_controller import _ensure_device_access

from app.core.logging_config import get_logger

logger = get_logger(__name__)

def get_latest_sensor_data(db: Session, device_ids=None):
    query = db.query(SensorData)
    if device_ids is not None:
        query = query.filter(SensorData.device_id.in_(device_ids))
    return query.order_by(SensorData.created_at.desc()).limit(10).all()


# def get_thresholds():
#     return DEFAULT_THRESHOLDS


# def update_thresholds(thresholds: dict):
#     DEFAULT_THRESHOLDS.update(thresholds)
#     logger.info(f"Thresholds updated: {thresholds}")
#     return DEFAULT_THRESHOLDS

def get_device_thresholds(
    db: Session,
    device_id: int,
):
    device = (
        db.query(HydroDevice)
        .filter(HydroDevice.id == device_id)
        .first()
    )

    if not device:
        raise HTTPException(
            status_code=404,
            detail="Device not found"
        )

    return threshold_service.get_for_device(
        device
    )

def update_device_thresholds(
    db: Session,
    device_id: int,
    thresholds: dict,
):
    return threshold_service.update_device_thresholds(
        db,
        device_id,
        thresholds,
    )

def create_sensor_data(payload: SensorDataCreateSchema, db: Session, current_user):
    device = None

    # Handle external_id / code (string) or int FK
    if isinstance(payload.device_id, str):
        device = hydro_device_service.get_device_by_external_id(db, payload.device_id)
    elif isinstance(payload.device_id, int):
        device = db.query(HydroDevice).filter(HydroDevice.id == payload.device_id).first()

    if not device:
        raise HTTPException(
            status_code=404,
            detail=f"Device not found for identifier '{payload.device_id}'"
        )

    # A reading drives automation, so only the device's own organisation may submit it
    _ensure_device_access(device, current_user)
    emergency_stop_service.heartbeat(db, device, current_user)

    new_data = SensorData(
        temperature=payload.data.temperature,
        humidity=payload.data.humidity,
        light=payload.data.light,
        moisture=payload.data.moisture,
        water_level=payload.data.water_level,
        ec=payload.data.ec,
        ppm=payload.data.ppm,
        rain_detected=payload.data.rain_detected,
        rain_intensity=payload.data.rain_intensity,
        device_id=device.id,   # ✅ Always store DB FK
        created_at=utcnow(),
    )
    db.add(new_data)
    db.commit()
    db.refresh(new_data)
    
    # ✅ Reactive Automation: Run rules immediately on new data
    # ✅ FIXED — same fields mirrored into the automation-facing dict.
    # Do NOT default any of these to 0 here — a None must stay None so
    # check_rules can distinguish "sensor absent this cycle" from "sensor
    # read zero", per safe_lt/safe_gt below.
    sensor_data_dict = {
        "temperature": new_data.temperature,
        "humidity": new_data.humidity,
        "light": new_data.light,
        "moisture": new_data.moisture,
        "water_level": new_data.water_level,
        "ec": new_data.ec,
        "ppm": new_data.ppm,
        "rain_detected": new_data.rain_detected,
        "rain_intensity": new_data.rain_intensity,
        "device_id": device.id
    }
    # handle_automation(db, sensor_data_dict, device_id=device.id)
    automation_service.run_control_loop(
        db=db,
        sensor_data=sensor_data_dict,
        device_id=device.id,
    )

    logger.info(
        f"✅ New sensor data created: ID={new_data.id}, device_id={device.id}, "
        f"T={new_data.temperature}°C, H={new_data.humidity}%, WL={new_data.water_level}%"
    )
    return new_data


def get_water_level_history(db: Session, hours: int = 24, device_ids=None):
    since = utcnow() - timedelta(hours=hours)
    query = db.query(SensorData).filter(SensorData.created_at >= since, SensorData.water_level.isnot(None))
    if device_ids is not None:
        query = query.filter(SensorData.device_id.in_(device_ids))
    return query.order_by(SensorData.created_at.desc()).all()

def get_current_water_status(db: Session, device_ids=None):
    query = db.query(HydroDevice).filter(HydroDevice.is_active == True)
    if device_ids is not None:
        query = query.filter(HydroDevice.id.in_(device_ids))
    devices = query.all()
    if not devices:
        return {
            "status": "error",
            "message": "No active devices found",
            "devices": [],
        }

    results = []

    for device in devices:
        latest_data = (
            db.query(SensorData)
            .filter(SensorData.device_id == device.id)
            .order_by(SensorData.created_at.desc())
            .first()
        )

        if not latest_data or latest_data.water_level is None:
            results.append({
                "device_id": device.device_id,
                "device_name": device.name,
                "status": "unknown",
                "message": "No water level data",
                "current_level": None,
                "actions": [],
            })
            continue

        sensor_data = {
            "water_level": latest_data.water_level,
            "temperature": latest_data.temperature,
            "humidity": latest_data.humidity,
            "light": latest_data.light,
            "moisture": latest_data.moisture,
        }

        # water_status = get_water_level_status(sensor_data, DEFAULT_THRESHOLDS)
        # rules_result = check_rules(sensor_data, DEFAULT_THRESHOLDS, device=device)

        thresholds = threshold_service.get_for_device(
            device
        )

        water_status = get_water_level_status(
            sensor_data,
            thresholds
        )

        rules_result = check_rules(
            sensor_data,
            thresholds,
            actuators=[a for a in device.actuators if a.manual_state is None],
        )

        actions = []
        raw_actions = rules_result.get("actions", [])
        
        if isinstance(raw_actions, dict):  # fallback if old structure used
            raw_actions = [dict(type=k, **v) for k, v in raw_actions.items()]

        ports = {a.id: a.port for a in device.actuators}
        for decision in raw_actions:
            actions.append({
                "id": decision.get("actuator_id"),
                "type": decision.get("type"),
                "port": ports.get(decision.get("actuator_id")),
                "action": "on" if decision.get("on") else "off",
                "reason": decision.get("reason", "No reason provided"),
            })

        results.append({
            "device_id": device.device_id,
            "device_name": device.name,
            "current_level": latest_data.water_level,
            "status": water_status.get("status"),
            "message": water_status.get("message"),
            "actions": actions,
        })

    return {
        "status": "success",
        "devices": results,
    }



def get_water_consumption_rate(db: Session, hours: int = 24, device_ids=None):
    history = get_water_level_history(db, hours, device_ids)

    if len(history) < 2:
        return {
            "consumption_rate": None,
            "message": "Insufficient data to calculate consumption rate"
        }

    history.sort(key=lambda x: x.created_at)

    start_level = history[0].water_level
    end_level = history[-1].water_level
    time_diff_hours = (history[-1].created_at - history[0].created_at).total_seconds() / 3600

    if time_diff_hours == 0:
        return {
            "consumption_rate": 0,
            "message": "No time difference in data points"
        }

    consumption_rate = (start_level - end_level) / time_diff_hours

    current_level = end_level
    hours_until_empty = None
    if consumption_rate > 0 and current_level > 0:
        hours_until_empty = current_level / consumption_rate

    return {
        "consumption_rate_percent_per_hour": round(consumption_rate, 2),
        "start_level": start_level,
        "current_level": current_level,
        "time_period_hours": round(time_diff_hours, 1),
        "hours_until_empty": round(hours_until_empty, 1) if hours_until_empty else None,
        "data_points": len(history)
    }
