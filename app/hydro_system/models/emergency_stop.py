# Emergency stop audit trail and controller liveness.
# No foreign keys to devices or actuators on purpose: the log must outlive them.
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from app.database import Base


class HydroEmergencyStop(Base):
    __tablename__ = "hydro_emergency_stops"

    id = Column(Integer, primary_key=True, index=True)
    # NULL = the initiator has no organisation; the stop covers their own devices only
    client_id = Column(String, nullable=True, index=True)
    initiated_by = Column(Integer, nullable=False)
    initiated_by_username = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    outcome = Column(String, nullable=False)

    # While released_at is NULL nothing in scope can be switched on
    released_at = Column(DateTime(timezone=True), nullable=True, index=True)
    released_by = Column(Integer, nullable=True)
    released_by_username = Column(String, nullable=True)

    results = relationship(
        "HydroEmergencyStopResult", cascade="all, delete-orphan",
        order_by="HydroEmergencyStopResult.id",
    )


class HydroEmergencyStopResult(Base):
    __tablename__ = "hydro_emergency_stop_results"

    id = Column(Integer, primary_key=True)
    stop_id = Column(Integer, ForeignKey("hydro_emergency_stops.id"), nullable=False, index=True)
    device_id = Column(Integer, nullable=False)
    device_name = Column(String, nullable=False)
    actuator_id = Column(Integer, nullable=True, index=True)     # NULL: device has no actuators
    actuator_type = Column(String, nullable=True)
    actuator_name = Column(String, nullable=True)

    was_online = Column(Boolean, nullable=False)
    device_last_seen_at = Column(DateTime(timezone=True), nullable=True)
    previous_state = Column(Boolean, nullable=True)
    previous_manual_state = Column(Boolean, nullable=True)

    # pending | confirmed | not_executed | failed | no_actuators
    status = Column(String, nullable=False)
    detail = Column(String, nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False)


class HydroDeviceHeartbeat(Base):
    """Last time the controller itself talked to the server."""
    __tablename__ = "hydro_device_heartbeats"

    device_id = Column(Integer, primary_key=True, autoincrement=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=False)
