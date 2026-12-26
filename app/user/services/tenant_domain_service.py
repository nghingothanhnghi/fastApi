"""Tenant custom-domain lifecycle and host lookup.

The public host is security-sensitive: only an active, DNS-verified domain may
select a tenant.  Client supplied tenant IDs are deliberately not involved.
"""
from __future__ import annotations

import ipaddress
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Callable, Iterable

import dns.resolver
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.user.models.tenant_domain import TenantDomain

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_hostname(value: str) -> str:
    """Normalize a Host header/domain input and reject unsafe host forms."""
    hostname = (value or "").strip().lower().rstrip(".")
    if hostname.count(":") == 1:
        candidate, port = hostname.rsplit(":", 1)
        if port.isdigit():
            hostname = candidate.rstrip(".")
    if not hostname or len(hostname) > 253:
        raise ValueError("A valid hostname is required")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ValueError("IP addresses cannot be tenant domains")
    if hostname == "localhost" or "." not in hostname or any(not _LABEL.fullmatch(label) for label in hostname.split(".")):
        raise ValueError("A valid DNS hostname is required")
    reserved = {x.strip().lower().rstrip(".") for x in os.getenv("RESERVED_PLATFORM_DOMAINS", "").split(",") if x.strip()}
    if hostname in reserved:
        raise ValueError("This hostname is reserved by the platform")
    return hostname


def verification_record_name(hostname: str) -> str:
    return f"_farmapp-verify.{hostname}"


def _lookup_txt(record_name: str) -> Iterable[str]:
    answers = dns.resolver.resolve(record_name, "TXT")
    for answer in answers:
        strings = getattr(answer, "strings", None)
        if strings:
            yield "".join(part.decode("utf-8") for part in strings)
        else:
            yield str(answer).strip('"')


class TenantDomainService:
    def __init__(self, txt_lookup: Callable[[str], Iterable[str]] = _lookup_txt):
        self.txt_lookup = txt_lookup

    @staticmethod
    def expected_value(domain: TenantDomain) -> str:
        return f"farmapp-verify={domain.verification_token}"

    def create(self, db: Session, client_id: str, hostname: str) -> TenantDomain:
        try:
            normalized = normalize_hostname(hostname)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        domain = TenantDomain(
            client_id=client_id,
            hostname=normalized,
            status="pending",
            verification_token=secrets.token_urlsafe(32),
        )
        db.add(domain)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT, "Hostname is already assigned") from exc
        db.refresh(domain)
        return domain

    @staticmethod
    def list_for_tenant(db: Session, client_id: str) -> list[TenantDomain]:
        return list(db.query(TenantDomain).filter(TenantDomain.client_id == client_id).order_by(TenantDomain.created_at).all())

    @staticmethod
    def get_for_tenant(db: Session, client_id: str, domain_id: str) -> TenantDomain:
        domain = db.query(TenantDomain).filter(
            TenantDomain.id == domain_id, TenantDomain.client_id == client_id
        ).one_or_none()
        if domain is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Domain not found")
        return domain

    def verify(self, db: Session, domain: TenantDomain) -> TenantDomain:
        if domain.status == "disabled":
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enable the domain before verifying it")
        try:
            verified = self.expected_value(domain) in set(self.txt_lookup(verification_record_name(domain.hostname)))
        except (dns.exception.DNSException, OSError):
            verified = False
        if not verified:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "DNS verification record was not found")
        domain.status = "active"
        domain.verified_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(domain)
        return domain

    def update(self, db: Session, domain: TenantDomain, *, is_primary: bool | None, enabled: bool | None) -> TenantDomain:
        if enabled is False:
            domain.status = "disabled"
            domain.is_primary = False
        elif enabled is True and domain.status == "disabled":
            domain.status = "pending"
            domain.verified_at = None
        if is_primary is True:
            if domain.status != "active":
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Only an active domain can be primary")
            db.query(TenantDomain).filter(
                TenantDomain.client_id == domain.client_id,
                TenantDomain.id != domain.id,
                TenantDomain.is_primary.is_(True),
            ).update({TenantDomain.is_primary: False}, synchronize_session=False)
            domain.is_primary = True
        elif is_primary is False:
            domain.is_primary = False
        db.commit()
        db.refresh(domain)
        return domain

    @staticmethod
    def delete(db: Session, domain: TenantDomain) -> None:
        db.delete(domain)
        db.commit()

    @staticmethod
    def get_active_by_hostname(db: Session, hostname: str) -> TenantDomain | None:
        try:
            hostname = normalize_hostname(hostname)
        except ValueError:
            return None
        return db.query(TenantDomain).filter(
            TenantDomain.hostname == hostname, TenantDomain.status == "active"
        ).one_or_none()


tenant_domain_service = TenantDomainService()
