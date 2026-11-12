from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ErrorCode:
    OK = "OK"
    INVALID_PARTY_SIZE = "INVALID_PARTY_SIZE"
    INVALID_DATE = "INVALID_DATE"
    OUTSIDE_HOURS = "OUTSIDE_HOURS"
    CLOSED = "CLOSED"
    TOO_SOON = "TOO_SOON"
    TOO_FAR_AHEAD = "TOO_FAR_AHEAD"
    UNAVAILABLE = "UNAVAILABLE"
    NOT_FOUND = "NOT_FOUND"
    NOT_ACTIVE = "NOT_ACTIVE"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    PAST_CUTOFF = "PAST_CUTOFF"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    FORBIDDEN = "FORBIDDEN"
    NO_CHANGES = "NO_CHANGES"
    INVALID_TRANSITION = "INVALID_TRANSITION"
    NO_SUITABLE_RESOURCE = "NO_SUITABLE_RESOURCE"


class Actor(BaseModel):
    """Who performs an operation. Agents never carry staff privileges."""

    type: Literal["user", "agent", "system", "import"]
    id: str | None = None
    can_override: bool = False
    ip: str | None = None


class SlotOut(BaseModel):
    starts_at: datetime
    ends_at: datetime
    available: bool
    remaining_capacity: int | None = None


class AvailabilityQuery(BaseModel):
    location_id: uuid.UUID
    on_date: date
    party_size: int = Field(ge=1, le=500)
    preferred_time: time | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=24 * 60)
    exclude_reservation_id: uuid.UUID | None = None


class AvailabilityResult(BaseModel):
    ok: bool
    code: str
    message: str
    on_date: date
    party_size: int
    requested: SlotOut | None = None
    slots: list[SlotOut] = []
    alternatives: list[SlotOut] = []


class CustomerIn(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    phone: str = Field(min_length=6, max_length=24)
    email: str | None = None
    whatsapp_opt_in: bool = False


class CreateReservationIn(BaseModel):
    location_id: uuid.UUID
    starts_at: datetime  # timezone-aware, or naive in the location's timezone
    party_size: int = Field(ge=1, le=500)
    customer: CustomerIn
    special_requests: str = Field(default="", max_length=1000)
    duration_minutes: int | None = Field(default=None, ge=5, le=24 * 60)
    override_capacity: bool = False
    source: Literal["voice", "dashboard", "import", "api"] = "dashboard"
    call_id: uuid.UUID | None = None


class ModifyReservationIn(BaseModel):
    starts_at: datetime | None = None
    party_size: int | None = Field(default=None, ge=1, le=500)
    special_requests: str | None = Field(default=None, max_length=1000)
    expected_version: int | None = None
    override_capacity: bool = False
    reason: str | None = Field(default=None, max_length=255)


class CancelReservationIn(BaseModel):
    reason: str | None = Field(default=None, max_length=255)
    expected_version: int | None = None


class StatusChangeIn(BaseModel):
    status: Literal["seated", "completed", "no_show", "confirmed"]
    expected_version: int | None = None


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    location_id: uuid.UUID
    customer_id: uuid.UUID
    customer_name: str | None = None
    customer_phone_masked: str | None = None
    timezone: str | None = None  # IANA zone of the location; all datetimes are in this zone
    resource_id: uuid.UUID | None
    resource_name: str | None = None
    confirmation_code: str
    party_size: int
    starts_at: datetime
    ends_at: datetime
    status: str
    source: str
    special_requests: str
    is_override: bool
    late_cancellation: bool
    cancelled_at: datetime | None
    version: int


class OperationResult(BaseModel):
    """Structured result returned by every state-changing engine operation."""

    ok: bool
    code: str
    message: str
    reservation: ReservationOut | None = None
    alternatives: list[SlotOut] = []
    details: dict[str, Any] = {}
    idempotent_replay: bool = False
