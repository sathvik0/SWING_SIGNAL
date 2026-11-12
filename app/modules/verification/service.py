"""One-time SMS codes for callers who don't have their confirmation code.

The code is always sent to the phone number already on file for the customer, never to a number
the caller dictates as a destination. Reading it back proves the caller holds that phone, which a
spoofed caller ID cannot fake. Only an HMAC of the code is stored, attempts and sends are limited,
and the SMS payload is wiped once the message is handed to the provider.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.phone import normalize_phone
from app.models import (
    ACTIVE_RESERVATION_STATUSES,
    Customer,
    NotificationChannel,
    Reservation,
    VerificationCode,
)
from app.modules.notifications.outbox import enqueue_message
from app.modules.tenancy.service import BusinessConfig

CODE_TTL = timedelta(minutes=10)
MAX_CHECKS_PER_CODE = 3
MAX_SENDS_PER_PHONE_PER_HOUR = 3  # across all calls: also stops guessing by calling repeatedly


@dataclass
class SendResult:
    sent: bool
    reason: str  # sent | no_booking | throttled | invalid_phone


def _digest(code_id: uuid.UUID, code: str) -> str:
    key = get_settings().url_signing_secret.get_secret_value().encode()
    return hmac.new(key, f"{code_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _upcoming(
    db: Session, business_id: uuid.UUID, customer_id: uuid.UUID, now: datetime
) -> list[Reservation]:
    return list(
        db.scalars(
            select(Reservation)
            .where(
                Reservation.business_id == business_id,
                Reservation.customer_id == customer_id,
                Reservation.status.in_(ACTIVE_RESERVATION_STATUSES),
                Reservation.ends_at > now,
            )
            .order_by(Reservation.starts_at)
        ).unique()
    )


def send_code(
    db: Session,
    config: BusinessConfig,
    *,
    business_id: uuid.UUID,
    phone: str | None,
    call_id: uuid.UUID | None,
    now: datetime | None = None,
) -> SendResult:
    now = now or datetime.now(UTC)
    e164 = normalize_phone(phone)
    if e164 is None:
        return SendResult(False, "invalid_phone")
    customer = db.scalar(
        select(Customer).where(
            Customer.business_id == business_id, Customer.phone_e164 == e164, Customer.erased_at.is_(None)
        )
    )
    # Nothing is sent unless that number has a live booking; callers are told the same thing either
    # way, so this can't be used to discover who has a booking.
    if customer is None or not _upcoming(db, business_id, customer.id, now):
        return SendResult(False, "no_booking")
    recent = db.scalar(
        select(func.count())
        .select_from(VerificationCode)
        .where(
            VerificationCode.business_id == business_id,
            VerificationCode.phone_e164 == e164,
            VerificationCode.created_at > now - timedelta(hours=1),
        )
    )
    if (recent or 0) >= MAX_SENDS_PER_PHONE_PER_HOUR:
        return SendResult(False, "throttled")
    code = f"{secrets.randbelow(900000) + 100000}"
    vc = VerificationCode(
        id=uuid.uuid4(),
        business_id=business_id,
        call_id=call_id,
        customer_id=customer.id,
        phone_e164=e164,
        expires_at=now + CODE_TTL,
        code_hash="",
    )
    vc.code_hash = _digest(vc.id, code)
    db.add(vc)
    db.flush()
    enqueue_message(
        db,
        business_id=business_id,
        channel=NotificationChannel.SMS,
        template_key="verification_code",
        recipient=e164,
        payload={"code": code, "business_name": config.business.name},
        dedupe_key=f"otp:{vc.id}",
        customer_id=customer.id,
    )
    return SendResult(True, "sent")


def check_code(
    db: Session, *, business_id: uuid.UUID, call_id: uuid.UUID, code: str, now: datetime | None = None
) -> tuple[uuid.UUID | None, list[Reservation]]:
    """Returns (customer_id, their upcoming reservations) when the code is right, else (None, [])."""
    now = now or datetime.now(UTC)
    vc = db.scalar(
        select(VerificationCode)
        .where(
            VerificationCode.business_id == business_id,
            VerificationCode.call_id == call_id,
            VerificationCode.consumed_at.is_(None),
            VerificationCode.expires_at > now,
            VerificationCode.attempts < MAX_CHECKS_PER_CODE,
        )
        .order_by(VerificationCode.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if vc is None:
        return None, []
    vc.attempts += 1
    digits = "".join(ch for ch in code if ch.isdigit())
    if not hmac.compare_digest(vc.code_hash, _digest(vc.id, digits)):
        db.flush()
        return None, []
    vc.consumed_at = now
    db.flush()
    return vc.customer_id, _upcoming(db, business_id, vc.customer_id, now)
