# app/cms/models/tag.py
from sqlalchemy import UniqueConstraint
from sqlalchemy import Column, Integer, String, DateTime, func
from sqlalchemy.orm import relationship
from app.database import Base
from app.user.utils.tenant_scope import TenantOwned


class CmsTag(TenantOwned, Base):
    __tablename__ = "cms_tags"
    __table_args__ = (UniqueConstraint("client_id", "name", name="uq_cms_tags_client_name"), UniqueConstraint("client_id", "slug", name="uq_cms_tags_client_slug"),)

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    slug = Column(String(120), index=True, nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    posts = relationship("CmsPost", secondary="cms_post_tags", back_populates="tags")

    def __repr__(self):
        return f"<CmsTag(id={self.id}, slug={self.slug!r})>"
