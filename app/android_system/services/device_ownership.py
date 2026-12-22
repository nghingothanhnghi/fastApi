# app/android_system/services/device_ownership.py
# Which tenant owns which phone (devices.client_id). A phone with no owner is visible to the super admin only.
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.android_system.models.device import Device
from app.user.models.user import User


def owned_serials(db: Session, user: User) -> Optional[set[str]]:
    """Serials the user may see. None means "no restriction" (platform super admin)."""
    if user.is_super_admin():
        return None
    if not user.client_id:
        return set()
    return set(db.scalars(select(Device.serial).where(Device.client_id == user.client_id)))


def can_access(db: Session, user: User, serial: str) -> bool:
    serials = owned_serials(db, user)
    return serials is None or serial in serials


def assign_tenant(db: Session, serial: str, client_id: Optional[str]) -> Optional[Device]:
    """Give a registered phone to a tenant (None takes it back). Returns None for an unknown serial."""
    device = db.scalar(select(Device).where(Device.serial == serial))
    if device is None:
        return None
    device.client_id = client_id
    db.commit()
    db.refresh(device)
    return device
