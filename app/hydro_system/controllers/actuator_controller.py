# File: backend/app/hydro_system/controllers/actuator_controller.py
# Description: Hardware + actuator-based control logic for hydroponic system devices

from datetime import datetime, timezone
from typing import Optional
from fastapi import HTTPException
from sqlalchemy.orm import Session
from app.hydro_system.services import emergency_stop_service
from app.hydro_system.config import DEFAULT_ACTUATORS, ACTUATOR_TYPES, SUPPORTED_ACTUATOR_TYPES
from app.hydro_system.services.actuator_service import hydro_actuator_service
from app.hydro_system.services.actuator_log_service import log_actuator_action

from app.core.logging_config import get_logger

logger = get_logger(__name__)


def log_device_action(name: str, device_type: str, state: bool, device_id: str = None, actuator_id: int = None):
    """Log actuator action with emoji and readable output."""
    type_info = ACTUATOR_TYPES.get(device_type, {})
    emoji = type_info.get("emoji_on" if state else "emoji_off", "✅")
    state_str = "ON" if state else "OFF"
    label = type_info.get("label", device_type.title())
    logger.info(f"Turning {state_str} {label}: {device_id} (Actuator ID: {actuator_id})")
    print(f"{emoji} {label} '{name}' ({device_id}) turned {state_str}")


def control_actuator(db: Session, device_type: str, on: bool, device_id: str = None):
    """Control all actuators of a given type on the device"""
    actuators = hydro_actuator_service.get_all_actuators_by_type(db, device_type, device_id=device_id)

    state_str = "ON" if on else "OFF"

    if not actuators:
        
        fallback_id = DEFAULT_ACTUATORS.get(
            device_type,
            f"default_{device_type}_id"
        )

        logger.warning(
            f"[CONTROL] No actuators found for "
            f"type='{device_type}' "
            f"device='{device_id}'"
        )

        log_device_action(
            "Default",
            device_type,
            on,
            fallback_id,
        )

        log_actuator_action(
            db,
            actuator_id=None,
            action=state_str.lower(),
            state=state_str,
        )

        return
    
    

    for actuator in actuators:

        if emergency_stop_service.is_blocked(db, actuator, on):
            continue

        actuator.current_state = on
        actuator.last_state_changed_at = datetime.now(timezone.utc)

        log_device_action(
            actuator.name or actuator.type,
            actuator.type,
            on,
            actuator.device_id,
            actuator.id,
        )

        log_actuator_action(
            db,
            actuator.id,
            action=state_str.lower(),
            state=state_str,
        )

    # ✅ IMPORTANT
    db.commit()

    # Optional refresh
    for actuator in actuators:
        db.refresh(actuator)

def control_actuator_by_id(
        db: Session,
        actuator_id: int,
        on: bool,
        source: str = "user",
):
    """
        Control ONE actuator immediately.

        Responsibilities:
        - Update DB current_state
        - Update last_state_changed_at
        - Log action
    """

    actuator = hydro_actuator_service.get_actuator(
        db,
        actuator_id,
    )

    if not actuator:
        raise HTTPException(
            status_code=404,
            detail="Actuator not found",
        )

    emergency_stop_service.ensure_allowed(db, actuator, on)

    state_str = "ON" if on else "OFF"

    # ─────────────────────────────────────────────
    # Persist actuator state
    # ─────────────────────────────────────────────

    actuator.current_state = on
    actuator.last_state_changed_at = datetime.now(timezone.utc)

    # ✅ persist changes
    db.commit()

    # ✅ refresh latest values
    db.refresh(actuator)

    # ─────────────────────────────────────────────
    # Logging
    # ─────────────────────────────────────────────

    log_device_action(
        actuator.name or actuator.type,
        actuator.type,
        on,
        actuator.device_id,
        actuator.id,
    )

    log_actuator_action(
        db,
        actuator.id,
        action=state_str.lower(),
        state=state_str,
        source=source,
    )

    return {
        "message": (
            f"{actuator.name or actuator.type} "
            f"turned {'on' if on else 'off'}"
        ),
        "actuator_id": actuator_id,
        "new_state": on,
        "current_state": actuator.current_state,
        "last_state_changed_at": actuator.last_state_changed_at,
    }


def report_actuator_state(
        db: Session,
        actuator_id: int,
        device_id: int,
        reported_state: bool,
        error: Optional[str] = None,
):
    """Persist a controller acknowledgement without changing desired state."""
    actuator = hydro_actuator_service.get_actuator(db, actuator_id)
    if not actuator:
        raise HTTPException(status_code=404, detail="Actuator not found")
    if actuator.device_id != device_id:
        raise HTTPException(status_code=400, detail="Actuator does not belong to device")

    actuator.reported_state = reported_state
    actuator.reported_state_at = datetime.now(timezone.utc)
    actuator.reported_state_error = error
    db.commit()
    db.refresh(actuator)

    return {
        "actuator_id": actuator.id,
        "device_id": actuator.device_id,
        "reported_state": actuator.reported_state,
        "reported_state_at": actuator.reported_state_at,
        "reported_state_error": actuator.reported_state_error,
    }

def stop_actuator_by_id(db: Session, actuator_id: int, source: str = "user"):
    """
    Queue a momentary STOP command (e.g. mid-travel sliding-door halt).
    Does NOT change current_state - stop is a transient action, not a
    persisted up/down position. Delivered to the device on its next
    GET /hydro/status poll, then cleared (fire-once, see
    hydro_actuator_service.consume_pending_command).
    """
    actuator = hydro_actuator_service.get_actuator(db, actuator_id)

    if not actuator:
        raise HTTPException(status_code=404, detail="Actuator not found")

    hydro_actuator_service.set_pending_command(db, actuator_id, "stop")

    log_device_action(
        actuator.name or actuator.type,
        actuator.type,
        actuator.current_state,  # unchanged
        actuator.device_id,
        actuator.id,
    )

    log_actuator_action(
        db,
        actuator.id,
        action="stop",
        state="STOP",
        source=source,
    )

    return {
        "message": f"{actuator.name or actuator.type} stop command queued",
        "actuator_id": actuator_id,
        "current_state": actuator.current_state,
    }

def set_manual_mode(db: Session, actuator_id: int, state: Optional[bool]):
    """
    Set manual control mode for an actuator.
    Controller layer:
    - Calls service to update DB
    - Applies hardware state if needed
    
    state:
        True  -> force ON (manual_on)
        False -> force OFF (manual_off)
        None  -> AUTO (allow automation)

    Responsibilities:
    - Persist control mode in DB (manual_state)
    - Optionally apply state immediately
    - Define behavior for future automation cycles

    ❗ This is NOT just an action → it defines CONTROL AUTHORITY
    """
    if state is not None:
        target = hydro_actuator_service.get_actuator(db, actuator_id)
        if target:                      # refuse before the override is saved
            emergency_stop_service.ensure_allowed(db, target, state)

    actuator = hydro_actuator_service.set_manual_state(db, actuator_id, state)

    if not actuator:
        raise HTTPException(status_code=404, detail="Actuator not found")

    # 🔥 apply immediately
    if state is not None:
        control_actuator_by_id(db, actuator_id, state, source="manual")

    logger.info(
        f"[MANUAL MODE] Actuator {actuator_id} -> "
        f"{'ON' if state is True else 'OFF' if state is False else 'AUTO'}"
    )

    return {
        "actuator_id": actuator_id,
        "manual_state": state,
        "mode": (
            "manual_on" if state is True else
            "manual_off" if state is False else
            "auto"
        )
    }
