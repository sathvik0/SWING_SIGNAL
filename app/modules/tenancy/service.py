from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import DomainError
from app.models import Business, BusinessConfiguration, BusinessLocation
from app.modules.tenancy.schemas import (
    DEFAULT_TEMPLATES,
    AgentSettings,
    BookingPolicy,
    CancellationPolicy,
    RetentionPolicy,
)


@dataclass(frozen=True)
class BusinessConfig:
    business: Business
    booking: BookingPolicy
    cancellation: CancellationPolicy
    agent: AgentSettings
    retention: RetentionPolicy
    templates: dict[str, str]
    escalation_contacts: list[dict[str, str]]


def load_config(db: Session, business_id: uuid.UUID) -> BusinessConfig:
    business = db.get(Business, business_id)
    cfg = db.scalar(select(BusinessConfiguration).where(BusinessConfiguration.business_id == business_id))
    if business is None or cfg is None:
        raise DomainError("BUSINESS_NOT_FOUND", "Business configuration not found", 404)
    return BusinessConfig(
        business=business,
        booking=BookingPolicy.model_validate(cfg.booking_policy or {}),
        cancellation=CancellationPolicy.model_validate(cfg.cancellation_policy or {}),
        agent=AgentSettings.model_validate(cfg.agent_settings or {}),
        retention=RetentionPolicy.model_validate(cfg.retention_policy or {}),
        templates={**DEFAULT_TEMPLATES, **(cfg.message_templates or {})},
        escalation_contacts=list(cfg.escalation_contacts or []),
    )


def get_location(db: Session, business_id: uuid.UUID, location_id: uuid.UUID) -> BusinessLocation:
    loc = db.scalar(
        select(BusinessLocation).where(
            BusinessLocation.id == location_id, BusinessLocation.business_id == business_id
        )
    )
    if loc is None or not loc.is_active:
        raise DomainError("LOCATION_NOT_FOUND", "Location not found", 404)
    return loc


def default_location(db: Session, business_id: uuid.UUID) -> BusinessLocation:
    loc = db.scalar(
        select(BusinessLocation)
        .where(BusinessLocation.business_id == business_id, BusinessLocation.is_active.is_(True))
        .order_by(BusinessLocation.created_at)
    )
    if loc is None:
        raise DomainError("LOCATION_NOT_FOUND", "Business has no active location", 404)
    return loc
