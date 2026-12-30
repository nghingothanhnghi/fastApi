from app.database import SessionLocal
from app.hydro_system.services import emergency_stop_service


def emergency_stop_job():
    """Write the final outcome to the log even if nobody is looking at it."""
    db = SessionLocal()
    try:
        emergency_stop_service.expire_pending(db)
    finally:
        db.close()
