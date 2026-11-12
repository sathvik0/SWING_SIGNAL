"""Dashboard read models: overview KPIs, calendar capacity, analytics, follow-up tasks, notifications, audit."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Date, func, select

from app.models import (
    ACTIVE_RESERVATION_STATUSES,
    AuditLog,
    BusinessLocation,
    BusinessUser,
    Call,
    CallStatus,
    FollowUpTask,
    MembershipStatus,
    Notification,
    NotificationDelivery,
    Reservation,
    ReservationResource,
    TaskStatus,
    UsageRecord,
)
from app.modules.audit.service import record_audit
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.reservations.engine import ReservationEngine
from app.modules.tenancy.service import default_location, get_location, load_config

router = APIRouter(tags=["dashboard"])


def _loc(ctx: TenantContext, location_id: uuid.UUID | None) -> BusinessLocation:
    return (
        get_location(ctx.db, ctx.business_id, location_id)
        if location_id
        else default_location(ctx.db, ctx.business_id)
    )


@router.get("/dashboard/overview")
def overview(
    location_id: uuid.UUID | None = None, ctx: TenantContext = Depends(require(P.ANALYTICS_READ))
) -> dict[str, Any]:
    loc = _loc(ctx, location_id)
    tz = ZoneInfo(loc.timezone)
    today = datetime.now(tz).date()
    start = datetime.combine(today, time.min, tz)
    end = start + timedelta(days=1)
    bid = ctx.business_id
    db = ctx.db
    res_today = db.execute(
        select(func.count(), func.coalesce(func.sum(Reservation.party_size), 0)).where(
            Reservation.business_id == bid,
            Reservation.starts_at >= start,
            Reservation.starts_at < end,
            Reservation.status.in_(ACTIVE_RESERVATION_STATUSES),
        )
    ).one()
    calls_today = db.execute(
        select(Call.status, func.count())
        .where(Call.business_id == bid, Call.started_at >= start, Call.started_at < end)
        .group_by(Call.status)
    ).all()
    by_status = {s.value if hasattr(s, "value") else s: n for s, n in calls_today}
    ended_today = db.scalar(
        select(func.count())
        .select_from(Call)
        .where(
            Call.business_id == bid,
            Call.started_at >= start,
            Call.started_at < end,
            Call.ended_at.is_not(None),
        )
    )
    ai_resolved = db.scalar(
        select(func.count())
        .select_from(Call)
        .where(
            Call.business_id == bid,
            Call.started_at >= start,
            Call.started_at < end,
            Call.outcome.in_(
                [
                    "reservation_created",
                    "reservation_modified",
                    "reservation_cancelled",
                    "information_provided",
                ]
            ),
        )
    )
    open_tasks = db.scalar(
        select(func.count())
        .select_from(FollowUpTask)
        .where(
            FollowUpTask.business_id == bid,
            FollowUpTask.status.in_([TaskStatus.OPEN, TaskStatus.IN_PROGRESS]),
        )
    )
    failed_notifications = db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.business_id == bid, Notification.status == "failed")
    )
    pending_notifications = db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.business_id == bid, Notification.status.in_(["pending", "sending"]))
    )
    upcoming = ReservationEngine(db, bid).list_reservations(
        location_id=loc.id, start=datetime.now(UTC), end=end, status="confirmed", limit=10
    )
    total_calls = sum(by_status.values())
    # The value story for an owner: what the AI handled for them this week.
    week_ago = datetime.now(UTC) - timedelta(days=7)
    ai_week = db.execute(
        select(func.count(), func.coalesce(func.sum(Reservation.party_size), 0)).where(
            Reservation.business_id == bid,
            Reservation.source == "voice",
            Reservation.created_at >= week_ago,
        )
    ).one()
    calls_week = db.scalar(
        select(func.count()).select_from(Call).where(Call.business_id == bid, Call.started_at >= week_ago)
    )
    attention = db.scalars(
        select(FollowUpTask)
        .where(
            FollowUpTask.business_id == bid,
            FollowUpTask.status.in_([TaskStatus.OPEN, TaskStatus.IN_PROGRESS]),
        )
        .order_by(FollowUpTask.priority, FollowUpTask.due_at.nulls_last())
        .limit(5)
    )
    return {
        "ai_bookings_7d": ai_week[0],
        "ai_guests_7d": int(ai_week[1]),
        "calls_7d": calls_week,
        "needs_attention": [
            {
                "title": t.title,
                "details": t.details,
                "type": t.task_type.value,
                "priority": t.priority,
                "due_at": t.due_at.astimezone(tz).isoformat() if t.due_at else None,
            }
            for t in attention
        ],
        "date": today.isoformat(),
        "location": loc.name,
        "reservations_today": res_today[0],
        "covers_today": int(res_today[1]),
        "calls_today": total_calls,
        "live_calls": by_status.get(CallStatus.IN_PROGRESS.value, 0),
        "transferred_today": by_status.get(CallStatus.TRANSFERRED.value, 0),
        "ai_resolution_rate": round((ai_resolved or 0) / ended_today, 3) if ended_today else None,
        "open_follow_ups": open_tasks,
        "failed_notifications": failed_notifications,
        "pending_notifications": pending_notifications,
        "upcoming": [
            {
                "id": str(r.id),
                "time": r.starts_at.astimezone(tz).strftime("%H:%M"),
                "name": r.customer.full_name if r.customer else None,
                "party_size": r.party_size,
                "resource": r.resource.name if r.resource else None,
            }
            for r in upcoming
        ],
    }


@router.get("/dashboard/calendar")
def calendar(
    start_date: date,
    days: int = Query(default=1, ge=1, le=14),
    location_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_READ)),
) -> dict[str, Any]:
    loc = _loc(ctx, location_id)
    tz = ZoneInfo(loc.timezone)
    cfg = load_config(ctx.db, ctx.business_id).booking
    eng = ReservationEngine(ctx.db, ctx.business_id)
    resources = list(
        ctx.db.scalars(
            select(ReservationResource).where(
                ReservationResource.business_id == ctx.business_id,
                ReservationResource.location_id == loc.id,
                ReservationResource.is_active.is_(True),
            )
        )
    )
    out_days = []
    for i in range(days):
        d = start_date + timedelta(days=i)
        windows, cap_override, closed = eng._windows(loc, d)
        day_start = datetime.combine(d, time.min, tz)
        rows = eng.list_reservations(location_id=loc.id, start=day_start, end=day_start + timedelta(days=1))
        active = [r for r in rows if r.status.value in ACTIVE_RESERVATION_STATUSES]
        slots = []
        for ws, we in windows:
            t = ws
            while t < we:
                t2 = t + timedelta(minutes=cfg.slot_interval_minutes)
                overl = [r for r in active if r.starts_at < t2 and r.ends_at > t]
                if cfg.capacity_mode == "resources":
                    capacity = len(resources)
                    used = len({r.resource_id for r in overl if r.resource_id}) + sum(
                        1 for r in overl if r.resource_id is None
                    )
                else:
                    capacity = cap_override if cap_override is not None else cfg.pooled_capacity
                    used = sum(r.party_size for r in overl)
                slots.append(
                    {
                        "time": t.strftime("%H:%M"),
                        "used": used,
                        "capacity": capacity,
                        "covers": sum(r.party_size for r in overl),
                        "utilization": round(used / capacity, 2) if capacity else None,
                    }
                )
                t = t2
        out_days.append(
            {
                "date": d.isoformat(),
                "closed_reason": closed if not windows else None,
                "capacity_unit": "resources" if cfg.capacity_mode == "resources" else "covers",
                "slots": slots,
                "reservations": [
                    {
                        "id": str(r.id),
                        "start": r.starts_at.astimezone(tz).strftime("%H:%M"),
                        "end": r.ends_at.astimezone(tz).strftime("%H:%M"),
                        "party_size": r.party_size,
                        "name": r.customer.full_name if r.customer else None,
                        "status": r.status.value,
                        "resource": r.resource.name if r.resource else None,
                        "code": r.confirmation_code,
                        "source": r.source.value,
                        "is_override": r.is_override,
                        "version": r.version,
                    }
                    for r in rows
                ],
            }
        )
    return {"location_id": str(loc.id), "timezone": loc.timezone, "days": out_days}


@router.get("/analytics")
def analytics(
    days: int = Query(default=30, ge=1, le=366), ctx: TenantContext = Depends(require(P.ANALYTICS_READ))
) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)
    bid, db = ctx.business_id, ctx.db
    outcomes = dict(
        db.execute(
            select(Call.outcome, func.count())
            .where(Call.business_id == bid, Call.started_at >= since)
            .group_by(Call.outcome)
        ).all()
    )
    intents = dict(
        db.execute(
            select(Call.detected_intent, func.count())
            .where(Call.business_id == bid, Call.started_at >= since)
            .group_by(Call.detected_intent)
        ).all()
    )
    by_source = {
        k.value if hasattr(k, "value") else k: v
        for k, v in db.execute(
            select(Reservation.source, func.count())
            .where(Reservation.business_id == bid, Reservation.created_at >= since)
            .group_by(Reservation.source)
        ).all()
    }
    by_status = {
        k.value if hasattr(k, "value") else k: v
        for k, v in db.execute(
            select(Reservation.status, func.count())
            .where(Reservation.business_id == bid, Reservation.created_at >= since)
            .group_by(Reservation.status)
        ).all()
    }
    day_col = func.date_trunc("day", Call.started_at).cast(Date).label("day")
    daily = [
        {"day": d.isoformat(), "calls": n}
        for d, n in db.execute(
            select(day_col, func.count())
            .where(Call.business_id == bid, Call.started_at >= since)
            .group_by(day_col)
            .order_by(day_col)
        ).all()
    ]
    usage = {
        m: float(q)
        for m, q in db.execute(
            select(UsageRecord.metric, func.sum(UsageRecord.quantity))
            .where(UsageRecord.business_id == bid, UsageRecord.occurred_at >= since)
            .group_by(UsageRecord.metric)
        ).all()
    }
    avg_dur = db.scalar(
        select(func.avg(Call.duration_seconds)).where(Call.business_id == bid, Call.started_at >= since)
    )
    return {
        "days": days,
        "call_outcomes": {str(k): v for k, v in outcomes.items()},
        "call_intents": {str(k): v for k, v in intents.items()},
        "reservations_by_source": by_source,
        "reservations_by_status": by_status,
        "calls_per_day": daily,
        "usage": usage,
        "avg_call_seconds": float(avg_dur) if avg_dur is not None else None,
    }


# ------------------------------------------------------------------ follow-up tasks
class TaskPatch(BaseModel):
    status: TaskStatus | None = None
    assigned_to_user_id: uuid.UUID | None = None
    notes: str | None = None


@router.get("/tasks")
def list_tasks(status: str | None = None, ctx: TenantContext = Depends(require(P.TASKS_READ))) -> list[dict]:
    stmt = select(FollowUpTask).where(FollowUpTask.business_id == ctx.business_id)
    if status:
        stmt = stmt.where(FollowUpTask.status == status)
    rows = ctx.db.scalars(stmt.order_by(FollowUpTask.priority, FollowUpTask.due_at.nulls_last()).limit(500))
    tz = ZoneInfo(default_location(ctx.db, ctx.business_id).timezone)
    return [
        {
            "id": str(t.id),
            "type": t.task_type.value,
            "status": t.status.value,
            "title": t.title,
            "details": t.details,
            "priority": t.priority,
            "due_at": t.due_at.astimezone(tz).isoformat() if t.due_at else None,
            "call_id": str(t.call_id) if t.call_id else None,
            "context": t.context,
            "created_at": t.created_at.astimezone(tz).isoformat(),
        }
        for t in rows
    ]


@router.patch("/tasks/{task_id}")
def update_task(
    task_id: uuid.UUID, body: TaskPatch, ctx: TenantContext = Depends(require(P.TASKS_WRITE))
) -> dict:
    t = ctx.db.scalar(
        select(FollowUpTask).where(FollowUpTask.id == task_id, FollowUpTask.business_id == ctx.business_id)
    )
    if t is None:
        raise HTTPException(404, "Not found")
    if body.status:
        t.status = body.status
        if body.status == TaskStatus.DONE:
            t.completed_at = datetime.now(UTC)
    if body.assigned_to_user_id:
        member = ctx.db.scalar(
            select(BusinessUser.id).where(
                BusinessUser.business_id == ctx.business_id,
                BusinessUser.user_id == body.assigned_to_user_id,
                BusinessUser.status == MembershipStatus.ACTIVE,
            )
        )
        if member is None:
            raise HTTPException(422, "Assignee is not an active member of this business")
        t.assigned_to_user_id = body.assigned_to_user_id
    if body.notes:
        t.details = f"{t.details}\n[{datetime.now(UTC):%Y-%m-%d %H:%M}] {body.notes}".strip()
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="task.updated",
        entity_type="follow_up_task",
        entity_id=t.id,
        details=body.model_dump(mode="json", exclude_none=True),
        ip=ctx.ip,
    )
    ctx.db.commit()
    return {"id": str(t.id), "status": t.status.value}


# ------------------------------------------------------------------ notifications & audit
@router.get("/notifications")
def list_notifications(ctx: TenantContext = Depends(require(P.NOTIFICATIONS_READ))) -> list[dict]:
    rows = list(
        ctx.db.scalars(
            select(Notification)
            .where(Notification.business_id == ctx.business_id)
            .order_by(Notification.created_at.desc())
            .limit(200)
        )
    )
    deliveries: dict[uuid.UUID, list[NotificationDelivery]] = {}
    if rows:
        for d in ctx.db.scalars(
            select(NotificationDelivery)
            .where(
                NotificationDelivery.business_id == ctx.business_id,
                NotificationDelivery.notification_id.in_([n.id for n in rows]),
            )
            .order_by(NotificationDelivery.created_at)
        ):
            deliveries.setdefault(d.notification_id, []).append(d)
    return [
        {
            "id": str(n.id),
            "channel": n.channel.value,
            "template": n.template_key,
            "status": n.status.value,
            "attempts": n.attempts,
            "last_error": n.last_error,
            "created_at": n.created_at.isoformat(),
            "reservation_id": str(n.reservation_id) if n.reservation_id else None,
            "deliveries": [
                {
                    "attempt": d.attempt,
                    "status": d.status.value,
                    "provider": d.provider,
                    "error": d.error,
                    "at": d.created_at.isoformat(),
                }
                for d in deliveries.get(n.id, [])
            ],
        }
        for n in rows
    ]


@router.get("/audit-logs")
def audit_logs(
    limit: int = Query(default=200, le=1000), ctx: TenantContext = Depends(require(P.AUDIT_READ))
) -> list[dict]:
    rows = ctx.db.scalars(
        select(AuditLog)
        .where(AuditLog.business_id == ctx.business_id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
    )
    return [
        {
            "at": a.created_at.isoformat(),
            "actor_type": a.actor_type,
            "actor_id": a.actor_id,
            "action": a.action,
            "entity_type": a.entity_type,
            "entity_id": a.entity_id,
            "details": a.details,
        }
        for a in rows
    ]
