# app/utils/scheduler.py
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger
from tzlocal import get_localzone
from datetime import datetime
import threading
import logging

logger = logging.getLogger(__name__)

scheduler = BackgroundScheduler(timezone=get_localzone())
scheduler_lock = threading.Lock()

JOB_REGISTRY = {}

def get_scheduler_health():
    with scheduler_lock:
        is_running = scheduler.running
        active_ids = {job.id for job in scheduler.get_jobs()}

        jobs_status = []
        running_count = 0
        stopped_count = 0

        for job_id, meta in JOB_REGISTRY.items():
            running = job_id in active_ids
            jobs_status.append({
                "id": job_id,
                "name": meta.get("name", job_id),
                "status": "running" if running else "stopped",
                "module": meta.get("module"),
            })
            if running:
                running_count += 1
            else:
                stopped_count += 1

        return {
            "scheduler_running": is_running,
            "jobs": jobs_status,
            "job_count": len(active_ids),
            "running_count": running_count,
            "stopped_count": stopped_count,
        }


def start_scheduler():
    with scheduler_lock:
        if not scheduler.running:
            scheduler.start()
            print("[Scheduler] Started.")

def add_job(func, job_id: str, job_name: str = None, run_immediately: bool = False, module: str = None, **kwargs):
    """
    Register a job with an interval trigger.
    Accepts interval parameters like seconds=60, minutes=5, hours=12.

    module="billiard" shows the job in /scheduler/health to tenants that have that module.

    run_immediately=True fires the job once right away (first run) instead of
    waiting a full interval. Without it a 12h job would not run for 12h after
    every restart.
    """
    with scheduler_lock:
        existing = scheduler.get_job(job_id)
        if existing:
            logger.info(f"[Scheduler] Job '{job_id}' already exists.")
            return

        extra = {}
        if run_immediately:
            extra["next_run_time"] = datetime.now(scheduler.timezone)

        scheduler.add_job(
            func,
            IntervalTrigger(**kwargs),
            id=job_id,
            replace_existing=True,
            **extra,
        )
        JOB_REGISTRY[job_id] = {
            "id": job_id,
            "name": job_name or job_id,
            "module": module,
        }
        logger.info(f"[Scheduler] Job '{job_id}' added with interval {kwargs}")


def remove_job(job_id: str):
    with scheduler_lock:
        job = scheduler.get_job(job_id)
        if job:
            scheduler.remove_job(job_id)
            logger.info(f"Removed job '{job_id}'")          


def add_cron_job(func, job_id: str, day_of_week: str, hour: int, minute: int = 0, job_name: str = None, module: str = None):
    """
    Register a job using a cron schedule. Example day_of_week: "tue,thu,sat".
    """
    with scheduler_lock:
        existing = scheduler.get_job(job_id)
        if existing:
            logger.info(f"[Scheduler] Job '{job_id}' already exists.")
            return

        trigger = CronTrigger(day_of_week=day_of_week, hour=hour, minute=minute)
        scheduler.add_job(func, trigger, id=job_id, replace_existing=True)
        JOB_REGISTRY[job_id] = {
            "id": job_id,
            "name": job_name or job_id,
            "module": module,
        }
        logger.info(f"[Scheduler] Job '{job_id}' added (cron {day_of_week} {hour:02d}:{minute:02d})")