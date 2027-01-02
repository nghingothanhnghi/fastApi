# app/hydro_system/models/plant_batch.py
# PlantBatch model representing a batch of plants in the hydroponic system
from app.utils.clock import utcnow
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, func, Boolean, JSON, Date
from datetime import datetime
from sqlalchemy.orm import relationship
from app.database import Base

class PlantBatch(Base):
    __tablename__ = "plant_batches"

    id = Column(Integer, primary_key=True)
    plant_id = Column(Integer, ForeignKey("plants.id"))

    # ✅ NEW — which cultivation plan (of possibly several) this batch
    # follows for the plant species above. Nullable for backward
    # compatibility with existing rows / migration backfill.
    plan_id = Column(Integer, ForeignKey("growth_plans.id"), nullable=True)

    current_stage_id = Column(Integer, ForeignKey("growth_stages.id"), nullable=True)
    zone_id = Column(Integer, ForeignKey("devices_hydro.id"), nullable=True)  # link to HydroDevice.id

    plant = relationship("Plant")
    plan = relationship("GrowthPlan")
    current_stage = relationship("GrowthStage")
    device = relationship("HydroDevice")

    # Owning organisation. While a batch sits on a zone the zone's device decides
    # (kept in step by plant_batch_service); this covers batches without a zone.
    client_id = Column(String, nullable=True, index=True)

    start_date = Column(Date, nullable=False)
    status = Column(String(20), default="growing")

    created_at = Column(DateTime, default=utcnow)