from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.models import ReservationChangeHistory
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.reservations.engine import ReservationEngine, reservation_out
from app.modules.reservations.schemas import (
    Actor,
    AvailabilityQuery,
    AvailabilityResult,
    CancelReservationIn,
    CreateReservationIn,
    ModifyReservationIn,
    OperationResult,
    ReservationOut,
    StatusChangeIn,
)
from app.modules.tenancy.service import default_location, get_location

router = APIRouter(prefix="/reservations", tags=["reservations"])

_HTTP_FOR_CODE = {
    "NOT_FOUND": 404,
    "FORBIDDEN": 403,
    "VERSION_CONFLICT": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "UNAVAILABLE": 409,
    "INVALID_TRANSITION": 409,
    "NO_SUITABLE_RESOURCE": 409,
}


def _actor(ctx: TenantContext) -> Actor:
    return Actor(
        type="user", id=ctx.actor_id, can_override=P.RESERVATIONS_OVERRIDE in ctx.permissions, ip=ctx.ip
    )


def _finish(ctx: TenantContext, res: OperationResult) -> OperationResult:
    """Commit successful operations; business failures are returned as structured 4xx bodies."""
    if res.ok:
        ctx.db.commit()
        return res
    ctx.db.rollback()
    raise HTTPException(_HTTP_FOR_CODE.get(res.code, 422), detail=res.model_dump(mode="json"))


@router.get("/availability", response_model=AvailabilityResult)
def availability(
    on_date: date,
    party_size: int = Query(ge=1, le=500),
    preferred_time: time | None = None,
    location_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_READ)),
) -> AvailabilityResult:
    loc = (
        get_location(ctx.db, ctx.business_id, location_id)
        if location_id
        else default_location(ctx.db, ctx.business_id)
    )
    return ReservationEngine(ctx.db, ctx.business_id).check_availability(
        AvailabilityQuery(
            location_id=loc.id, on_date=on_date, party_size=party_size, preferred_time=preferred_time
        )
    )


@router.post("", response_model=OperationResult, status_code=201)
def create(
    body: CreateReservationIn,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_WRITE)),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
) -> OperationResult:
    body.source = "dashboard" if body.source == "voice" else body.source  # voice is reserved for the agent
    return _finish(
        ctx, ReservationEngine(ctx.db, ctx.business_id).create_reservation(body, _actor(ctx), idempotency_key)
    )


@router.get("", response_model=list[ReservationOut])
def list_reservations(
    start: datetime | None = None,
    end: datetime | None = None,
    on_date: date | None = None,
    status: str | None = None,
    location_id: uuid.UUID | None = None,
    customer_id: uuid.UUID | None = None,
    limit: int = Query(default=500, le=2000),
    ctx: TenantContext = Depends(require(P.RESERVATIONS_READ)),
) -> list[ReservationOut]:
    if on_date:
        loc = (
            get_location(ctx.db, ctx.business_id, location_id)
            if location_id
            else default_location(ctx.db, ctx.business_id)
        )
        tz = ZoneInfo(loc.timezone)
        start = datetime.combine(on_date, time.min, tz)
        end = start + timedelta(days=1)
    rows = ReservationEngine(ctx.db, ctx.business_id).list_reservations(
        location_id=location_id, start=start, end=end, status=status, customer_id=customer_id, limit=limit
    )
    return [reservation_out(r) for r in rows]


class HistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    action: str
    actor_type: str
    actor_id: str | None
    changes: dict[str, Any]
    reason: str | None
    created_at: datetime


class ReservationDetail(BaseModel):
    reservation: ReservationOut
    history: list[HistoryOut]
    cancellation: dict[str, Any]


@router.get("/{reservation_id}", response_model=ReservationDetail)
def get_one(
    reservation_id: uuid.UUID, ctx: TenantContext = Depends(require(P.RESERVATIONS_READ))
) -> ReservationDetail:
    eng = ReservationEngine(ctx.db, ctx.business_id)
    r = eng.get_reservation(reservation_id)
    if r is None:
        raise HTTPException(404, "Reservation not found")
    hist = ctx.db.scalars(
        select(ReservationChangeHistory)
        .where(
            ReservationChangeHistory.business_id == ctx.business_id,
            ReservationChangeHistory.reservation_id == r.id,
        )
        .order_by(ReservationChangeHistory.created_at)
    )
    return ReservationDetail(
        reservation=reservation_out(r),
        history=[HistoryOut.model_validate(h) for h in hist],
        cancellation=eng.cancellation_assessment(r),
    )


@router.patch("/{reservation_id}", response_model=OperationResult)
def modify(
    reservation_id: uuid.UUID,
    body: ModifyReservationIn,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_WRITE)),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
) -> OperationResult:
    return _finish(
        ctx,
        ReservationEngine(ctx.db, ctx.business_id).modify_reservation(
            reservation_id, body, _actor(ctx), idempotency_key
        ),
    )


@router.post("/{reservation_id}/cancel", response_model=OperationResult)
def cancel(
    reservation_id: uuid.UUID,
    body: CancelReservationIn,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_WRITE)),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
) -> OperationResult:
    return _finish(
        ctx,
        ReservationEngine(ctx.db, ctx.business_id).cancel_reservation(
            reservation_id, body, _actor(ctx), idempotency_key
        ),
    )


@router.post("/{reservation_id}/status", response_model=OperationResult)
def set_status(
    reservation_id: uuid.UUID,
    body: StatusChangeIn,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_WRITE)),
) -> OperationResult:
    """Mark a guest as arrived (seated), finished (completed) or a no-show; `confirmed` undoes it."""
    return _finish(
        ctx,
        ReservationEngine(ctx.db, ctx.business_id).set_status(
            reservation_id, body.status, _actor(ctx), body.expected_version
        ),
    )
