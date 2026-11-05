"""Platform administration: tenant provisioning. Runs under the system DB role."""

from __future__ import annotations

import re
import uuid
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.phone import normalize_phone
from app.core.security import hash_password
from app.models import (
    Business,
    BusinessConfiguration,
    BusinessLocation,
    BusinessUser,
    MembershipStatus,
    PhoneNumber,
    ReservationResource,
    Role,
    User,
)
from app.modules.audit.service import record_audit
from app.modules.tenancy.schemas import (
    AgentSettings,
    BookingPolicy,
    CancellationPolicy,
    LocationIn,
    RetentionPolicy,
)


class ResourceIn(BaseModel):
    name: str
    resource_type: str = "table"
    min_capacity: int = Field(default=1, ge=1)
    max_capacity: int = Field(ge=1)


class OwnerIn(BaseModel):
    email: str
    full_name: str
    password: str = Field(min_length=10)


class ProvisionBusinessIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = None
    vertical: str = "restaurant"
    location: LocationIn
    phone_number: str
    booking_policy: BookingPolicy = Field(default_factory=BookingPolicy)
    cancellation_policy: CancellationPolicy = Field(default_factory=CancellationPolicy)
    agent_settings: AgentSettings = Field(default_factory=AgentSettings)
    resources: list[ResourceIn] = Field(default_factory=list)
    owner: OwnerIn | None = None


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "business"


def get_or_create_user(db: Session, email: str, full_name: str, password: str | None) -> User:
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        if password is None:
            raise ValueError("password required for new user")
        user = User(email=email, full_name=full_name, password_hash=hash_password(password))
        db.add(user)
        db.flush()
    return user


def add_member(db: Session, business_id: uuid.UUID, user_id: uuid.UUID, role_name: str) -> BusinessUser:
    role = db.scalar(select(Role).where(Role.business_id.is_(None), Role.name == role_name))
    if role is None:
        raise ValueError(f"unknown role {role_name}")
    m = BusinessUser(
        business_id=business_id, user_id=user_id, role_id=role.id, status=MembershipStatus.ACTIVE
    )
    db.add(m)
    db.flush()
    return m


def provision_business(db: Session, data: ProvisionBusinessIn, actor_id: str | None = None) -> dict[str, Any]:
    """Creates business, configuration, first location, phone number, resources and optional owner.
    Caller commits."""
    phone = normalize_phone(data.phone_number)
    if phone is None:
        raise ValueError("invalid phone number")
    business = Business(
        name=data.name,
        slug=data.slug or f"{_slugify(data.name)}-{uuid.uuid4().hex[:6]}",
        vertical=data.vertical,
        preferred_language=data.agent_settings.language,
    )
    db.add(business)
    db.flush()
    db.add(
        BusinessConfiguration(
            business_id=business.id,
            booking_policy=data.booking_policy.model_dump(),
            cancellation_policy=data.cancellation_policy.model_dump(),
            agent_settings=data.agent_settings.model_dump(),
            retention_policy=RetentionPolicy().model_dump(),
            message_templates={},
            escalation_contacts=[],
        )
    )
    loc = BusinessLocation(business_id=business.id, **data.location.model_dump())
    db.add(loc)
    db.flush()
    db.add(PhoneNumber(business_id=business.id, location_id=loc.id, e164=phone, provider="mock"))
    for r in data.resources:
        db.add(ReservationResource(business_id=business.id, location_id=loc.id, **r.model_dump()))
    owner_id = None
    if data.owner:
        user = get_or_create_user(db, data.owner.email, data.owner.full_name, data.owner.password)
        add_member(db, business.id, user.id, "owner")
        owner_id = user.id
    db.flush()
    record_audit(
        db,
        business_id=business.id,
        actor_type="user" if actor_id else "system",
        actor_id=actor_id,
        action="business.provisioned",
        entity_type="business",
        entity_id=business.id,
        details={"name": data.name, "vertical": data.vertical},
    )
    return {
        "business_id": business.id,
        "location_id": loc.id,
        "phone_number": phone,
        "owner_user_id": owner_id,
    }
