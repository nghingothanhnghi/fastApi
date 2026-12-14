# app/user/jobs/password_reset_cleanup_job.py
# Scheduled job: delete password reset codes and tokens that expired more than a day ago.
# Registered in main.py with add_job(...). Safe to run in several workers at once (plain DELETE).
# Only the row count is logged, never codes, tokens or emails.
import logging

from app.database import SessionLocal
from app.user.services.password_reset_service import password_reset_service

logger = logging.getLogger(__name__)


def purge_password_reset_job() -> None:
    db = SessionLocal()
    try:
        removed = password_reset_service.purge_expired(db)
        if removed:
            logger.info("Password reset cleanup removed %d expired rows", removed)
    except Exception as exc:
        db.rollback()
        logger.error("Password reset cleanup failed (%s)", type(exc).__name__)
    finally:
        db.close()