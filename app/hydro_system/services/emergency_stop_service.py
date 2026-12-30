# Organisation-wide emergency stop.
#
# Controllers pull their commands, so the server can never stop hardware by itself.
# A stop therefore does three separate things:
#   1. latches the organisation: nothing can be switched on until it is released
#   2. sets every actuator's desired state to OFF for the controllers to pick up
#   3. records, per actuator, whether the controller confirmed it
# "confirmed" is only ever set from a report sent by the controller itself.
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging_config import get_logger
from app.hydro_system.config import EMERGENCY_STOP_CONFIRM_SECONDS, DEVICE_OFFLINE_AFTER_SECONDS
from app.hydro_system.models.actuator import HydroActuator
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.models.emergency_stop import (
    HydroDeviceHeartbeat, HydroEmergencyStop, HydroEmergencyStopResult,
)
from app.hydro_system.models.irrigation import IrrigationSession, IrrigationSessionStatus
from app.hydro_system.services.actuator_log_service import log_actuator_action
from app.user.models.user import User

logger = get_logger(__name__)

MOMENTARY_TYPES = ("sliding_door",)     # state is a position: halt the motor, never "move to OFF"
BLOCKED_MESSAGE = "Emergency stop is active. Release it before switching anything on or moving a door."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite drops the timezone; everything here is stored as UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


# ── Controller liveness ──────────────────────────────────────────────────

def heartbeat(db: Session, device: Optional[HydroDevice], user: User) -> None:
    """Call from requests only a controller makes. It signs in as the device owner."""
    if device is None or device.user_id != user.id:
        return
    row = db.get(HydroDeviceHeartbeat, device.id)
    if row is None:
        db.add(HydroDeviceHeartbeat(device_id=device.id, last_seen_at=_now()))
    else:
        row.last_seen_at = _now()
    try:
        db.commit()
    except IntegrityError:          # two first requests at once: the other one wrote it
        db.rollback()


def last_seen(db: Session, device_id: int) -> Optional[datetime]:
    row = db.get(HydroDeviceHeartbeat, device_id)
    return _utc(row.last_seen_at) if row else None


def is_online(seen: Optional[datetime]) -> bool:
    return seen is not None and _now() - seen <= timedelta(seconds=DEVICE_OFFLINE_AFTER_SECONDS)


# ── The latch ────────────────────────────────────────────────────────────

def active_stop_for(db: Session, device: Optional[HydroDevice]) -> Optional[HydroEmergencyStop]:
    if device is None:
        return None
    query = db.query(HydroEmergencyStop).filter(HydroEmergencyStop.released_at.is_(None))
    if device.client_id:
        query = query.filter(HydroEmergencyStop.client_id == device.client_id)
    else:
        query = query.filter(HydroEmergencyStop.client_id.is_(None),
                             HydroEmergencyStop.initiated_by == device.user_id)
    return query.order_by(HydroEmergencyStop.id.desc()).first()


def is_blocked(db: Session, actuator: HydroActuator, on: Optional[bool]) -> bool:
    """While stopped nothing is switched on, and a door (OFF = move down) takes no command at all."""
    if not on and actuator.type not in MOMENTARY_TYPES:
        return False
    return active_stop_for(db, actuator.device) is not None


def ensure_allowed(db: Session, actuator: HydroActuator, on: Optional[bool]) -> None:
    if is_blocked(db, actuator, on):
        raise HTTPException(status_code=409, detail=BLOCKED_MESSAGE)


def ensure_not_stopped(db: Session, device: Optional[HydroDevice]) -> None:
    if active_stop_for(db, device):
        raise HTTPException(status_code=409, detail=BLOCKED_MESSAGE)


def unconfirmed_actuator_ids(stop: Optional[HydroEmergencyStop]) -> set[int]:
    if stop is None:
        return set()
    return {r.actuator_id for r in stop.results if r.actuator_id and r.status != "confirmed"}


# ── Trigger / release ────────────────────────────────────────────────────

def _scope(query, column, user: User, owner_column):
    """Rows of the organisation the user is acting in (never another one, super admin included)."""
    if user.client_id:
        return query.filter(column == user.client_id)
    return query.filter(column.is_(None), owner_column == user.id)


def _set_outcome(stop: HydroEmergencyStop) -> None:
    statuses = [r.status for r in stop.results if r.status != "no_actuators"]
    if not stop.results:
        stop.outcome = "no_devices"
    elif not statuses:
        stop.outcome = "no_actuators"
    elif "pending" in statuses:
        stop.outcome = "awaiting_confirmation"
    elif all(s == "confirmed" for s in statuses):
        stop.outcome = "all_confirmed"
    else:
        stop.outcome = "incomplete"


def trigger(db: Session, user: User) -> HydroEmergencyStop:
    now = _now()
    devices = _scope(db.query(HydroDevice), HydroDevice.client_id, user, HydroDevice.user_id) \
        .order_by(HydroDevice.id).all()

    stop = HydroEmergencyStop(
        client_id=user.client_id or None, initiated_by=user.id,
        initiated_by_username=user.username, created_at=now, outcome="awaiting_confirmation",
    )
    logged = []

    for device in devices:
        seen = last_seen(db, device.id)
        online = is_online(seen)
        row = dict(device_id=device.id, device_name=device.name, was_online=online,
                   device_last_seen_at=seen, updated_at=now)
        if online:
            status, detail = "pending", "Waiting for the controller to confirm"
        else:
            since = f"last seen {seen:%Y-%m-%d %H:%M:%S} UTC" if seen else "never seen"
            status, detail = "not_executed", f"Device offline ({since}). Command not delivered"

        actuators = db.query(HydroActuator).filter(HydroActuator.device_id == device.id) \
            .order_by(HydroActuator.id).all()
        if not actuators:
            stop.results.append(HydroEmergencyStopResult(
                status="no_actuators", detail="No actuators registered for this device", **row))
        for actuator in actuators:
            stop.results.append(HydroEmergencyStopResult(
                actuator_id=actuator.id, actuator_type=actuator.type, actuator_name=actuator.name,
                previous_state=actuator.current_state, previous_manual_state=actuator.manual_state,
                status=status, detail=detail, **row))

            if actuator.type in MOMENTARY_TYPES:
                actuator.pending_command = "stop"
                if actuator.reported_state is not None:       # cancel a move not yet picked up
                    actuator.current_state = actuator.reported_state
                logged.append((actuator.id, "STOP"))
            else:
                actuator.current_state = False
                actuator.pending_command = None
                actuator.last_state_changed_at = now
                logged.append((actuator.id, "OFF"))
            if actuator.manual_state is True:                 # must not come back on release
                actuator.manual_state = None

    # An earlier stop still in force is replaced by this one; the latch never opens in between
    previous = _scope(db.query(HydroEmergencyStop), HydroEmergencyStop.client_id, user,
                      HydroEmergencyStop.initiated_by) \
        .filter(HydroEmergencyStop.released_at.is_(None)).all()
    for old in previous:
        _close(old, user, now, "Replaced by a newer emergency stop before confirmation")

    _set_outcome(stop)
    db.add(stop)
    db.commit()
    db.refresh(stop)

    for actuator_id, state in logged:
        log_actuator_action(db, actuator_id, action="emergency_stop", state=state,
                            source="emergency_stop", note=f"stop #{stop.id} by {user.username}")

    device_ids = [d.id for d in devices]
    running = db.query(IrrigationSession).filter(
        IrrigationSession.device_id.in_(device_ids),
        IrrigationSession.status == IrrigationSessionStatus.running,
    ).all()
    if running:
        from app.hydro_system.services.irrigation_session_service import irrigation_session_service
        for session in running:
            irrigation_session_service.stop_session(db, session.id, status=IrrigationSessionStatus.cancelled)

    logger.warning(f"EMERGENCY STOP #{stop.id} by user {user.id} ({user.username}) "
                   f"org={user.client_id} devices={device_ids} outcome={stop.outcome}")
    return stop


def _close(stop: HydroEmergencyStop, user: User, now: datetime, unconfirmed_detail: str) -> None:
    for result in stop.results:
        if result.status == "pending":
            result.status, result.detail, result.updated_at = "not_executed", unconfirmed_detail, now
    _set_outcome(stop)
    stop.released_at, stop.released_by, stop.released_by_username = now, user.id, user.username


def release(db: Session, user: User) -> list[HydroEmergencyStop]:
    """Allow switching on again. Nothing is switched on here."""
    stops = _scope(db.query(HydroEmergencyStop), HydroEmergencyStop.client_id, user,
                   HydroEmergencyStop.initiated_by) \
        .filter(HydroEmergencyStop.released_at.is_(None)).all()
    if not stops:
        raise HTTPException(status_code=404, detail="No active emergency stop")
    now = _now()
    for stop in stops:
        _close(stop, user, now, "Released before the controller confirmed")
    db.commit()
    logger.warning(f"Emergency stop released by user {user.id} ({user.username}) org={user.client_id}")
    return stops


# ── Confirmation ─────────────────────────────────────────────────────────

def record_report(db: Session, actuator: HydroActuator, user: User, reported_state: bool,
                  error: Optional[str], emergency_stop_id: Optional[int]) -> None:
    device = actuator.device
    if device is None or device.user_id != user.id:     # only the controller can confirm
        return
    stop = active_stop_for(db, device)
    if stop is None:
        return
    now = _now()
    for result in stop.results:
        if result.actuator_id != actuator.id:
            continue
        if error:
            status, detail = "failed", f"Controller reported an error: {error}"
        elif actuator.type in MOMENTARY_TYPES:
            if emergency_stop_id != stop.id:            # a move report says nothing about halting
                continue
            status, detail = "confirmed", "Controller confirmed the motor is halted"
        elif reported_state:
            status, detail = "failed", "Controller reports the actuator is still ON"
        else:
            status, detail = "confirmed", "Controller confirmed OFF"
        result.status, result.detail, result.updated_at = status, detail, now
        result.confirmed_at = now if status == "confirmed" else None
    _set_outcome(stop)
    db.commit()


def expire_pending(db: Session) -> None:
    """A command nobody confirmed in time was, as far as we know, not executed."""
    now = _now()
    cutoff = now - timedelta(seconds=EMERGENCY_STOP_CONFIRM_SECONDS)
    stops = db.query(HydroEmergencyStop).filter(HydroEmergencyStop.outcome == "awaiting_confirmation").all()
    changed = False
    for stop in stops:
        if _utc(stop.created_at) > cutoff:
            continue
        for result in stop.results:
            if result.status == "pending":
                result.status = "not_executed"
                result.detail = f"No confirmation from the controller within {EMERGENCY_STOP_CONFIRM_SECONDS}s"
                result.updated_at = now
                changed = True
        _set_outcome(stop)
        logger.warning(f"Emergency stop #{stop.id} outcome={stop.outcome}")
    if changed:
        db.commit()


# ── Reading ──────────────────────────────────────────────────────────────

def list_stops(db: Session, user: User, active_only: bool = False, limit: int = 20):
    expire_pending(db)
    query = _scope(db.query(HydroEmergencyStop), HydroEmergencyStop.client_id, user,
                   HydroEmergencyStop.initiated_by)
    if active_only:
        query = query.filter(HydroEmergencyStop.released_at.is_(None))
    return query.order_by(HydroEmergencyStop.id.desc()).limit(limit).all()


def get_stop(db: Session, user: User, stop_id: int) -> HydroEmergencyStop:
    expire_pending(db)
    stop = _scope(db.query(HydroEmergencyStop), HydroEmergencyStop.client_id, user,
                  HydroEmergencyStop.initiated_by).filter(HydroEmergencyStop.id == stop_id).first()
    if stop is None:
        raise HTTPException(status_code=404, detail="Emergency stop not found")
    return stop


def unassigned_device_ids(db: Session, user: User) -> list[int]:
    """The caller's own devices with no organisation: deliberately not stopped, so say so."""
    if not user.client_id:
        return []
    rows = db.query(HydroDevice.id).filter(HydroDevice.user_id == user.id,
                                           HydroDevice.client_id.is_(None)).all()
    return [row.id for row in rows]


def serialize(db: Session, stop: HydroEmergencyStop) -> dict:
    counts = {s: 0 for s in ("confirmed", "pending", "not_executed", "failed")}
    devices: dict[int, dict] = {}
    for result in stop.results:
        entry = devices.get(result.device_id)
        if entry is None:
            seen = last_seen(db, result.device_id)
            entry = devices[result.device_id] = {
                "device_id": result.device_id, "device_name": result.device_name,
                "online": is_online(seen), "online_at_request": result.was_online,
                "last_seen_at": seen, "actuators": [],
            }
        if result.actuator_id is None:
            continue
        counts[result.status] += 1
        actuator = db.get(HydroActuator, result.actuator_id)
        entry["actuators"].append({
            "actuator_id": result.actuator_id, "type": result.actuator_type, "name": result.actuator_name,
            "status": result.status, "detail": result.detail, "confirmed_at": _utc(result.confirmed_at),
            "previous_state": result.previous_state,
            "reported_state": actuator.reported_state if actuator else None,
            "reported_state_at": _utc(actuator.reported_state_at) if actuator else None,
        })

    total = sum(counts.values())
    if stop.outcome == "no_devices":
        message = "Emergency stop recorded. This organisation has no devices."
    elif stop.outcome == "no_actuators":
        message = "Emergency stop recorded. No actuators are registered."
    elif stop.outcome == "all_confirmed":
        message = f"All {total} actuators confirmed stopped by their controllers."
    else:
        message = (f"Stop command issued. Confirmed: {counts['confirmed']}/{total}, "
                   f"awaiting: {counts['pending']}, NOT executed: {counts['not_executed']}, "
                   f"failed: {counts['failed']}. Check the equipment that is not confirmed.")
    return {
        "id": stop.id, "organisation_id": stop.client_id, "outcome": stop.outcome, "message": message,
        "initiated_by": {"id": stop.initiated_by, "username": stop.initiated_by_username},
        "created_at": _utc(stop.created_at), "active": stop.released_at is None,
        "released_at": _utc(stop.released_at), "released_by": stop.released_by_username,
        "counts": counts, "devices": list(devices.values()),
    }
