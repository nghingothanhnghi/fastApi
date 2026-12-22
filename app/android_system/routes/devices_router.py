from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session
from app.android_system.device_manager import device_manager
from app.android_system.services.device_ownership import assign_tenant
from app.user.enums.role_enum import RoleEnum
from app.user.models.client import Client
from app.user.utils.role_requirements import require_roles
from app.database import get_db
import logging

from fastapi import Depends
from app.android_system.services.device_ownership import owned_serials
from app.android_system.utils.access import require_android_user, require_own_device
from app.user.models.user import User
from app.user.enums.role_enum import RoleEnum
from app.user.utils.role_requirements import require_roles
_OWN_DEVICE = [Depends(require_own_device)]
_SUPER_ADMIN = [Depends(require_roles(RoleEnum.SUPER_ADMIN))]

router = APIRouter(dependencies=[Depends(require_android_user)])
logger = logging.getLogger(__name__)

@router.get("")
def list_devices(db: Session = Depends(get_db), current_user: User = Depends(require_android_user)):
    try:
        # Get discovered devices
        serials = owned_serials(db, current_user)
        devices = [d for d in device_manager.discover_devices() if serials is None or d.get("serial") in serials]
        device_serials = [device.get("serial") for device in devices if device.get("serial")]
        
        return {
            "status": "ok", 
            "message": f"Found {len(devices)} devices", 
            "devices": device_serials,
            "device_details": devices
        }
    except Exception as e:
        logger.error(f"Error listing devices: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/status", dependencies=_SUPER_ADMIN)
def get_adb_status():
    """Get detailed ADB status information"""
    try:
        connection_status = device_manager.get_connection_status()
        return {
            "status": "ok",
            **connection_status["adb_status"]
        }
    except Exception as e:
        logger.error(f"Error getting ADB status: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/details")
def get_device_details(db: Session = Depends(get_db), current_user: User = Depends(require_android_user)):
    """Get detailed information about all connected devices"""
    try:
        serials = owned_serials(db, current_user)
        devices = [d for d in device_manager.discover_devices() if serials is None or d.get("serial") in serials]
        
        return {
            "status": "ok",
            "count": len(devices),
            "devices": devices,
            "using_mock": device_manager.adb_client.is_mock
        }
    except Exception as e:
        logger.error(f"Error getting device details: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/restart-adb", dependencies=_SUPER_ADMIN)
def restart_adb():
    """Restart ADB server"""
    try:
        result = device_manager.restart_adb_server()
        if result.get("success", False):
            return {"status": "ok", **result}
        else:
            raise HTTPException(status_code=500, detail=result.get("error", "Unknown error"))
    except Exception as e:
        logger.error(f"Error restarting ADB: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
@router.get("/{device_serial}", dependencies=_OWN_DEVICE)
def get_device_detail(device_serial: str):
    """Get detailed information about a specific device"""
    try:
        device_info = device_manager.get_device_info(device_serial)
        if not device_info:
            raise HTTPException(status_code=404, detail=f"Device {device_serial} not found")
        
        return {
            "status": "ok",
            "device": device_info,
            "using_mock": device_manager.adb_client.is_mock
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting device detail: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/register", dependencies=_SUPER_ADMIN)
def register_device(serial: str, name: str = None, db: Session = Depends(get_db)):
    """Register a device in the database"""
    try:
        device = device_manager.register_device(db, serial, name)
        return {"status": "ok", "device": device.to_dict()}
    except Exception as e:
        logger.error(f"Error registering device: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/registered/list")
def get_registered_devices(db: Session = Depends(get_db), current_user: User = Depends(require_android_user)):
    """Get all registered devices from database"""
    try:
        serials = owned_serials(db, current_user)
        devices = [d for d in device_manager.get_registered_devices(db) if serials is None or d.serial in serials]
        return {
            "status": "ok",
            "count": len(devices),
            "devices": [device.to_dict() for device in devices]
        }
    except Exception as e:
        logger.error(f"Error getting registered devices: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/sync", dependencies=_SUPER_ADMIN)
def sync_devices(db: Session = Depends(get_db)):
    """Sync discovered devices with database"""
    try:
        result = device_manager.sync_devices(db)
        return {"status": "ok", **result}
    except Exception as e:
        logger.error(f"Error syncing devices: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/{device_serial}/health", dependencies=_OWN_DEVICE)
def check_device_health(device_serial: str):
    """Check device health and connectivity"""
    try:
        health_info = device_manager.check_device_health(device_serial)
        return {"status": "ok", **health_info}
    except Exception as e:
        logger.error(f"Error checking device health: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.put("/{device_serial}/tenant", dependencies=[Depends(require_roles(RoleEnum.SUPER_ADMIN))])
def set_device_tenant(device_serial: str, client_id: str = None, db: Session = Depends(get_db)):
    """Platform super admin: give a registered device to a tenant (omit client_id to take it back)."""
    if client_id and db.get(Client, client_id) is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    device = assign_tenant(db, device_serial, client_id)
    if device is None:
        raise HTTPException(status_code=404, detail=f"Device {device_serial} is not registered")
    return {"status": "ok", "device": device.to_dict()}
