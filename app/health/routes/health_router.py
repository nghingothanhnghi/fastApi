# app/health/routes/health_router.py
# Public on purpose: load balancers and uptime monitors have no token. Never return tenant data here.
from fastapi import APIRouter

from app.utils.adb_client import adb_manager

router = APIRouter(tags=["Health"])


@router.get("/health")
def health_check():
    """Health check endpoint to verify the server is running."""
    adb_status = "connected" if adb_manager is not None else "not connected"
    return {"status": "ok", "message": f"Server is running, ADB is {adb_status}"}
