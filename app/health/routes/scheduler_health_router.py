# app/health/routes/scheduler_health_router.py
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.health.services.scheduler_health_service import get_scheduler_health_for
from app.user.models.user import User
from app.user.utils.token import get_current_user

router = APIRouter(prefix="/scheduler", tags=["Scheduler"])


@router.get("/health", summary="Scheduler health check")
def scheduler_health(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Jobs of the modules enabled for the caller's tenant. The platform super admin sees every job."""
    return get_scheduler_health_for(db, current_user)
