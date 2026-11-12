"""Outbox dispatcher. Runs as a separate process (`python -m app.modules.notifications.worker`)
under the `rcp_system` DB role because it serves all tenants.

Claiming uses `FOR UPDATE SKIP LOCKED` plus a lease (`locked_until`) so several
workers can run concurrently and a crashed worker's claims are retried."""

from __future__ import annotations

import logging
import string
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import configure_logging, log_event
from app.core.phone import normalize_phone
from app.db.session import system_session
from app.models import DeliveryStatus, Notification, NotificationDelivery, NotificationStatus
from app.modules.notifications.providers import (
    PermanentProviderError,
    TransientProviderError,
    get_provider,
)
from app.modules.tenancy.schemas import SENSITIVE_TEMPLATES
from app.modules.tenancy.service import load_config
from app.modules.usage.service import meter

log = logging.getLogger(__name__)
LEASE = timedelta(minutes=2)


def render(template: str, params: dict[str, str]) -> str:
    # string.Template (not str.format) so tenant-authored templates cannot reach object attributes.
    return string.Template(template).safe_substitute({k: str(v) for k, v in params.items()})


def _claim(db: Session, batch_size: int, now: datetime) -> list[Notification]:
    rows = list(
        db.scalars(
            select(Notification)
            .where(
                or_(
                    Notification.status == NotificationStatus.PENDING,
                    (Notification.status == NotificationStatus.SENDING) & (Notification.locked_until < now),
                ),
                Notification.next_attempt_at <= now,
            )
            .order_by(Notification.next_attempt_at)
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
    )
    for n in rows:
        n.status = NotificationStatus.SENDING
        n.locked_until = now + LEASE
        n.attempts += 1
    db.commit()
    return rows


def _deliver(db: Session, n: Notification, now: datetime) -> None:
    s = get_settings()
    provider = get_provider(n.channel.value)
    if normalize_phone(n.recipient) != n.recipient:
        # e.g. the customer was erased after the message was queued: never dispatch.
        n.status, n.last_error, n.locked_until = NotificationStatus.FAILED, "recipient unavailable", None
        db.commit()
        return
    try:
        cfg = load_config(db, n.business_id)
        body = render(cfg.templates.get(n.template_key, ""), n.payload)
        result = provider.send(
            to=n.recipient,
            body=body,
            template_key=n.template_key,
            params={**n.payload, "_business_id": str(n.business_id)},
        )
    except TransientProviderError as exc:
        db.add(
            NotificationDelivery(
                business_id=n.business_id,
                notification_id=n.id,
                attempt=n.attempts,
                provider=provider.name,
                status=DeliveryStatus.TRANSIENT_ERROR,
                error=str(exc),
            )
        )
        n.last_error = str(exc)
        n.locked_until = None
        if n.attempts >= s.notification_max_attempts:
            n.status = NotificationStatus.FAILED
        else:
            n.status = NotificationStatus.PENDING
            n.next_attempt_at = now + timedelta(
                seconds=s.notification_base_backoff_seconds * 2 ** (n.attempts - 1)
            )
    except PermanentProviderError as exc:
        if n.template_key in SENSITIVE_TEMPLATES:
            n.payload = {}
        db.add(
            NotificationDelivery(
                business_id=n.business_id,
                notification_id=n.id,
                attempt=n.attempts,
                provider=provider.name,
                status=DeliveryStatus.PERMANENT_ERROR,
                error=str(exc),
            )
        )
        n.status, n.last_error, n.locked_until = NotificationStatus.FAILED, str(exc), None
    else:
        db.add(
            NotificationDelivery(
                business_id=n.business_id,
                notification_id=n.id,
                attempt=n.attempts,
                provider=result.provider,
                provider_message_id=result.provider_message_id,
                status=DeliveryStatus.ACCEPTED,
            )
        )
        n.status, n.sent_at, n.locked_until, n.last_error = NotificationStatus.SENT, now, None, None
        if n.template_key in SENSITIVE_TEMPLATES:
            n.payload = {}  # one-time codes must not stay readable in the database
        meter(db, n.business_id, "messages_sent", 1, f"notification:{n.id}")
    db.commit()
    log_event(
        log, "notification.processed", notification_id=str(n.id), status=n.status.value, attempt=n.attempts
    )


def _record_unexpected_failure(db: Session, notification_id: object, now: datetime, exc: Exception) -> None:
    """A bug or bad data (not a provider error) must not leave the row stuck in SENDING and be
    re-claimed for ever: count the attempt, back off, and give up at the attempt limit."""
    s = get_settings()
    n = db.get(Notification, notification_id, populate_existing=True)
    if n is None:
        return
    n.last_error = f"unexpected: {type(exc).__name__}: {exc}"[:500]
    n.locked_until = None
    if n.attempts >= s.notification_max_attempts:
        n.status = NotificationStatus.FAILED
    else:
        n.status = NotificationStatus.PENDING
        n.next_attempt_at = now + timedelta(
            seconds=s.notification_base_backoff_seconds * 2 ** (n.attempts - 1)
        )
    db.commit()


def process_outbox(batch_size: int = 50, now: datetime | None = None) -> int:
    """Process one batch. Returns the number of notifications attempted."""
    now = now or datetime.now(UTC)
    with system_session() as db:
        claimed = _claim(db, batch_size, now)
        for n in claimed:
            try:
                _deliver(db, n, now)
            except Exception as exc:  # never let one bad message stop the batch
                db.rollback()
                log.exception("notification.unexpected_error", extra={"extra_fields": {"id": str(n.id)}})
                _record_unexpected_failure(db, n.id, now, exc)
        return len(claimed)


def record_delivery_status(provider_message_id: str, status: str) -> bool:
    """Provider delivery-status callback (delivered/read/failed)."""
    with system_session() as db:
        d = db.scalar(
            select(NotificationDelivery).where(
                NotificationDelivery.provider_message_id == provider_message_id
            )
        )
        if d is None:
            return False
        n = db.get(Notification, d.notification_id)
        mapping = {
            "delivered": DeliveryStatus.DELIVERED,
            "read": DeliveryStatus.READ,
            "failed": DeliveryStatus.PERMANENT_ERROR,
        }
        if status not in mapping:
            return False
        db.add(
            NotificationDelivery(
                business_id=d.business_id,
                notification_id=d.notification_id,
                attempt=d.attempt,
                provider=d.provider,
                provider_message_id=provider_message_id,
                status=mapping[status],
            )
        )
        if n is not None and status in ("delivered", "read"):
            n.status = NotificationStatus.DELIVERED
        elif n is not None:
            n.status = NotificationStatus.FAILED
        db.commit()
        return True


def main() -> None:  # pragma: no cover - process entrypoint
    """Worker loop: outbox dispatch, stale-call sweep (every minute), retention purge (hourly).
    A failing iteration (database restart, bad row) is logged and retried; the loop never exits."""
    from app.modules.alerts.service import enqueue_daily_digests
    from app.modules.recordings.retention import purge_expired
    from app.modules.reminders.service import send_due_reminders
    from app.modules.telephony.twilio import configure_providers
    from app.modules.voice.orchestrator import close_stale_calls

    configure_logging(get_settings().log_level)
    configure_providers()
    last_purge = last_sweep = 0.0
    while True:
        try:
            if time.monotonic() - last_purge > 3600:
                last_purge = time.monotonic()
                purge_expired()
            if time.monotonic() - last_sweep > 60:
                last_sweep = time.monotonic()
                send_due_reminders()
                enqueue_daily_digests()  # idempotent per contact per day; only fires at the digest hour
                closed = close_stale_calls()
                if closed:
                    log_event(log, "calls.stale_closed", count=closed)
            if process_outbox() == 0:
                time.sleep(2)
        except Exception:
            log.exception("worker.iteration_failed")
            time.sleep(5)


if __name__ == "__main__":  # pragma: no cover
    main()
