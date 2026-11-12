"""Validated, versionable business configuration. Nothing here is restaurant-specific:
verticals differ only by values (durations, resource types, vocabulary)."""

from __future__ import annotations

import re
import uuid
from itertools import pairwise
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class BookingPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capacity_mode: Literal["resources", "pooled"] = "resources"
    pooled_capacity: int = Field(default=40, ge=1)  # concurrent party members per location (pooled mode)
    slot_interval_minutes: int = Field(default=30, ge=5, le=240)
    default_duration_minutes: int = Field(default=90, ge=5, le=24 * 60)
    min_party_size: int = Field(default=1, ge=1)
    max_party_size: int = Field(default=10, ge=1)
    max_advance_days: int = Field(default=60, ge=0, le=365)
    min_lead_time_minutes: int = Field(default=30, ge=0)
    modification_cutoff_minutes: int = Field(default=60, ge=0)
    max_alternatives: int = Field(default=3, ge=0, le=10)
    resource_label: str = "table"  # "chair", "bay", "room", "slot"...
    booking_noun: str = "reservation"  # "appointment", "booking"...


class CancellationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    free_cancellation_hours: float = Field(default=2, ge=0)
    late_cancellation_fee: str | None = "a late cancellation fee may apply"
    allow_cancellation_after_start: bool = False
    policy_text: str = "Reservations can be cancelled free of charge up to 2 hours before the booking time."


class AgentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    greeting: str = "Thank you for calling {business_name}."
    ai_disclosure: str = "I'm an AI assistant and I can help with reservations and questions."
    recording_notice: str = "This call may be recorded for quality and training of our staff."
    record_calls: bool = False
    language: str = "en"
    supported_languages: list[str] = Field(default_factory=lambda: ["en"])
    voice: str = "en-IN-standard-female"
    speaking_rate: float = Field(default=1.0, ge=0.5, le=2.0)
    max_verification_attempts: int = Field(default=3, ge=1, le=5)
    escalate_after_misunderstandings: int = Field(default=2, ge=1, le=5)
    notification_channel: Literal["whatsapp", "sms"] = "whatsapp"
    # Language understanding for this business: deterministic rules, Claude, or rules first with
    # Claude only when the rules can't tell what the caller wants. None = platform default.
    nlu_mode: Literal["rule_based", "anthropic", "hybrid"] | None = None
    # Guest reminders ("reply C to cancel"), sent this many hours before the booking.
    reminders_enabled: bool = True
    reminder_hours_before: int = Field(default=4, ge=1, le=72)
    # Staff alerts: urgent tasks go out immediately; a digest of open tasks once a day.
    alert_channel: Literal["sms", "whatsapp"] = "sms"
    daily_digest_hour: int | None = Field(default=10, ge=0, le=23)
    # One-time SMS codes let callers without their confirmation code verify a booking.
    sms_verification_enabled: bool = True


class RetentionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recording_days: int = Field(default=30, ge=1, le=3650)
    transcript_days: int = Field(default=180, ge=1, le=3650)


DEFAULT_TEMPLATES: dict[str, str] = {
    "reservation_created": (
        "Hi $customer_name, your $booking_noun at $business_name for $party_size on $when is confirmed. "
        "Confirmation code: $confirmation_code."
    ),
    "reservation_modified": (
        "Hi $customer_name, your $booking_noun at $business_name has been updated to $party_size on $when. "
        "Confirmation code: $confirmation_code."
    ),
    "reservation_cancelled": (
        "Hi $customer_name, your $booking_noun at $business_name on $when has been cancelled."
    ),
    "reservation_reminder": (
        "Reminder: your $booking_noun at $business_name for $party_size is $when. "
        "Reply C to cancel. To make a change, call us."
    ),
    "verification_code": (
        "$code is your $business_name verification code. It expires in 10 minutes. "
        "Never share it with anyone except our receptionist on your call."
    ),
    "staff_alert": "[$business_name] URGENT: $title. $details",
    "staff_digest": "[$business_name] $count follow-up task(s) waiting: $items",
}

# Templates that carry secrets: their payload is wiped once the message has been handed over.
SENSITIVE_TEMPLATES = {"verification_code"}


def validate_operating_hours(hours: dict[str, Any]) -> dict[str, list[list[str]]]:
    out: dict[str, list[list[str]]] = {}
    for day, windows in hours.items():
        if day not in WEEKDAYS:
            raise ValueError(f"unknown weekday '{day}'")
        clean: list[list[str]] = []
        for w in windows or []:
            if len(w) != 2 or not all(isinstance(x, str) and _HHMM.match(x) for x in w):
                raise ValueError(f"invalid window {w!r} for {day}; expected ['HH:MM','HH:MM']")
            if w[1] <= w[0]:
                raise ValueError(
                    f"window {w!r} for {day} must close after it opens (overnight not supported)"
                )
            clean.append([w[0], w[1]])
        clean.sort()
        for a, b in pairwise(clean):
            if b[0] < a[1]:
                raise ValueError(f"overlapping windows on {day}")
        out[day] = clean
    return out


class OperatingHours(BaseModel):
    hours: dict[str, list[list[str]]]

    @field_validator("hours")
    @classmethod
    def _check(cls, v: dict[str, Any]) -> dict[str, list[list[str]]]:
        return validate_operating_hours(v)


class LocationIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    address: str = ""
    google_maps_url: str | None = None
    timezone: str = "Asia/Kolkata"
    operating_hours: dict[str, list[list[str]]] = Field(default_factory=dict)
    escalation_phone: str | None = None

    @field_validator("operating_hours")
    @classmethod
    def _hours(cls, v: dict[str, Any]) -> dict[str, list[list[str]]]:
        return validate_operating_hours(v)


class LocationOut(LocationIn):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    is_active: bool


class ConfigurationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    booking_policy: BookingPolicy
    cancellation_policy: CancellationPolicy
    agent_settings: AgentSettings
    retention_policy: RetentionPolicy
    message_templates: dict[str, str]
    escalation_contacts: list[Any]
    allow_model_training: bool
    version: int


class StaffContact(BaseModel):
    """A person who receives live transfers and alerts."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=24)
    urgent: bool = True  # gets urgent alerts immediately
    digest: bool = True  # gets the daily summary of open tasks

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        from app.core.phone import normalize_phone

        p = normalize_phone(v)
        if p is None:
            raise ValueError("invalid phone number")
        return p


class ConfigurationPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_policy: BookingPolicy | None = None
    cancellation_policy: CancellationPolicy | None = None
    agent_settings: AgentSettings | None = None
    retention_policy: RetentionPolicy | None = None
    message_templates: dict[str, str] | None = None
    escalation_contacts: list[StaffContact] | None = None
    allow_model_training: bool | None = None
    expected_version: int | None = None
