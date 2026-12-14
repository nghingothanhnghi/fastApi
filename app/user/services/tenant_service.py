# app/user/services/tenant_service.py
# Tenant (tenant) records. Services commit, like the reset service.
import uuid
from typing import List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.user.models.client import Client
from app.user.models.user import User
from app.user.utils.tenant import default_modules, dump_modules


class TenantService:

    @staticmethod
    def create(
        db: Session, name: str, owner_user_id: Optional[int] = None, modules: Optional[List[str]] = None
    ) -> Client:
        tenant = Client(
            id=str(uuid.uuid4()), name=name.strip(), is_active=True, owner_user_id=owner_user_id,
            modules=dump_modules(modules if modules is not None else default_modules()),
        )
        db.add(tenant)
        db.commit()
        db.refresh(tenant)
        return tenant

    @staticmethod
    def get(db: Session, tenant_id: str) -> Optional[Client]:
        return db.get(Client, tenant_id)

    @staticmethod
    def list(db: Session, skip: int = 0, limit: int = 100, search: Optional[str] = None) -> List[Client]:
        stmt = select(Client).order_by(Client.created_at.desc(), Client.id)
        if search:
            stmt = stmt.where(func.lower(Client.name).contains(search.strip().lower()))
        return list(db.scalars(stmt.offset(skip).limit(limit)))

    @staticmethod
    def user_counts(db: Session, tenant_ids: List[str]) -> dict:
        if not tenant_ids:
            return {}
        rows = db.execute(
            select(User.client_id, func.count(User.id)).where(User.client_id.in_(tenant_ids)).group_by(User.client_id)
        )
        return {cid: n for cid, n in rows}

    @staticmethod
    def update(
        db: Session, tenant: Client, name: Optional[str] = None, is_active: Optional[bool] = None,
        modules: Optional[List[str]] = None,
    ) -> Client:
        if name is not None:
            tenant.name = name.strip()
        if is_active is not None:
            tenant.is_active = is_active
        if modules is not None:
            tenant.modules = dump_modules(modules)
        db.commit()
        db.refresh(tenant)
        return tenant


tenant_service = TenantService()
