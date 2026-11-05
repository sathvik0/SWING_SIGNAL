"""Transactional outbox: notifications are written in the same DB transaction as the
reservation change, then delivered asynchronously by the worker. A messaging
failure can therefore never roll back (or silently undo) a committed reservation."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy.dialects.postgresql import insert

from app.models import Notification, NotificationChannel

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models import BusinessLocation, Customer, Reservation
    from app.modules.tenancy.service import BusinessConfig


def choose_channel(config: BusinessConfig, customer: Customer) -> NotificationChannel | None:
    preferred = config.agent.notification_channel
    if preferred == "whatsapp" and customer.whatsapp_opt_in:
        return NotificationChannel.WHATSAPP
    if customer.sms_opt_in:
        return NotificationChannel.SMS
    if customer.whatsapp_opt_in:
        return NotificationChannel.WHATSAPP
    return None


def enqueue_reservation_notification(
    db: Session,
    config: BusinessConfig,
    reservation: Reservation,
    customer: Customer | None,
    location: BusinessLocation,
    event: str,
) -> None:
    if customer is None or not customer.phone_e164 or customer.erased_at is not None:
        return
    channel = choose_channel(config, customer)
    if channel is None:
        return
    local = reservation.starts_at.astimezone(ZoneInfo(location.timezone))
    noun = config.booking.booking_noun
    party = f"{reservation.party_size} {'person' if reservation.party_size == 1 else 'people'}"
    payload = {
        "customer_name": (customer.full_name or "there").split()[0],
        "business_name": config.business.name,
        "location_name": location.name,
        "party_size": party,
        "when": local.strftime("%a %d %b %Y, %I:%M %p").replace(" 0", " "),
        "confirmation_code": reservation.confirmation_code,
        "booking_noun": noun,
    }
    db.execute(
        insert(Notification)
        .values(
            id=uuid.uuid4(),
            business_id=reservation.business_id,
            reservation_id=reservation.id,
            customer_id=customer.id,
            channel=channel.value,
            template_key=event,
            recipient=customer.phone_e164,
            payload=payload,
            dedupe_key=f"{event}:{reservation.id}:v{reservation.version}",
        )
        .on_conflict_do_nothing(index_elements=["business_id", "dedupe_key"])
    )
