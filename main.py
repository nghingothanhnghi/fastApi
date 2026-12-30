from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import os

from app.core.i18n.middleware import I18nMiddleware

from app.android_system.routes import ( devices_router, tap_router)
from app.health.routes import health_router
from app.screen.routes import screen_router

from app.user.routes import (user_router, roles_router, auth_router, password_reset_router, tenants_router, invite_router, members_router, tenant_domains_router)

from app.auth_provider.routes import oauth_router

from app.camera_object_detection.routes import ( object_detection_router, hardware_detection_router, ws_router)

from app.hydro_system.routes import ( system_router, sensor_router, actuator_router, schedule_router, batch_router, flow_reading_router, irrigation_router, flow_sensor_router, growth_plan_router )



from app.payments.routes import (
    payment_router,
    order_router as payment_order_router,
    shift_router as payment_shift_router,
    bank_feed_router as payment_bank_feed_router,
    bank_account_router,
)

from app.jackpot.routes import jackpot_router

from app.product.routes import product_router

from app.cms.routes import cms_router
from app.cms.config import CMS_MEDIA_DIR, CMS_MEDIA_URL

# --- AI Vision module (new) ---
from app.ai_vision.routes import plant_router as ai_plant_router
from app.ai_vision.routes import image_router as ai_image_router
from app.ai_vision.routes import inference_router as ai_inference_router
from app.ai_vision.routes import health_router as ai_health_router
from app.ai_vision.routes import recommendation_router as ai_recommendation_router
from app.ai_vision.routes import prediction_router as ai_prediction_router  # ⚠️ V5
from app.ai_vision import config as ai_vision_config
from app.ai_vision.jobs.inference_job import process_queued_inference_jobs

from app.billiard.routes import billiard_router

from app.middleware.error_handler import catch_exceptions_middleware
from app.core.logging_config import configure_logging
from app.init_db import init_db
from app.user.bootstrap import seed_default_super_admin

from app.migration.controllers import ingest_api
from app.transform_data.controllers import transform_api, template_api

from app.utils.scheduler import start_scheduler, add_job, add_cron_job
from app.billiard.jobs.device_watchdog_job import device_watchdog_job
from app.billiard.config import WATCHDOG_INTERVAL_SECONDS as BILLIARD_WATCHDOG_INTERVAL_SECONDS
from app.transform_data.jobs.transform_job import transform_unprocessed_data
from app.jackpot.jobs.draw_job import draw_job
from app.hydro_system.scheduler import start_sensor_job
from app.hydro_system.jobs.emergency_stop_job import emergency_stop_job
from app.cms.jobs.scheduled_publish_job import publish_scheduled_posts_job
from app.payments.jobs.transfer_expiry_job import expire_stale_transfer_lines_job
from app.user.jobs.password_reset_cleanup_job import purge_password_reset_job
from app.utils.background_tasks import start_hardware_detection_background_tasks
from app.core import config

from fastapi.responses import JSONResponse
import traceback, logging

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await start_hardware_detection_background_tasks()
        logger.info("Hardware detection background tasks started")
    except Exception:
        logger.exception(
            "[Startup Error] Failed to start hardware detection background tasks"
        )
        raise

    yield


app = FastAPI(lifespan=lifespan)

# -----------------------------------------
# Initialization
# -----------------------------------------
init_db()
configure_logging()
seed_default_super_admin()
# -----------------------------------------
# Middleware
# -----------------------------------------
app.add_middleware(I18nMiddleware)

allowed_origins = config.CORS_ALLOWED_ORIGINS or (
    [config.FRONTEND_URL] if config.FRONTEND_URL else ["http://localhost:5173"]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# app.middleware("http")(catch_exceptions_middleware)

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error(f"Exception occurred: {exc}")
    logger.error(traceback.format_exc())
    return JSONResponse(status_code=500, content={"detail": str(exc)})

# -----------------------------------------
# Routers
# -----------------------------------------
app.include_router(auth_router.router)
app.include_router(oauth_router.router)
app.include_router(user_router.router)
app.include_router(tenants_router.router)
app.include_router(tenant_domains_router.router)
app.include_router(invite_router.router)
app.include_router(members_router.router)
app.include_router(roles_router.router)
app.include_router(password_reset_router.router)

app.include_router(devices_router.router, prefix="/devices", tags=["devices"])
app.include_router(tap_router.router, prefix="/tap")

app.include_router(health_router)   # /health, /scheduler/health
app.include_router(screen_router)   # /screen/*

app.include_router(object_detection_router.router, prefix="/object-detection", tags=["object-detection"])
app.include_router(hardware_detection_router.router)
app.include_router(ws_router.router)


app.include_router(system_router.router)  # Handles /hydro/ endpoints
app.include_router(sensor_router.router)   # Handles /sensor/ endpoints
app.include_router(actuator_router.router)   # Handles /actuator/ endpoints
app.include_router(schedule_router.router)   # Handles /schedules/ endpoints
app.include_router(batch_router.router)
app.include_router(flow_reading_router.router)
app.include_router(irrigation_router.router)     # /irrigation/*
app.include_router(flow_sensor_router.router)    # /flow-sensors/*
app.include_router(growth_plan_router.router)    #/growth-plans/*

app.include_router(payment_router.router)  # Handles /payments/ endpoints
app.include_router(payment_order_router.router)       # /payments/orders/*     pay, split, void for any registered business
app.include_router(payment_shift_router.router)       # /payments/shifts/*     cash drawer
app.include_router(payment_bank_feed_router.router)   # /payments/bank-feed/*  SePay webhook + manager tools
app.include_router(bank_account_router.router)  # /payments/bank-accounts/*

app.include_router(jackpot_router.router)  # Handles /jackpot/ endpoints

app.include_router(product_router.router)  # Handles /product/ endpoints

app.include_router(cms_router)      # Handles /cms/* endpoints

app.include_router(ingest_api.router)
app.include_router(transform_api.router)
app.include_router(template_api.router)

# --- AI Vision module (new) ---
app.include_router(ai_plant_router.router)
app.include_router(ai_plant_router.camera_router)
app.include_router(ai_image_router.router)
app.include_router(ai_inference_router.router)
app.include_router(ai_health_router.router)
app.include_router(ai_recommendation_router.router)
app.include_router(ai_prediction_router.router)


app.include_router(billiard_router)   # /tables, /sessions, /reports
# -----------------------------------------
# Static File Mounts (profile images, products, etc.)
# -----------------------------------------
# Ensure upload folder exists
os.makedirs(config.UPLOAD_DIR, exist_ok=True)
os.makedirs(config.MEDIA_DIR, exist_ok=True)
os.makedirs(config.QR_CODE_DIR, exist_ok=True)
os.makedirs(CMS_MEDIA_DIR, exist_ok=True)
os.makedirs(ai_vision_config.AI_VISION_IMAGE_DIR, exist_ok=True)

# alongside your other app.mount() calls
app.mount(CMS_MEDIA_URL, StaticFiles(directory=CMS_MEDIA_DIR), name="cms_media")


# Serve /uploads/profile_images/* → uploads/profile_images/
app.mount(
    config.STATIC_URL_BASE,
    StaticFiles(directory=config.UPLOAD_DIR),
    name="profile_images"
)

# Serve /static/products/* → uploads/products/
app.mount(
    config.MEDIA_URL,
    StaticFiles(directory=config.MEDIA_DIR),
    name="products"
)

# Serve /static/qr_codes/* → uploads/qr_codes/
app.mount(
    config.QR_CODE_URL,
    StaticFiles(directory=config.QR_CODE_DIR),
    name="qr_codes"
)

# Serve /static/ai_vision_images/* → uploads/ai_vision_images/
app.mount(
    ai_vision_config.AI_VISION_IMAGE_URL,
    StaticFiles(directory=ai_vision_config.AI_VISION_IMAGE_DIR),
    name="ai_vision_images"
)

# -----------------------------------------
# Scheduler Jobs
# -----------------------------------------
try:
    start_scheduler()  # Start global scheduler

    start_sensor_job()  # Register hydro system sensor job
    # start_batch_stage_job() <- removed: already started by start_sensor_job()
    add_job(
        emergency_stop_job,
        job_id="hydro_emergency_stop_job",
        module="hydro",
        seconds=15,
        job_name="Hydro Emergency Stop Confirmation"
    )

    add_job(
        transform_unprocessed_data,
        job_id="transform_job",
        seconds=10
    )

    # Tue/Thu/Sat at 18:00 local time
    add_cron_job(
        draw_job,
        job_id="jackpot_draw_job",
        module="jackpot",
        day_of_week="tue,thu,sat",
        hour=18,
        minute=0,
        job_name="Jackpot Draw Job"
    )

    # CMS: publish scheduled posts every minute
    add_job(
        publish_scheduled_posts_job,
        job_id="cms_scheduled_publish_job",
        module="cms",
        seconds=60,
        job_name="CMS Scheduled Publish Job"
    )

    # Payments: expire stale bank-transfer lines
    add_job(
        expire_stale_transfer_lines_job,
        job_id="payments_transfer_expiry_job",
        module="payments",
        minutes=5,
        job_name="Payments Transfer Expiry Job"
    )

    # Billiard: record controllers that went silent (online -> offline) and alert
    add_job(
        device_watchdog_job,
        job_id="billiard_device_watchdog_job",
        module="billiard",
        seconds=BILLIARD_WATCHDOG_INTERVAL_SECONDS,
        job_name="Billiard Device Watchdog Job"
    )

    # AI Vision: process queued jobs every 15 seconds
    add_job(
        process_queued_inference_jobs,
        job_id="ai_vision_inference_job",
        module="ai_vision",
        seconds=15,
        job_name="AI Vision Inference Job"
    )

    # Users: delete expired password reset codes and tokens
    add_job(
        purge_password_reset_job,
        job_id="password_reset_cleanup_job",
        minutes=60,
        job_name="Password Reset Cleanup Job"
    )

except Exception:
    logger.exception("[Startup Error] Failed to register background jobs")
