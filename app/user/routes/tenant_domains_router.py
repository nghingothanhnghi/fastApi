from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.user.models.user import User
from app.user.schemas.tenant import TenantDomainCreate, TenantDomainOut, TenantDomainUpdate
from app.user.services.tenant_domain_service import (
    tenant_domain_service,
    verification_record_name,
)
from app.user.utils.token import require_permission

router = APIRouter(prefix="/tenants/me/domains", tags=["Tenant Domains"])


def _out(domain) -> TenantDomainOut:
    return TenantDomainOut(
        id=domain.id,
        hostname=domain.hostname,
        status=domain.status,
        is_primary=domain.is_primary,
        verified_at=domain.verified_at,
        verification={
            "method": "dns_txt",
            "record_name": verification_record_name(domain.hostname),
            "expected_value": tenant_domain_service.expected_value(domain),
        },
    )


@router.get("", response_model=list[TenantDomainOut])
def list_domains(
    db: Session = Depends(get_db), current_user: User = Depends(require_permission("tenant.domain.manage"))
):
    return [_out(domain) for domain in tenant_domain_service.list_for_tenant(db, current_user.client_id)]


@router.post("", response_model=TenantDomainOut, status_code=status.HTTP_201_CREATED)
def create_domain(
    data: TenantDomainCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("tenant.domain.manage")),
):
    return _out(tenant_domain_service.create(db, current_user.client_id, data.hostname))


@router.get("/{domain_id}", response_model=TenantDomainOut)
def get_domain(
    domain_id: str,
    db: Session = Depends(get_db), current_user: User = Depends(require_permission("tenant.domain.manage")),
):
    return _out(tenant_domain_service.get_for_tenant(db, current_user.client_id, domain_id))


@router.post("/{domain_id}/verify", response_model=TenantDomainOut)
def verify_domain(
    domain_id: str,
    db: Session = Depends(get_db), current_user: User = Depends(require_permission("tenant.domain.manage")),
):
    domain = tenant_domain_service.get_for_tenant(db, current_user.client_id, domain_id)
    return _out(tenant_domain_service.verify(db, domain))


@router.patch("/{domain_id}", response_model=TenantDomainOut)
def update_domain(
    domain_id: str,
    data: TenantDomainUpdate,
    db: Session = Depends(get_db), current_user: User = Depends(require_permission("tenant.domain.manage")),
):
    domain = tenant_domain_service.get_for_tenant(db, current_user.client_id, domain_id)
    return _out(tenant_domain_service.update(db, domain, is_primary=data.is_primary, enabled=data.enabled))


@router.delete("/{domain_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_domain(
    domain_id: str,
    db: Session = Depends(get_db), current_user: User = Depends(require_permission("tenant.domain.manage")),
):
    domain = tenant_domain_service.get_for_tenant(db, current_user.client_id, domain_id)
    tenant_domain_service.delete(db, domain)
