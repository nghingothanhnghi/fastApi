# app/hydro_system/controllers/hydro_system_controller.py
# Defines endpoints for controlling individual devices (pump, light, fan, water pump) and overall system status.
from fastapi import HTTPException
from sqlalchemy.orm import Session
from typing import Optional
from app.hydro_system import sensors
from app.hydro_system.services.system_state_service import system_state_service
from app.hydro_system.controllers import actuator_controller
from app.hydro_system.scheduler import start_sensor_job, stop_sensor_job, restart_sensor_job
from app.hydro_system.rules_engine import check_rules
from app.hydro_system.config import DEFAULT_THRESHOLDS, ACTIVE_BATCH_STATUSES
from app.hydro_system.services.threshold_service import threshold_service
from app.hydro_system.services.device_service import hydro_device_service
from app.hydro_system.services.actuator_service import hydro_actuator_service
from app.hydro_system.services.rain_debounce_service import rain_debounce_service
from app.hydro_system.services import emergency_stop_service
from app.hydro_system.models.plant_batch import PlantBatch
from app.hydro_system.models.growth_stage import GrowthStage
from app.hydro_system.models.irrigation import IrrigationSession, IrrigationSessionStatus
from sqlalchemy.orm import joinedload
from app.hydro_system.helpers.schedule_helper import get_local_today
from app.core.logging_config import get_logger
from app.user.models.user import User

logger = get_logger(__name__)

def get_system_status(db: Session, user: User, device_id: Optional[int] = None):
    if device_id:
        device = hydro_device_service.get_device_for_user(db, device_id, user)
        if not device:
            raise HTTPException(status_code=404, detail="Device not found or not authorized")
        devices = [device]
    else:
        devices = hydro_device_service.get_visible_devices(db, user)   # no devices -> empty list

    results = []

    # --- Loop through each device and gather its data ---
    for device in devices:
        # 1️⃣ Read current sensor values
        sensor_data = sensors.read_sensors(device_id=device.id)

        # 2️⃣ Determine thresholds for automation
        thresholds = threshold_service.get_for_device(device)

        # 4️⃣ Get all actuators assigned to this device
        actuators = hydro_actuator_service.get_actuators_by_device(db, device.id)

        auto_actuators = [a for a in actuators if a.manual_state is None]

        # 🌧 Debounce the raw rain reading before it drives automation -
        # a single stray/stuck reading no longer flips actuators off. The
        # raw value stays visible in `sensors` for diagnosis; only the
        # rules evaluation uses the debounced one.
        raw_rain_detected = bool(sensor_data.get("rain_detected", False))
        effective_rain_detected = rain_debounce_service.get_effective_rain_state(
            db, device.id, raw_rain_detected
        )
        sensor_data["rain_detected_effective"] = effective_rain_detected
        rules_sensor_data = (
            {**sensor_data, "rain_detected": effective_rain_detected}
            if effective_rain_detected != raw_rain_detected
            else sensor_data
        )

        # 3️⃣ Evaluate automation rules based on sensor values and thresholds
        rules_result = check_rules(
            rules_sensor_data,
            thresholds,
            actuators=auto_actuators,
            recipes=[]
        ) if auto_actuators else {"actions": []}

        # 🔥 map rules → actuator
        rules_map = {a["actuator_id"]: a for a in rules_result["actions"]}

        stop = emergency_stop_service.active_stop_for(db, device)
        unconfirmed = emergency_stop_service.unconfirmed_actuator_ids(stop)

        actuators_state = []

        # --- Map each actuator's info and current state ---
        for actuator in actuators:
            # sensor_value = None
            # if actuator.sensor_key and actuator.sensor_key in sensor_data:
            #     sensor_value = sensor_data[actuator.sensor_key]
            sensor_value = sensor_data.get(actuator.sensor_key) if actuator.sensor_key else None

            # 🔥 one-shot command delivery (e.g. sliding-door stop) -
            # read it and clear it in the same pass so the device sees
            # it exactly once on its next poll
            # Only the owner's poll (the controller) consumes it; other viewers just see it.
            pending_command = (
                hydro_actuator_service.consume_pending_command(db, actuator)
                if device.user_id == user.id
                else actuator.pending_command
            )

            # While stopped, never hand out an ON, whatever the stored row says
            momentary = actuator.type in emergency_stop_service.MOMENTARY_TYPES
            desired_state = actuator.current_state
            if stop and not momentary:
                desired_state = False
            if stop and momentary:
                pending_command = "stop"        # for the whole stop: a rebooted board must not move it
            # Controllers prefer manual_state to current_state, so mask a stored ON as well
            manual_state = False if stop and actuator.manual_state is True else actuator.manual_state
            
            # ✅ MANUAL MODE HANDLING
            if stop:
                rule_info = {"reason": "emergency_stop"}
            elif actuator.manual_state is not None:
                rule_info = {
                    "reason": "manual_override",
                    "interval_mode": None,
                    "oneshot": None,
                    "sensor_triggered": None,
                }
            else:
                rule_info = rules_map.get(actuator.id, {})

            actuators_state.append({
                "id": actuator.id,
                "name": actuator.name,
                "type": actuator.type,
                "group_name": actuator.group_name,
                "pin": actuator.pin,
                "port": actuator.port,
                "is_active": actuator.is_active,
                "default_state": actuator.default_state,
                "sensor_key": actuator.sensor_key,
                "linked_sensor_value": sensor_value,
                # Get last known state from state_manager (True=ON, False=OFF)
                # Using DB state instead of state_manager for real-time accuracy
                "current_state": desired_state,
                "last_state_changed_at": actuator.last_state_changed_at,
                "reported_state": actuator.reported_state,
                "reported_state_at": actuator.reported_state_at,
                "reported_state_error": actuator.reported_state_error,

                # 🔥 MANUAL CONTROL
                "manual_state": manual_state,
                "mode": (
                    "manual_on" if actuator.manual_state is True else
                    "manual_off" if actuator.manual_state is False else
                    "auto"
                ),

                # 🔍 DEBUG INFO
                "automation_reason": rule_info.get("reason"),
                "interval_mode": rule_info.get("interval_mode"),
                "oneshot": rule_info.get("oneshot"),
                "sensor_triggered": rule_info.get("sensor_triggered"),
                "pending_command": pending_command,   # "stop" or null
                # set: apply OFF and report back with this id, even if nothing changed
                "emergency_stop_id": stop.id if stop and actuator.id in unconfirmed else None,
            })      

        # 5️⃣ Get currently growing batch for this device
        batch_info = None
        batch = db.query(PlantBatch).options(
            joinedload(PlantBatch.plant),
            joinedload(PlantBatch.plan),
            joinedload(PlantBatch.current_stage)
        ).filter(
            PlantBatch.zone_id == device.id,
            PlantBatch.status.in_(ACTIVE_BATCH_STATUSES)
        ).first()

        if batch:
            days_growing = (get_local_today() - batch.start_date).days

            # Stages of the batch's OWN plan only (a plant can have several
            # plans with overlapping day ranges). No plan -> no timeline.
            stages = []
            if batch.plan_id:
                stages = db.query(GrowthStage).options(
                    joinedload(GrowthStage.recipes)
                ).filter(
                    GrowthStage.plan_id == batch.plan_id
                ).order_by(GrowthStage.day_start).all()

            stages_data = [
                {
                    "id": s.id,
                    "name": s.name,
                    "day_start": s.day_start,
                    "day_end": s.day_end,
                    "recipes": [
                        {
                            "id": r.id,
                            "actuator_type": r.actuator_type,
                            "action": r.action,
                            "start_time": r.start_time,
                            "end_time": r.end_time,
                            "interval_on_min": r.interval_on_min,
                            "interval_off_min": r.interval_off_min,
                        }
                        for r in s.recipes
                    ]
                }
                for s in stages
            ]

            batch_info = {
                "id": batch.id,
                "plant_name": batch.plant.name if batch.plant else "Unknown",
                "plan_id": batch.plan_id,
                "plan_name": batch.plan.name if batch.plan else None,
                "start_date": batch.start_date,
                "days_growing": days_growing,

                "current_stage": batch.current_stage.name if batch.current_stage else "None",
                "current_stage_id": batch.current_stage.id if batch.current_stage else None,

                "stages": stages_data,

                "status": batch.status
            }

        # 6️⃣ Currently running irrigation sessions
        running_sessions = (
            db.query(IrrigationSession)
            .filter(
                IrrigationSession.device_id == device.id,
                IrrigationSession.status == IrrigationSessionStatus.running,
            )
            .all()
        )

        irrigation_info = {
            "active_count": len(running_sessions),
            "running_sessions": [
                {
                    "session_id": s.id,
                    "actuator_id": s.actuator_id,
                    "start_time": s.start_time,
                    "target_volume_liters": s.target_volume_liters,
                    "trigger_type": s.trigger_type,
                }
                for s in running_sessions
            ],
        }

        # --- Compile full device status ---
        results.append({
            "device_id": device.id,
            "device_name": device.name,
            "location": device.location,
            "emergency_stop": {"id": stop.id, "created_at": stop.created_at} if stop else None,
            "sensors": sensor_data,
            "actuators": actuators_state,
            "growing_batch": batch_info,
            "irrigation": irrigation_info,
            "system": {
                "scheduler_state": 
                    system_state_service.get_scheduler_status()
            },
            "automation": {
                "rules_result": rules_result,
                "thresholds": thresholds
            }
        })

    # return results if len(results) > 1 else results[0]

    return results



def control_actuator_by_id(db: Session, actuator_id: int, on: bool):
    return actuator_controller.control_actuator_by_id(db, actuator_id, on)

def stop_actuator_by_id(db: Session, actuator_id: int):
    return actuator_controller.stop_actuator_by_id(db, actuator_id)

def set_manual_mode(db: Session, actuator_id: int, state: Optional[bool]):
    """
    state:
      True  -> manual ON
      False -> manual OFF
      None  -> AUTO
    """
    return actuator_controller.set_manual_mode(db, actuator_id, state)


def _switch_off_own_devices(db: Session, user_id: int):
    """Used when the platform stops the scheduler. The emergency stop is emergency_stop_service."""
    logger.warning(f"Switching off all actuators of user {user_id}'s devices")

    devices = hydro_device_service.get_devices_by_user(db, user_id)
    for device in devices:
        from app.hydro_system.config import SUPPORTED_ACTUATOR_TYPES
        for actuator_type in SUPPORTED_ACTUATOR_TYPES:
            try:
                actuator_controller.control_actuator(db, actuator_type, on=False, device_id=str(device.id))
            except Exception as e:
                logger.warning(f"Failed to stop {actuator_type} for device {device.id}: {e}")

    return [d.id for d in devices]


def scheduler_control(action: str, user_id: Optional[int] = None, device_id: Optional[int] = None):
    if action == "start":
        start_sensor_job()
    elif action == "stop":
        stop_sensor_job()
        # Optional: Force turn off all actuators when stopping the brain
        if user_id:
            from app.database import SessionLocal
            db = SessionLocal()
            try:
                _switch_off_own_devices(db, user_id)
                logger.info(f"System stopped and emergency shutdown triggered for user {user_id}")
            finally:
                db.close()
    elif action == "restart":
        restart_sensor_job()

    logger.info(f"Scheduler {action} command executed")
    return {"status": f"Scheduler {action} executed successfully"}

