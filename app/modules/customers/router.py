from __future__ import annotations

import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import or_, select, update

from app.core.phone import mask_phone
from app.models import (
    Business,
    BusinessCustomer,
    Call,
    CallRecording,
    CallTranscript,
    Customer,
    Notification,
    NotificationStatus,
    Reservation,
)
from app.modules.audit.service import record_audit
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.recordings.storage import get_storage
from app.modules.reservations.engine import reservation_out
from app.modules.reservations.schemas import ReservationOut

router = APIRouter(prefix="/customers", tags=["customers"])


class CustomerOut(BaseModel):
    id: uuid.UUID
    full_name: str | None
    phone: str | None
    phone_masked: str
    email: str | None
    whatsapp_opt_in: bool
    total_reservations: int
    total_cancellations: int
    total_calls: int
    last_interaction_at: datetime | None
    erased: bool


def _business_tz(ctx: TenantContext) -> ZoneInfo:
    b = ctx.db.get(Business, ctx.business_id)
    return ZoneInfo(b.default_timezone if b else "UTC")


def _out(c: Customer, rel: list[BusinessCustomer], reveal: bool, tz: ZoneInfo | None = None) -> CustomerOut:
    last = max((r.last_interaction_at for r in rel if r.last_interaction_at), default=None)
    return CustomerOut(
        id=c.id,
        full_name=c.full_name,
        phone=c.phone_e164 if reveal else None,
        phone_masked=mask_phone(c.phone_e164),
        email=c.email if reveal else None,
        whatsapp_opt_in=c.whatsapp_opt_in,
        total_reservations=sum(r.total_reservations for r in rel),
        total_cancellations=sum(r.total_cancellations for r in rel),
        total_calls=sum(r.total_calls for r in rel),
        last_interaction_at=last.astimezone(tz) if (last and tz) else last,
        erased=c.erased_at is not None,
    )


@router.get("", response_model=list[CustomerOut])
def list_customers(
    q: str | None = None,
    limit: int = Query(default=200, le=1000),
    ctx: TenantContext = Depends(require(P.CUSTOMERS_READ)),
) -> list[CustomerOut]:
    stmt = select(Customer).where(Customer.business_id == ctx.business_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Customer.full_name.ilike(like), Customer.phone_e164.ilike(like)))
    customers = list(ctx.db.scalars(stmt.order_by(Customer.updated_at.desc()).limit(limit)))
    rels: dict[uuid.UUID, list[BusinessCustomer]] = {}
    if customers:
        for r in ctx.db.scalars(
            select(BusinessCustomer).where(
                BusinessCustomer.business_id == ctx.business_id,
                BusinessCustomer.customer_id.in_([c.id for c in customers]),
            )
        ):
            rels.setdefault(r.customer_id, []).append(r)
    reveal = P.CUSTOMERS_WRITE in ctx.permissions
    return [_out(c, rels.get(c.id, []), reveal, _business_tz(ctx)) for c in customers]


class InteractionOut(BaseModel):
    customer: CustomerOut
    reservations: list[ReservationOut]
    calls: list[dict]


@router.get("/{customer_id}", response_model=InteractionOut)
def customer_history(
    customer_id: uuid.UUID, ctx: TenantContext = Depends(require(P.CUSTOMERS_READ))
) -> InteractionOut:
    c = ctx.db.scalar(
        select(Customer).where(Customer.id == customer_id, Customer.business_id == ctx.business_id)
    )
    if c is None:
        raise HTTPException(404, "Not found")
    rel = list(
        ctx.db.scalars(
            select(BusinessCustomer).where(
                BusinessCustomer.business_id == ctx.business_id, BusinessCustomer.customer_id == c.id
            )
        )
    )
    res = ctx.db.scalars(
        select(Reservation)
        .where(Reservation.business_id == ctx.business_id, Reservation.customer_id == c.id)
        .order_by(Reservation.starts_at.desc())
        .limit(100)
    ).unique()
    calls = ctx.db.scalars(
        select(Call)
        .where(Call.business_id == ctx.business_id, Call.customer_id == c.id)
        .order_by(Call.started_at.desc())
        .limit(100)
    )
    return InteractionOut(
        customer=_out(c, rel, P.CUSTOMERS_WRITE in ctx.permissions, _business_tz(ctx)),
        reservations=[reservation_out(r) for r in res],
        calls=[
            {
                "id": str(x.id),
                "started_at": x.started_at.astimezone(_business_tz(ctx)).isoformat(),
                "outcome": x.outcome,
                "intent": x.detected_intent,
                "duration_seconds": x.duration_seconds,
            }
            for x in calls
        ],
    )


@router.post("/{customer_id}/erase", status_code=200)
def erase_customer(customer_id: uuid.UUID, ctx: TenantContext = Depends(require(P.CUSTOMERS_ERASE))) -> dict:
    """Data-deletion workflow: removes PII, call recordings and transcript text for this customer, while
    keeping de-identified reservation/call rows for the business's accounting and analytics."""
    c = ctx.db.scalar(
        select(Customer)
        .where(Customer.id == customer_id, Customer.business_id == ctx.business_id)
        .with_for_update()
    )
    if c is None:
        raise HTTPException(404, "Not found")
    call_ids = list(
        ctx.db.scalars(select(Call.id).where(Call.business_id == ctx.business_id, Call.customer_id == c.id))
    )
    storage = get_storage()
    recordings = list(
        ctx.db.scalars(
            select(CallRecording).where(
                CallRecording.business_id == ctx.business_id, CallRecording.call_id.in_(call_ids)
            )
        )
    )
    for rec in recordings:
        storage.delete(rec.storage_key)
        ctx.db.delete(rec)
    ctx.db.execute(
        update(CallTranscript)
        .where(CallTranscript.business_id == ctx.business_id, CallTranscript.call_id.in_(call_ids))
        .values(text="[redacted: customer data erased]", meta={})
    )
    ctx.db.execute(
        update(Call)
        .where(Call.business_id == ctx.business_id, Call.id.in_(call_ids))
        .values(from_number=None, dialogue_state={})
    )
    # Undelivered messages are cancelled first, then every message is scrubbed of contact data.
    ctx.db.execute(
        update(Notification)
        .where(
            Notification.business_id == ctx.business_id,
            Notification.customer_id == c.id,
            Notification.status.in_([NotificationStatus.PENDING, NotificationStatus.SENDING]),
        )
        .values(
            status=NotificationStatus.FAILED, last_error="cancelled: customer data erased", locked_until=None
        )
    )
    ctx.db.execute(
        update(Notification)
        .where(Notification.business_id == ctx.business_id, Notification.customer_id == c.id)
        .values(recipient="[erased]", payload={})
    )
    ctx.db.execute(
        update(Reservation)
        .where(Reservation.business_id == ctx.business_id, Reservation.customer_id == c.id)
        .values(special_requests="")
    )
    c.full_name, c.phone_e164, c.email = "Erased customer", None, None
    c.whatsapp_opt_in = c.sms_opt_in = False
    c.erased_at = datetime.now(UTC)
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="customer.erased",
        entity_type="customer",
        entity_id=c.id,
        details={"calls": len(call_ids), "recordings_deleted": len(recordings)},
        ip=ctx.ip,
    )
    ctx.db.commit()
    return {"erased": True, "calls_redacted": len(call_ids), "recordings_deleted": len(recordings)}
