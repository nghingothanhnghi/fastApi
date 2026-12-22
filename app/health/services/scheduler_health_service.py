# app/health/services/scheduler_health_service.py
# What one user may see of the global scheduler. A job is visible to a tenant when the tenant has the job's
# module (see add_job(..., module="...")). Jobs without a module are platform jobs: super admin only.
from sqlalchemy.orm import Session

from app.user.models.client import Client
from app.user.models.user import User
from app.user.utils.tenant import load_modules
from app.utils.scheduler import get_scheduler_health


def get_scheduler_health_for(db: Session, user: User) -> dict:
    health = get_scheduler_health()
    if user.is_super_admin():
        return health

    tenant = db.get(Client, user.client_id)
    enabled = set(load_modules(tenant.modules if tenant else None))
    jobs = [job for job in health["jobs"] if job["module"] in enabled]
    running = sum(job["status"] == "running" for job in jobs)

    return {
        "scheduler_running": health["scheduler_running"],
        "jobs": jobs,
        "job_count": running,
        "running_count": running,
        "stopped_count": len(jobs) - running,
    }
