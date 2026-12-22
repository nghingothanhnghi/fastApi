# app/health/routes/__init__.py
from fastapi import APIRouter

from app.health.routes.health_router import router as liveness_router
from app.health.routes.scheduler_health_router import router as scheduler_router

health_router = APIRouter()
health_router.include_router(liveness_router)    # /health            public (uptime probes)
health_router.include_router(scheduler_router)   # /scheduler/health  signed-in tenant users
