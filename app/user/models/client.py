# app/user/models/client.py
# A tenant: one customer organisation (a billiard club, a farm, a publisher ...).
# `id` is the same string stored in users.client_id (and in every tenant-owned table), so existing data maps
# onto it without rewriting any rows.
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, func

from app.database import Base


class Client(Base):
    __tablename__ = "clients"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)      # False = suspended by the platform
    owner_user_id = Column(Integer, nullable=True, index=True)     # the user who registered the tenant
    modules = Column(Text, nullable=True)                          # JSON list of enabled business modules (NULL = all)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
