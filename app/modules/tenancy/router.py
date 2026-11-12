from __future__ import annotations

import uuid
from datetime import date, time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.db.session import system_session
from app.models import (
    AvailabilitySlot,
    Business,
    BusinessConfiguration,
    BusinessLocation,
    BusinessUser,
    MembershipStatus,
    PhoneNumber,
    ReservationResource,
    User,
)
from app.modules.admin.service import add_member, get_or_create_user
from app.modules.audit.service import record_audit
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import SYSTEM_ROLES, P
from app.modules.tenancy.schemas import (
    DEFAULT_TEMPLATES,
    ConfigurationOut,
    ConfigurationPatch,
    LocationIn,
    LocationOut,
    OperatingHours,
)
from app.modules.tenancy.service import get_location

router = APIRouter(tags=["business"])


class BusinessOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    slug: str
    vertical: str
    default_timezone: str
    preferred_language: str


@router.get("/business", response_model=BusinessOut)
def get_business(ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> Business:
    b = ctx.db.get(Business, ctx.business_id)
    assert b is not None
    return b


@router.get("/business/config", response_model=ConfigurationOut)
def get_config(ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> ConfigurationOut:
    cfg = ctx.db.scalar(
        select(BusinessConfiguration).where(BusinessConfiguration.business_id == ctx.business_id)
    )
    assert cfg is not None
    return _config_out(cfg)


def _config_out(cfg: BusinessConfiguration) -> ConfigurationOut:
    out = ConfigurationOut.model_validate(cfg)
    out.message_templates = {**DEFAULT_TEMPLATES, **(cfg.message_templates or {})}
    return out


@router.patch("/business/config", response_model=ConfigurationOut)
def patch_config(
    body: ConfigurationPatch, ctx: TenantContext = Depends(require(P.CONFIG_WRITE))
) -> ConfigurationOut:
    cfg = ctx.db.scalar(
        select(BusinessConfiguration)
        .where(BusinessConfiguration.business_id == ctx.business_id)
        .with_for_update()
    )
    assert cfg is not None
    if body.expected_version is not None and body.expected_version != cfg.version:
        raise HTTPException(409, "Configuration changed by someone else; reload and retry")
    changed = []
    for field in ("booking_policy", "cancellation_policy", "agent_settings", "retention_policy"):
        val = getattr(body, field)
        if val is not None:
            setattr(cfg, field, val.model_dump())
            changed.append(field)
    if body.escalation_contacts is not None:
        cfg.escalation_contacts = [c.model_dump() for c in body.escalation_contacts]
        changed.append("escalation_contacts")
    for field in ("message_templates", "allow_model_training"):
        val = getattr(body, field)
        if val is not None:
            setattr(cfg, field, val)
            changed.append(field)
    cfg.version += 1
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="config.updated",
        entity_type="business_configuration",
        entity_id=cfg.id,
        details={"fields": changed},
        ip=ctx.ip,
    )
    ctx.db.commit()
    return _config_out(cfg)


@router.get("/locations", response_model=list[LocationOut])
def list_locations(ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> list[BusinessLocation]:
    return list(
        ctx.db.scalars(
            select(BusinessLocation)
            .where(BusinessLocation.business_id == ctx.business_id)
            .order_by(BusinessLocation.created_at)
        )
    )


@router.put("/locations/{location_id}", response_model=LocationOut)
def update_location(
    location_id: uuid.UUID, body: LocationIn, ctx: TenantContext = Depends(require(P.CONFIG_WRITE))
) -> BusinessLocation:
    loc = get_location(ctx.db, ctx.business_id, location_id)
    before = {"operating_hours": loc.operating_hours, "address": loc.address}
    for k, v in body.model_dump().items():
        setattr(loc, k, v)
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="location.updated",
        entity_type="location",
        entity_id=loc.id,
        details={"before": before},
        ip=ctx.ip,
    )
    ctx.db.commit()
    return loc


@router.put("/locations/{location_id}/hours", response_model=LocationOut)
def set_hours(
    location_id: uuid.UUID, body: OperatingHours, ctx: TenantContext = Depends(require(P.CONFIG_WRITE))
) -> BusinessLocation:
    loc = get_location(ctx.db, ctx.business_id, location_id)
    before = loc.operating_hours
    loc.operating_hours = body.hours
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="location.hours_updated",
        entity_type="location",
        entity_id=loc.id,
        details={"before": before, "after": body.hours},
        ip=ctx.ip,
    )
    ctx.db.commit()
    return loc


class ResourceIn(BaseModel):
    location_id: uuid.UUID
    name: str = Field(min_length=1, max_length=100)
    resource_type: str = "table"
    min_capacity: int = Field(default=1, ge=1)
    max_capacity: int = Field(ge=1)
    is_active: bool = True


class ResourceOut(ResourceIn):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID


@router.get("/resources", response_model=list[ResourceOut])
def list_resources(ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> list[ReservationResource]:
    return list(
        ctx.db.scalars(
            select(ReservationResource)
            .where(ReservationResource.business_id == ctx.business_id)
            .order_by(ReservationResource.name)
        )
    )


@router.post("/resources", response_model=ResourceOut, status_code=201)
def create_resource(
    body: ResourceIn, ctx: TenantContext = Depends(require(P.CONFIG_WRITE))
) -> ReservationResource:
    get_location(ctx.db, ctx.business_id, body.location_id)
    if body.max_capacity < body.min_capacity:
        raise HTTPException(422, "max_capacity must be >= min_capacity")
    r = ReservationResource(business_id=ctx.business_id, **body.model_dump())
    ctx.db.add(r)
    ctx.db.flush()
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="resource.created",
        entity_type="resource",
        entity_id=r.id,
        ip=ctx.ip,
    )
    ctx.db.commit()
    return r


class OverrideIn(BaseModel):
    location_id: uuid.UUID
    on_date: date
    is_closed: bool = False
    opens_at: time | None = None
    closes_at: time | None = None
    capacity_override: int | None = Field(default=None, ge=0)
    reason: str = ""


class OverrideOut(OverrideIn):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID


@router.get("/availability-overrides", response_model=list[OverrideOut])
def list_overrides(ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> list[AvailabilitySlot]:
    return list(
        ctx.db.scalars(
            select(AvailabilitySlot)
            .where(AvailabilitySlot.business_id == ctx.business_id)
            .order_by(AvailabilitySlot.on_date)
        )
    )


@router.put("/availability-overrides", response_model=OverrideOut)
def upsert_override(
    body: OverrideIn, ctx: TenantContext = Depends(require(P.CONFIG_WRITE))
) -> AvailabilitySlot:
    get_location(ctx.db, ctx.business_id, body.location_id)
    if not body.is_closed and not (body.opens_at and body.closes_at and body.closes_at > body.opens_at):
        raise HTTPException(422, "Provide opens_at < closes_at, or is_closed=true")
    row = ctx.db.scalar(
        select(AvailabilitySlot).where(
            AvailabilitySlot.business_id == ctx.business_id,
            AvailabilitySlot.location_id == body.location_id,
            AvailabilitySlot.on_date == body.on_date,
        )
    )
    if row is None:
        row = AvailabilitySlot(business_id=ctx.business_id, **body.model_dump())
        ctx.db.add(row)
    else:
        for k, v in body.model_dump().items():
            setattr(row, k, v)
    ctx.db.flush()
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="availability.override",
        entity_type="availability_slot",
        entity_id=row.id,
        details=body.model_dump(mode="json"),
        ip=ctx.ip,
    )
    ctx.db.commit()
    return row


class PhoneOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    e164: str
    location_id: uuid.UUID
    provider: str
    is_active: bool


@router.get("/phone-numbers", response_model=list[PhoneOut])
def list_numbers(ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> list[PhoneNumber]:
    return list(ctx.db.scalars(select(PhoneNumber).where(PhoneNumber.business_id == ctx.business_id)))


# ------------------------------------------------------------------ team management
class MemberOut(BaseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    role: str
    status: str
    # True when the email already had an account: it was linked as-is and the temporary password
    # in the request was NOT applied (the person keeps their existing password).
    existing_account: bool = False


class MemberIn(BaseModel):
    email: str
    full_name: str
    role: str
    temporary_password: str = Field(min_length=10)


@router.get("/team", response_model=list[MemberOut])
def list_team(ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> list[MemberOut]:
    rows = ctx.db.scalars(select(BusinessUser).where(BusinessUser.business_id == ctx.business_id)).unique()
    return [
        MemberOut(
            membership_id=m.id,
            user_id=m.user_id,
            email=m.user.email,
            full_name=m.user.full_name,
            role=m.role.name,
            status=m.status.value,
        )
        for m in rows
    ]


@router.post("/team", response_model=MemberOut, status_code=201)
def add_team_member(body: MemberIn, ctx: TenantContext = Depends(require(P.TEAM_MANAGE))) -> MemberOut:
    if body.role not in SYSTEM_ROLES:
        raise HTTPException(422, f"role must be one of {sorted(SYSTEM_ROLES)}")
    # Users are global identities; creating/looking one up by email is a system operation.
    with system_session() as sdb:
        already = sdb.scalar(select(User.id).where(User.email == body.email)) is not None
        user = get_or_create_user(sdb, body.email, body.full_name, body.temporary_password)
        sdb.commit()
        user_id, email, full_name = user.id, user.email, user.full_name
    existing = ctx.db.scalar(
        select(BusinessUser).where(
            BusinessUser.business_id == ctx.business_id, BusinessUser.user_id == user_id
        )
    )
    if existing:
        raise HTTPException(409, "User is already a member")
    m = add_member(ctx.db, ctx.business_id, user_id, body.role)
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="team.member_added",
        entity_type="business_user",
        entity_id=m.id,
        details={"role": body.role, "existing_account": already},
        ip=ctx.ip,
    )
    ctx.db.commit()
    return MemberOut(
        membership_id=m.id,
        user_id=user_id,
        email=email,
        full_name=full_name,
        role=body.role,
        status=MembershipStatus.ACTIVE.value,
        existing_account=already,
    )


@router.post("/team/{membership_id}/disable", response_model=MemberOut)
def disable_member(
    membership_id: uuid.UUID, ctx: TenantContext = Depends(require(P.TEAM_MANAGE))
) -> MemberOut:
    m = ctx.db.scalar(
        select(BusinessUser).where(
            BusinessUser.id == membership_id, BusinessUser.business_id == ctx.business_id
        )
    )
    if m is None:
        raise HTTPException(404, "Not found")
    if m.user_id == ctx.principal.user_id:
        raise HTTPException(400, "You cannot disable yourself")
    m.status = MembershipStatus.DISABLED
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="team.member_disabled",
        entity_type="business_user",
        entity_id=m.id,
        ip=ctx.ip,
    )
    ctx.db.commit()
    return MemberOut(
        membership_id=m.id,
        user_id=m.user_id,
        email=m.user.email,
        full_name=m.user.full_name,
        role=m.role.name,
        status=m.status.value,
    )
