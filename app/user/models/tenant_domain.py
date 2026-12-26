"""Verified host names owned by a tenant (``Client`` in the current schema)."""
from uuid import uuid4

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, String, func, text

from app.database import Base


class TenantDomain(Base):
    __tablename__ = "tenant_domains"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid4()))
    client_id = Column(String, ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    hostname = Column(String(253), nullable=False, unique=True, index=True)
    status = Column(String(20), nullable=False, default="pending", index=True)
    verification_token = Column(String(128), nullable=False)
    is_primary = Column(Boolean, nullable=False, default=False)
    verified_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'active', 'disabled')", name="ck_tenant_domains_status"),
        # Enforced by SQLite and PostgreSQL; prevents two primary public hosts for one tenant.
        Index(
            "uq_tenant_domains_one_primary",
            "client_id",
            unique=True,
            sqlite_where=text("is_primary = 1 AND status = 'active'"),
            postgresql_where=text("is_primary AND status = 'active'"),
        ),
    )
