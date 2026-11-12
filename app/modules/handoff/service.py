"""Human handoff: live transfer, callback requests and escalation tasks.
If a transfer fails, the conversation context is preserved in a follow-up task."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Call, CallStatus, CallTranscript, FollowUpTask, TaskType
from app.modules.audit.service import record_audit
from app.modules.telephony.providers import TransferResult, get_telephony
from app.modules.tenancy.service import BusinessConfig, get_location


@dataclass
class HandoffResult:
    transferred: bool
    task_id: str | None = None
    error: str | None = None
    after_hours: bool = False
    next_open: datetime | None = None


def _transcript_excerpt(db: Session, call: Call, last_n: int = 12) -> list[dict[str, str]]:
    rows = db.scalars(
        select(CallTranscript)
        .where(CallTranscript.business_id == call.business_id, CallTranscript.call_id == call.id)
        .order_by(CallTranscript.sequence.desc())
        .limit(last_n)
    )
    return [{"speaker": r.speaker.value, "text": r.text} for r in reversed(list(rows))]


def create_task(
    db: Session,
    call: Call,
    task_type: TaskType,
    title: str,
    details: str,
    context: dict,
    priority: int = 2,
    due_minutes: int = 30,
) -> FollowUpTask:
    task = FollowUpTask(
        business_id=call.business_id,
        location_id=call.location_id,
        call_id=call.id,
        customer_id=call.customer_id,
        task_type=task_type,
        title=title,
        details=details,
        context={**context, "caller": call.from_number, "transcript": _transcript_excerpt(db, call)},
        priority=priority,
        due_at=datetime.now(UTC) + timedelta(minutes=due_minutes),
    )
    db.add(task)
    db.flush()
    record_audit(
        db,
        business_id=call.business_id,
        actor_type="agent",
        actor_id=str(call.id),
        action="task.created",
        entity_type="follow_up_task",
        entity_id=task.id,
        details={"type": task_type.value, "title": title},
    )
    return task


def transfer_to_human(
    db: Session, config: BusinessConfig, call: Call, reason: str, now: datetime | None = None
) -> HandoffResult:
    loc = get_location(db, call.business_id, call.location_id)
    # Outside opening hours nobody is there to answer: ringing an empty desk wastes the caller's time.
    # Book a callback for when the business next opens instead.
    from app.modules.reservations.engine import ReservationEngine

    is_open, next_open = ReservationEngine(db, call.business_id, config=config).next_opening(
        loc, now or datetime.now(UTC)
    )
    if not is_open:
        task = create_task(
            db,
            call,
            TaskType.CALLBACK,
            "Call back caller (called while closed)",
            f"Caller wanted a person outside opening hours. Reason: {reason}",
            {"reason": reason, "after_hours": True},
            priority=1,
            due_minutes=max(
                15, int(((next_open or datetime.now(UTC)) - datetime.now(UTC)).total_seconds() // 60) + 15
            ),
        )
        return HandoffResult(transferred=False, task_id=str(task.id), after_hours=True, next_open=next_open)
    target = loc.escalation_phone or next(
        (c.get("phone") for c in config.escalation_contacts if c.get("phone")), None
    )
    error: str | None
    if target:
        provider = get_telephony(call.provider)
        result = (
            provider.transfer(call.provider_call_id, target)
            if provider is not None
            else TransferResult(ok=False, error=f"no telephony adapter for provider '{call.provider}'")
        )
        if result.ok:
            call.status = CallStatus.TRANSFERRED
            record_audit(
                db,
                business_id=call.business_id,
                actor_type="agent",
                actor_id=str(call.id),
                action="call.transferred",
                entity_type="call",
                entity_id=call.id,
                details={"reason": reason},
            )
            return HandoffResult(transferred=True)
        error = result.error
    else:
        error = "no escalation number configured"
    task = create_task(
        db,
        call,
        TaskType.ESCALATION,
        "Call back caller: transfer failed",
        f"Transfer to staff failed ({error}). Caller reason: {reason}",
        {"reason": reason, "transfer_error": error},
        priority=1,
        due_minutes=15,
    )
    return HandoffResult(transferred=False, task_id=str(task.id), error=error)


def request_callback(db: Session, call: Call, reason: str) -> FollowUpTask:
    return create_task(db, call, TaskType.CALLBACK, "Callback requested", reason, {"reason": reason})
