"""SQLAlchemy models. Every tenant-owned table carries `business_id` and is protected by RLS."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, JSONB, TSVECTOR, UUID, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk


def _enum(e: type[enum.Enum], name: str) -> Enum:
    return Enum(e, name=name, values_callable=lambda x: [m.value for m in x], native_enum=False, length=32)


def tenant_fk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True)


# --------------------------------------------------------------------------- enums
class BusinessStatus(str, enum.Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DELETED = "deleted"


class MembershipStatus(str, enum.Enum):
    ACTIVE = "active"
    INVITED = "invited"
    DISABLED = "disabled"


class KnowledgeKind(str, enum.Enum):
    FAQ = "faq"
    SERVICE = "service"
    PRICING = "pricing"
    POLICY = "policy"
    GENERAL = "general"


class CallStatus(str, enum.Enum):
    RINGING = "ringing"
    IN_PROGRESS = "in_progress"
    TRANSFERRED = "transferred"
    COMPLETED = "completed"
    FAILED = "failed"


class CallDirection(str, enum.Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class Speaker(str, enum.Enum):
    CALLER = "caller"
    AGENT = "agent"
    STAFF = "staff"
    SYSTEM = "system"


class ReservationStatus(str, enum.Enum):
    CONFIRMED = "confirmed"
    SEATED = "seated"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"


ACTIVE_RESERVATION_STATUSES = (ReservationStatus.CONFIRMED.value, ReservationStatus.SEATED.value)


class ReservationSource(str, enum.Enum):
    VOICE = "voice"
    DASHBOARD = "dashboard"
    IMPORT = "import"
    API = "api"


class NotificationChannel(str, enum.Enum):
    WHATSAPP = "whatsapp"
    SMS = "sms"


class NotificationStatus(str, enum.Enum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    DELIVERED = "delivered"
    FAILED = "failed"


class DeliveryStatus(str, enum.Enum):
    ACCEPTED = "accepted"
    DELIVERED = "delivered"
    READ = "read"
    TRANSIENT_ERROR = "transient_error"
    PERMANENT_ERROR = "permanent_error"


class TaskStatus(str, enum.Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    CANCELLED = "cancelled"


class TaskType(str, enum.Enum):
    CALLBACK = "callback"
    ESCALATION = "escalation"
    REVIEW = "review"
    GENERAL = "general"


# --------------------------------------------------------------------------- identity & access
role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", UUID(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "permission_id",
        UUID(as_uuid=True),
        ForeignKey("permissions.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class Permission(UUIDPk, Timestamps, Base):
    __tablename__ = "permissions"
    code: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str] = mapped_column(String(255), default="")


class Role(UUIDPk, Timestamps, Base):
    """System roles have business_id NULL; tenant-defined custom roles are a future extension."""

    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("business_id", "name", postgresql_nulls_not_distinct=True),)
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(255), default="")
    permissions: Mapped[list[Permission]] = relationship(secondary=role_permissions, lazy="selectin")


class User(UUIDPk, Timestamps, Base):
    """Global login identity. Tenant access is granted only via BusinessUser memberships."""

    __tablename__ = "users"
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    full_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BusinessUser(UUIDPk, Timestamps, Base):
    __tablename__ = "business_users"
    __table_args__ = (UniqueConstraint("business_id", "user_id"),)
    business_id: Mapped[uuid.UUID] = tenant_fk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("roles.id", ondelete="RESTRICT")
    )
    status: Mapped[MembershipStatus] = mapped_column(
        _enum(MembershipStatus, "membership_status"), default=MembershipStatus.ACTIVE
    )
    user: Mapped[User] = relationship(lazy="joined")
    role: Mapped[Role] = relationship(lazy="joined")


# --------------------------------------------------------------------------- tenancy
class Business(UUIDPk, Timestamps, Base):
    __tablename__ = "businesses"
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    vertical: Mapped[str] = mapped_column(String(40), default="restaurant")  # restaurant, salon, clinic, ...
    status: Mapped[BusinessStatus] = mapped_column(
        _enum(BusinessStatus, "business_status"), default=BusinessStatus.ACTIVE
    )
    default_timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    preferred_language: Mapped[str] = mapped_column(String(8), default="en")


class BusinessLocation(UUIDPk, Timestamps, Base):
    __tablename__ = "business_locations"
    __table_args__ = (UniqueConstraint("id", "business_id"),)  # target for composite tenant FKs
    business_id: Mapped[uuid.UUID] = tenant_fk()
    name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(Text, default="")
    google_maps_url: Mapped[str | None] = mapped_column(String(500))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    # {"mon": [["11:00","15:00"],["18:00","23:00"]], ...}
    operating_hours: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    escalation_phone: Mapped[str | None] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class BusinessConfiguration(UUIDPk, Timestamps, Base):
    """One row per business; JSON sections are validated by Pydantic schemas in app.modules.tenancy.schemas."""

    __tablename__ = "business_configurations"
    business_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), unique=True
    )
    booking_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    cancellation_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    agent_settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    message_templates: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    retention_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    escalation_contacts: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    allow_model_training: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)


class PhoneNumber(UUIDPk, Timestamps, Base):
    __tablename__ = "phone_numbers"
    __table_args__ = (
        ForeignKeyConstraint(
            ["location_id", "business_id"], ["business_locations.id", "business_locations.business_id"]
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    location_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    e164: Mapped[str] = mapped_column(String(20), unique=True)
    provider: Mapped[str] = mapped_column(String(32), default="mock")
    provider_ref: Mapped[str | None] = mapped_column(String(128))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


# --------------------------------------------------------------------------- customers
class Customer(UUIDPk, Timestamps, Base):
    """Tenant-scoped customer identity + contact data (the only place caller PII lives)."""

    __tablename__ = "customers"
    __table_args__ = (UniqueConstraint("id", "business_id"), UniqueConstraint("business_id", "phone_e164"))
    business_id: Mapped[uuid.UUID] = tenant_fk()
    phone_e164: Mapped[str | None] = mapped_column(String(20))
    full_name: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(CITEXT)
    preferred_language: Mapped[str] = mapped_column(String(8), default="en")
    whatsapp_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    sms_opt_in: Mapped[bool] = mapped_column(Boolean, default=True)
    erased_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BusinessCustomer(UUIDPk, Timestamps, Base):
    """Per-location relationship & interaction history counters for a customer."""

    __tablename__ = "business_customers"
    __table_args__ = (
        UniqueConstraint("business_id", "customer_id", "location_id"),
        ForeignKeyConstraint(
            ["customer_id", "business_id"], ["customers.id", "customers.business_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["location_id", "business_id"], ["business_locations.id", "business_locations.business_id"]
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    location_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    total_reservations: Mapped[int] = mapped_column(Integer, default=0)
    total_cancellations: Mapped[int] = mapped_column(Integer, default=0)
    total_calls: Mapped[int] = mapped_column(Integer, default=0)
    last_interaction_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)


# --------------------------------------------------------------------------- knowledge
class BusinessKnowledge(UUIDPk, Timestamps, Base):
    __tablename__ = "business_knowledge"
    __table_args__ = (Index("ix_business_knowledge_search", "search_vector", postgresql_using="gin"),)
    business_id: Mapped[uuid.UUID] = tenant_fk()
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("business_locations.id")
    )
    kind: Mapped[KnowledgeKind] = mapped_column(
        _enum(KnowledgeKind, "knowledge_kind"), default=KnowledgeKind.FAQ
    )
    title: Mapped[str] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    is_published: Mapped[bool] = mapped_column(Boolean, default=True)
    search_vector: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(content, ''))", persisted=True
        ),
    )


# --------------------------------------------------------------------------- calls
class Call(UUIDPk, Timestamps, Base):
    __tablename__ = "calls"
    __table_args__ = (
        UniqueConstraint("id", "business_id"),
        UniqueConstraint("provider", "provider_call_id"),
        Index("ix_calls_business_started", "business_id", "started_at"),
        ForeignKeyConstraint(
            ["location_id", "business_id"], ["business_locations.id", "business_locations.business_id"]
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    location_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    phone_number_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("phone_numbers.id")
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    provider: Mapped[str] = mapped_column(String(32))
    provider_call_id: Mapped[str] = mapped_column(String(128))
    direction: Mapped[CallDirection] = mapped_column(
        _enum(CallDirection, "call_direction"), default=CallDirection.INBOUND
    )
    from_number: Mapped[str | None] = mapped_column(String(20))
    to_number: Mapped[str] = mapped_column(String(20))
    status: Mapped[CallStatus] = mapped_column(_enum(CallStatus, "call_status"), default=CallStatus.RINGING)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    recording_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    detected_intent: Mapped[str | None] = mapped_column(String(48))
    outcome: Mapped[str | None] = mapped_column(String(48))
    language: Mapped[str] = mapped_column(String(8), default="en")
    dialogue_state: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    actions: Mapped[list[Any]] = mapped_column(JSONB, default=list)


class CallRecording(UUIDPk, Timestamps, Base):
    __tablename__ = "call_recordings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["call_id", "business_id"], ["calls.id", "calls.business_id"], ondelete="CASCADE"
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    call_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    content_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    retain_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class CallTranscript(UUIDPk, Timestamps, Base):
    """One row per utterance; ordered by `sequence`."""

    __tablename__ = "call_transcripts"
    __table_args__ = (
        UniqueConstraint("call_id", "sequence"),
        ForeignKeyConstraint(
            ["call_id", "business_id"], ["calls.id", "calls.business_id"], ondelete="CASCADE"
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    call_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    speaker: Mapped[Speaker] = mapped_column(_enum(Speaker, "speaker"))
    text: Mapped[str] = mapped_column(Text)
    interrupted: Mapped[bool] = mapped_column(Boolean, default=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class CallSummary(UUIDPk, Timestamps, Base):
    __tablename__ = "call_summaries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["call_id", "business_id"], ["calls.id", "calls.business_id"], ondelete="CASCADE"
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    call_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    summary: Mapped[str] = mapped_column(Text)
    intent: Mapped[str | None] = mapped_column(String(48))
    outcome: Mapped[str | None] = mapped_column(String(48))
    actions_performed: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    follow_up_required: Mapped[bool] = mapped_column(Boolean, default=False)
    generated_by: Mapped[str] = mapped_column(String(32), default="deterministic")


# --------------------------------------------------------------------------- reservations
class ReservationResource(UUIDPk, Timestamps, Base):
    """A bookable unit: table, chair, service bay, room, practitioner..."""

    __tablename__ = "reservation_resources"
    __table_args__ = (
        UniqueConstraint("id", "business_id"),
        UniqueConstraint("location_id", "name"),
        CheckConstraint("min_capacity >= 1 AND max_capacity >= min_capacity", name="capacity_range"),
        ForeignKeyConstraint(
            ["location_id", "business_id"], ["business_locations.id", "business_locations.business_id"]
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    location_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    name: Mapped[str] = mapped_column(String(100))
    resource_type: Mapped[str] = mapped_column(String(40), default="table")
    min_capacity: Mapped[int] = mapped_column(Integer, default=1)
    max_capacity: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class AvailabilitySlot(UUIDPk, Timestamps, Base):
    """Date-specific availability override: closures, special hours, capacity changes."""

    __tablename__ = "availability_slots"
    __table_args__ = (
        UniqueConstraint("location_id", "on_date"),
        CheckConstraint(
            "is_closed OR (opens_at IS NOT NULL AND closes_at IS NOT NULL AND closes_at > opens_at)",
            name="hours_valid",
        ),
        ForeignKeyConstraint(
            ["location_id", "business_id"], ["business_locations.id", "business_locations.business_id"]
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    location_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    on_date: Mapped[date] = mapped_column(Date)
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False)
    opens_at: Mapped[time | None] = mapped_column(Time)
    closes_at: Mapped[time | None] = mapped_column(Time)
    capacity_override: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(255), default="")


class Reservation(UUIDPk, Timestamps, Base):
    __tablename__ = "reservations"
    __table_args__ = (
        UniqueConstraint("business_id", "confirmation_code"),
        CheckConstraint("party_size >= 1", name="party_size_positive"),
        CheckConstraint("ends_at > starts_at", name="time_order"),
        Index("ix_reservations_location_start", "location_id", "starts_at"),
        ForeignKeyConstraint(
            ["location_id", "business_id"], ["business_locations.id", "business_locations.business_id"]
        ),
        ForeignKeyConstraint(["customer_id", "business_id"], ["customers.id", "customers.business_id"]),
        ForeignKeyConstraint(
            ["resource_id", "business_id"], ["reservation_resources.id", "reservation_resources.business_id"]
        ),
        # Database-level double-booking guard: an active reservation cannot overlap another on the same resource.
        ExcludeConstraint(
            ("resource_id", "="),
            (text("tstzrange(starts_at, ends_at, '[)')"), "&&"),
            name="ex_reservations_no_overlap",
            using="gist",
            where=text("status IN ('confirmed', 'seated') AND resource_id IS NOT NULL"),
        ),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    location_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    resource_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL")
    )
    confirmation_code: Mapped[str] = mapped_column(String(12))
    party_size: Mapped[int] = mapped_column(Integer)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[ReservationStatus] = mapped_column(
        _enum(ReservationStatus, "reservation_status"), default=ReservationStatus.CONFIRMED
    )
    source: Mapped[ReservationSource] = mapped_column(_enum(ReservationSource, "reservation_source"))
    special_requests: Mapped[str] = mapped_column(Text, default="")
    is_override: Mapped[bool] = mapped_column(Boolean, default=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(String(255))
    late_cancellation: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"))
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1)

    customer: Mapped[Customer] = relationship(
        lazy="joined", foreign_keys=[customer_id], primaryjoin="Reservation.customer_id == Customer.id"
    )
    resource: Mapped[ReservationResource | None] = relationship(
        lazy="joined",
        foreign_keys=[resource_id],
        primaryjoin="Reservation.resource_id == ReservationResource.id",
    )
    location: Mapped[BusinessLocation] = relationship(
        lazy="joined",
        foreign_keys=[location_id],
        primaryjoin="Reservation.location_id == BusinessLocation.id",
        viewonly=True,
    )


class ReservationChangeHistory(UUIDPk, Timestamps, Base):
    __tablename__ = "reservation_change_history"
    __table_args__ = (ForeignKeyConstraint(["reservation_id"], ["reservations.id"], ondelete="CASCADE"),)
    business_id: Mapped[uuid.UUID] = tenant_fk()
    reservation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    action: Mapped[str] = mapped_column(String(32))  # created, modified, cancelled, status_changed, override
    actor_type: Mapped[str] = mapped_column(String(16))  # user, agent, system, import
    actor_id: Mapped[str | None] = mapped_column(String(64))
    changes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    reason: Mapped[str | None] = mapped_column(String(255))


class VerificationCode(UUIDPk, Timestamps, Base):
    """One-time code sent by SMS to the phone number on file, so a caller can prove they own a
    booking without its confirmation code. Only a hash of the code is stored."""

    __tablename__ = "verification_codes"
    __table_args__ = (
        Index("ix_verification_codes_phone_created", "business_id", "phone_e164", "created_at"),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("calls.id", ondelete="CASCADE")
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE")
    )
    phone_e164: Mapped[str] = mapped_column(String(20))
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IdempotencyRecord(UUIDPk, Timestamps, Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("business_id", "operation", "key"),)
    business_id: Mapped[uuid.UUID] = tenant_fk()
    operation: Mapped[str] = mapped_column(String(48))
    key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)


# --------------------------------------------------------------------------- notifications
class Notification(UUIDPk, Timestamps, Base):
    """Transactional outbox row. Written in the same transaction as the business change."""

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("business_id", "dedupe_key"),
        Index("ix_notifications_dispatch", "status", "next_attempt_at"),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    reservation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reservations.id", ondelete="SET NULL")
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    channel: Mapped[NotificationChannel] = mapped_column(_enum(NotificationChannel, "notification_channel"))
    template_key: Mapped[str] = mapped_column(String(64))
    recipient: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[NotificationStatus] = mapped_column(
        _enum(NotificationStatus, "notification_status"), default=NotificationStatus.PENDING
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationDelivery(UUIDPk, Timestamps, Base):
    __tablename__ = "notification_deliveries"
    business_id: Mapped[uuid.UUID] = tenant_fk()
    notification_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifications.id", ondelete="CASCADE"), index=True
    )
    attempt: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(32))
    provider_message_id: Mapped[str | None] = mapped_column(String(128), index=True)
    status: Mapped[DeliveryStatus] = mapped_column(_enum(DeliveryStatus, "delivery_status"))
    error: Mapped[str | None] = mapped_column(Text)


# --------------------------------------------------------------------------- operations
class FollowUpTask(UUIDPk, Timestamps, Base):
    __tablename__ = "follow_up_tasks"
    __table_args__ = (Index("ix_follow_up_tasks_open", "business_id", "status", "due_at"),)
    business_id: Mapped[uuid.UUID] = tenant_fk()
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("business_locations.id")
    )
    call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL")
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    reservation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reservations.id", ondelete="SET NULL")
    )
    task_type: Mapped[TaskType] = mapped_column(_enum(TaskType, "task_type"))
    status: Mapped[TaskStatus] = mapped_column(_enum(TaskStatus, "task_status"), default=TaskStatus.OPEN)
    title: Mapped[str] = mapped_column(String(300))
    details: Mapped[str] = mapped_column(Text, default="")
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    priority: Mapped[int] = mapped_column(Integer, default=2)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assigned_to_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(UUIDPk, Base):
    """Append-only: the app DB role has INSERT/SELECT only (see migration)."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_business_created", "business_id", "created_at"),)
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="SET NULL")
    )
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    entity_type: Mapped[str] = mapped_column(String(48))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(64))
    ip_address: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsageRecord(UUIDPk, Base):
    __tablename__ = "usage_records"
    __table_args__ = (
        UniqueConstraint("business_id", "metric", "reference"),
        Index("ix_usage_records_business_metric", "business_id", "metric", "occurred_at"),
    )
    business_id: Mapped[uuid.UUID] = tenant_fk()
    metric: Mapped[str] = mapped_column(String(48))  # call_seconds, agent_turns, messages_sent, nlu_requests
    quantity: Mapped[float] = mapped_column(Numeric(14, 3))
    reference: Mapped[str] = mapped_column(String(128))  # makes metering idempotent
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


TENANT_TABLES = [
    "verification_codes",
    "business_users",
    "business_locations",
    "business_configurations",
    "phone_numbers",
    "customers",
    "business_customers",
    "business_knowledge",
    "calls",
    "call_recordings",
    "call_transcripts",
    "call_summaries",
    "reservation_resources",
    "availability_slots",
    "reservations",
    "reservation_change_history",
    "idempotency_records",
    "notifications",
    "notification_deliveries",
    "follow_up_tasks",
    "usage_records",
]
