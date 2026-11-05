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
from app.db.session import system_session
from app.models import DeliveryStatus, Notification, NotificationDelivery, NotificationStatus
from app.modules.notifications.providers import (
    PermanentProviderError,
    TransientProviderError,
    get_provider,
)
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
    try:
        cfg = load_config(db, n.business_id)
        body = render(cfg.templates.get(n.template_key, ""), n.payload)
        result = provider.send(to=n.recipient, body=body, template_key=n.template_key, params=n.payload)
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
        meter(db, n.business_id, "messages_sent", 1, f"notification:{n.id}")
    db.commit()
    log_event(
        log, "notification.processed", notification_id=str(n.id), status=n.status.value, attempt=n.attempts
    )


def process_outbox(batch_size: int = 50, now: datetime | None = None) -> int:
    """Process one batch. Returns the number of notifications attempted."""
    now = now or datetime.now(UTC)
    with system_session() as db:
        claimed = _claim(db, batch_size, now)
        for n in claimed:
            try:
                _deliver(db, n, now)
            except Exception:  # never let one bad message stop the batch
                db.rollback()
                log.exception("notification.unexpected_error", extra={"extra_fields": {"id": str(n.id)}})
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
    from app.modules.recordings.retention import purge_expired

    configure_logging(get_settings().log_level)
    last_purge = 0.0
    while True:
        if time.monotonic() - last_purge > 3600:
            purge_expired()
            last_purge = time.monotonic()
        if process_outbox() == 0:
            time.sleep(2)


if __name__ == "__main__":  # pragma: no cover
    main()
