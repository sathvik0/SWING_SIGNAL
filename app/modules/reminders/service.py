"""Guest reminders and SMS reply-to-cancel.

A reminder goes out `reminder_hours_before` the booking ("Reply C to cancel"). A guest replying C
cancels the booking that reminder was about. The guest is identified by the reminder they were sent,
never by phone number alone, so a reply can only ever cancel a booking that was reminded to that
exact number. Cancelling a table hours ahead lets the restaurant re-sell it instead of losing it
to a no-show.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.phone import normalize_phone
from app.db.session import system_session, tenant_session
from app.models import Notification, NotificationStatus, Reservation, ReservationStatus
from app.modules.notifications.outbox import choose_channel, enqueue_message, reservation_payload
from app.modules.reservations.engine import ReservationEngine
from app.modules.reservations.schemas import Actor, CancelReservationIn
from app.modules.tenancy.service import BusinessConfig, load_config

log = logging.getLogger(__name__)
MAX_WINDOW = timedelta(hours=72)
CANCEL_WORDS = {"C", "CANCEL", "CANCEL IT", "CANCEL BOOKING", "CANCEL RESERVATION"}


def send_due_reminders(now: datetime | None = None) -> int:
    """Run every minute by the worker. Returns the number of reminders queued."""
    now = now or datetime.now(UTC)
    queued = 0
    configs: dict[object, BusinessConfig] = {}
    with system_session() as db:
        due = (
            db.scalars(
                select(Reservation)
                .where(
                    Reservation.status == ReservationStatus.CONFIRMED,
                    Reservation.reminder_sent_at.is_(None),
                    Reservation.starts_at > now,
                    Reservation.starts_at <= now + MAX_WINDOW,
                )
                .order_by(Reservation.starts_at)
                .limit(500)
            )
            .unique()
            .all()
        )
        for r in due:
            cfg = configs.get(r.business_id) or configs.setdefault(
                r.business_id, load_config(db, r.business_id)
            )
            window = timedelta(hours=cfg.agent.reminder_hours_before)
            if not cfg.agent.reminders_enabled or r.starts_at - now > window:
                continue
            if r.starts_at - r.created_at < window:
                continue  # booked inside the window: they've just been sent a confirmation
            customer = r.customer
            if customer is None or not customer.phone_e164 or customer.erased_at is not None:
                continue
            channel = choose_channel(cfg, customer)
            if channel is None:
                continue
            enqueue_message(
                db,
                business_id=r.business_id,
                channel=channel,
                template_key="reservation_reminder",
                recipient=customer.phone_e164,
                payload=reservation_payload(cfg, r, customer, r.location),
                dedupe_key=f"reminder:{r.id}:v{r.version}",
                customer_id=customer.id,
                reservation_id=r.id,
            )
            r.reminder_sent_at = now
            queued += 1
        db.commit()
    return queued


def handle_inbound_sms(sender: str, body: str, now: datetime | None = None) -> str:
    """Process a guest's SMS reply. Returns what happened, for logging and tests."""
    now = now or datetime.now(UTC)
    phone = normalize_phone(sender)
    words = " ".join((body or "").upper().replace(".", " ").replace("!", " ").split())
    if phone is None:
        return "invalid_sender"
    if words not in CANCEL_WORDS:
        return "ignored"
    with system_session() as db:
        reminder = db.scalar(
            select(Notification)
            .where(
                Notification.template_key == "reservation_reminder",
                Notification.recipient == phone,
                Notification.status.in_([NotificationStatus.SENT, NotificationStatus.DELIVERED]),
                Notification.reservation_id.is_not(None),
                Notification.created_at > now - MAX_WINDOW,
            )
            .order_by(Notification.created_at.desc())
            .limit(1)
        )
        if reminder is None:
            return "no_reminder"
        business_id, reservation_id = reminder.business_id, reminder.reservation_id
    assert reservation_id is not None
    with tenant_session(business_id) as db:
        engine = ReservationEngine(db, business_id)
        r = engine.get_reservation(reservation_id)
        if r is None or r.customer is None or r.customer.phone_e164 != phone:
            return "not_found"
        res = engine.cancel_reservation(
            reservation_id,
            CancelReservationIn(reason="Guest replied C to the reminder"),
            Actor(type="system", id="sms-reply"),
            idempotency_key=f"sms-cancel:{reservation_id}",
        )
        db.commit()
        log.info("sms.reply_cancel", extra={"extra_fields": {"result": res.code}})
        return "cancelled" if res.ok else res.code.lower()
