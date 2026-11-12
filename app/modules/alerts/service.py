"""Staff alerts: the people who must act on a task are told, instead of tasks waiting on a
dashboard nobody watches during service.

* Urgent tasks (priority 1: failed transfers, callers who wanted a person while closed) are sent
  immediately to every staff contact marked `urgent`.
* Once a day, at the business's `daily_digest_hour` (local time), contacts marked `digest` get a
  summary of open tasks.

Recipients: `business_configurations.escalation_contacts` entries `{name, phone, urgent, digest}`
(both flags default to true) plus the location's escalation phone.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.phone import normalize_phone
from app.db.session import system_session
from app.models import Business, BusinessLocation, FollowUpTask, NotificationChannel, TaskStatus
from app.modules.notifications.outbox import enqueue_message
from app.modules.tenancy.service import BusinessConfig, load_config

log = logging.getLogger(__name__)


def staff_recipients(config: BusinessConfig, location: BusinessLocation | None, kind: str) -> list[str]:
    phones: list[str] = []
    for c in config.escalation_contacts:
        if c.get(kind, True) and (p := normalize_phone(str(c.get("phone") or ""))):
            phones.append(p)
    if location is not None and (p := normalize_phone(location.escalation_phone)):
        phones.append(p)
    return list(dict.fromkeys(phones))  # de-duplicate, keep order


def _channel(config: BusinessConfig) -> NotificationChannel:
    return NotificationChannel(config.agent.alert_channel)


def alert_for_task(
    db: Session, config: BusinessConfig, task: FollowUpTask, send_at: datetime | None = None
) -> int:
    """Queue an alert for an urgent task: now, or at `send_at` (used for calls taken while closed,
    so nobody is woken at night for something that can wait until opening)."""
    if task.priority != 1:
        return 0
    location = db.get(BusinessLocation, task.location_id) if task.location_id else None
    caller = (task.context or {}).get("caller")
    details = task.details[:220] + (f" Caller: {caller}." if caller else "")
    sent = 0
    for phone in staff_recipients(config, location, "urgent"):
        sent += enqueue_message(
            db,
            business_id=task.business_id,
            channel=_channel(config),
            template_key="staff_alert",
            recipient=phone,
            payload={"business_name": config.business.name, "title": task.title, "details": details},
            dedupe_key=f"alert:{task.id}:{phone}",
            send_at=send_at,
        )
    return sent


def enqueue_daily_digests(now: datetime | None = None) -> int:
    """Run hourly by the worker. Sends at most one digest per contact per local day."""
    now = now or datetime.now(UTC)
    queued = 0
    with system_session() as db:
        for business in db.scalars(select(Business)):
            cfg = load_config(db, business.id)
            hour = cfg.agent.daily_digest_hour
            local = now.astimezone(ZoneInfo(business.default_timezone))
            if hour is None or local.hour != hour:
                continue
            tasks = list(
                db.scalars(
                    select(FollowUpTask)
                    .where(
                        FollowUpTask.business_id == business.id,
                        FollowUpTask.status.in_([TaskStatus.OPEN, TaskStatus.IN_PROGRESS]),
                    )
                    .order_by(FollowUpTask.priority, FollowUpTask.created_at)
                )
            )
            if not tasks:
                continue
            items = "; ".join(t.title for t in tasks[:5]) + (
                f" (+{len(tasks) - 5} more)" if len(tasks) > 5 else ""
            )
            location = db.scalar(select(BusinessLocation).where(BusinessLocation.business_id == business.id))
            for phone in staff_recipients(cfg, location, "digest"):
                queued += enqueue_message(
                    db,
                    business_id=business.id,
                    channel=_channel(cfg),
                    template_key="staff_digest",
                    recipient=phone,
                    payload={"business_name": business.name, "count": str(len(tasks)), "items": items},
                    dedupe_key=f"digest:{local.date().isoformat()}:{phone}",
                )
        db.commit()
    return queued
