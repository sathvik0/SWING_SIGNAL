"""Call lifecycle orchestration shared by the browser simulator and telephony webhooks.

Routing: the dialed number is the *only* input used to identify the business.
It is resolved with the narrowly-scoped system session; everything after that
runs in a tenant-bound session (RLS enforced)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.phone import mask_phone, normalize_phone
from app.db.session import system_session, tenant_session
from app.models import (
    BusinessCustomer,
    Call,
    CallStatus,
    CallSummary,
    CallTranscript,
    Customer,
    FollowUpTask,
    PhoneNumber,
    Speaker,
    TaskType,
)
from app.modules.audit.service import record_audit
from app.modules.handoff.service import create_task
from app.modules.tenancy.service import get_location, load_config
from app.modules.usage.service import meter
from app.modules.voice.agent import DialogueState, ReceptionistAgent
from app.modules.voice.nlu import get_nlu
from app.modules.voice.tools import ToolContext, VoiceTools


@dataclass(frozen=True)
class RoutedNumber:
    business_id: uuid.UUID
    location_id: uuid.UUID
    phone_number_id: uuid.UUID
    e164: str


def route_number(dialed: str) -> RoutedNumber | None:
    e164 = normalize_phone(dialed)
    if e164 is None:
        return None
    with system_session() as db:
        pn = db.scalar(select(PhoneNumber).where(PhoneNumber.e164 == e164, PhoneNumber.is_active.is_(True)))
        if pn is None:
            return None
        return RoutedNumber(pn.business_id, pn.location_id, pn.id, pn.e164)


def _next_seq(db: Session, call: Call) -> int:
    cur = db.scalar(
        select(func.max(CallTranscript.sequence)).where(
            CallTranscript.call_id == call.id, CallTranscript.business_id == call.business_id
        )
    )
    return 0 if cur is None else cur + 1


def _append(db: Session, call: Call, speaker: Speaker, text: str, **meta: Any) -> CallTranscript:
    row = CallTranscript(
        business_id=call.business_id,
        call_id=call.id,
        sequence=_next_seq(db, call),
        speaker=speaker,
        text=text,
        meta=meta,
    )
    db.add(row)
    db.flush()
    return row


def _agent(db: Session, call: Call) -> ReceptionistAgent:
    config = load_config(db, call.business_id)
    location = get_location(db, call.business_id, call.location_id)
    ctx = ToolContext(
        business_id=call.business_id,
        location_id=call.location_id,
        call_id=call.id,
        caller_phone=call.from_number,
    )
    tools = VoiceTools(db, ctx, call, config)
    return ReceptionistAgent(
        tools=tools,
        config=config,
        location=location,
        nlu=get_nlu(config.agent.nlu_mode),
        state=call.dialogue_state,
    )


def start_call(
    db: Session, routed: RoutedNumber, *, provider: str, provider_call_id: str, from_number: str | None
) -> tuple[Call, str]:
    """Create the call record and return the opening greeting. `db` must be bound to routed.business_id."""
    caller = normalize_phone(from_number)
    customer_id = (
        db.scalar(
            select(Customer.id).where(
                Customer.business_id == routed.business_id, Customer.phone_e164 == caller
            )
        )
        if caller
        else None
    )
    config = load_config(db, routed.business_id)
    call = Call(
        business_id=routed.business_id,
        location_id=routed.location_id,
        phone_number_id=routed.phone_number_id,
        customer_id=customer_id,
        provider=provider,
        provider_call_id=provider_call_id,
        from_number=caller,
        to_number=routed.e164,
        status=CallStatus.IN_PROGRESS,
        answered_at=datetime.now(UTC),
        recording_consent=config.agent.record_calls,
        language=config.agent.language,
        dialogue_state={},
        actions=[],
    )
    db.add(call)
    db.flush()
    agent = _agent(db, call)
    greeting = agent.greeting()
    call.dialogue_state = agent.state()
    _append(db, call, Speaker.AGENT, greeting)
    record_audit(
        db,
        business_id=call.business_id,
        actor_type="system",
        actor_id=provider,
        action="call.started",
        entity_type="call",
        entity_id=call.id,
        details={"from": mask_phone(caller)},
    )
    return call, greeting


def get_call(db: Session, business_id: uuid.UUID, call_id: uuid.UUID) -> Call | None:
    return db.scalar(
        select(Call).where(Call.id == call_id, Call.business_id == business_id).with_for_update()
    )


@dataclass
class TurnOutput:
    text: str
    ended: bool
    transferred: bool
    actions: list[dict[str, Any]]
    state: dict[str, Any]


def handle_turn(db: Session, call: Call, text: str, *, interrupted: bool = False) -> TurnOutput:
    if call.status not in (CallStatus.IN_PROGRESS,):
        raise ValueError("call is not active")
    if interrupted:
        # Barge-in: the caller spoke over the agent; mark the agent's last utterance as cut off.
        last = db.scalar(
            select(CallTranscript)
            .where(
                CallTranscript.call_id == call.id,
                CallTranscript.business_id == call.business_id,
                CallTranscript.speaker == Speaker.AGENT,
            )
            .order_by(CallTranscript.sequence.desc())
            .limit(1)
        )
        if last is not None:
            last.interrupted = True
    caller_line = _append(db, call, Speaker.CALLER, text)  # first, so tasks made this turn include it
    before = len(call.actions or [])
    agent = _agent(db, call)
    result = agent.handle(text)
    # What the language layer understood is kept with the caller's words, so real calls can be
    # exported, labelled and used to measure accuracy (scripts/export_call_utterances.py).
    meta: dict[str, Any] = {}
    if agent.last_nlu is not None and agent.last_context is not None:
        meta = {
            "expecting": agent.last_context.expecting,
            "active_intent": agent.last_context.active_intent,
            "today": agent.last_context.today.isoformat(),
            "nlu": agent.last_nlu.model_dump(mode="json", exclude_defaults=True),
            "nlu_source": getattr(agent.nlu, "last_source", type(agent.nlu).__name__),
        }
    caller_line.meta = meta
    call.dialogue_state = agent.state()
    _append(db, call, Speaker.AGENT, result.text)
    meter(db, call.business_id, "agent_turns", 1, f"call:{call.id}:turn:{agent.s.turns}")
    if result.ended:
        end_call(db, call, transferred=result.transferred)
    return TurnOutput(
        text=result.text,
        ended=result.ended,
        transferred=result.transferred,
        actions=list((call.actions or [])[before:]),
        state=call.dialogue_state,
    )


def _outcome(state: DialogueState, transferred: bool) -> str:
    if state.completed:
        return state.completed[-1]
    if transferred:
        return "transferred"
    if state.follow_up:
        return "follow_up_required"
    if any(i in state.intents_seen for i in ("ask_hours", "ask_location", "question")):
        return "information_provided"
    return "unresolved" if state.turns else "abandoned"


def end_call(db: Session, call: Call, *, transferred: bool = False, ended_at: datetime | None = None) -> None:
    if call.ended_at is not None:
        return
    now = ended_at or datetime.now(UTC)
    state = DialogueState.from_dict(call.dialogue_state)
    call.ended_at = now
    call.status = (
        CallStatus.TRANSFERRED
        if transferred or call.status == CallStatus.TRANSFERRED
        else (CallStatus.COMPLETED)
    )
    started = call.answered_at or call.started_at
    call.duration_seconds = max(0, int((now - started).total_seconds()))
    primary = next((i for i in state.intents_seen if i in ("book", "modify", "cancel")), None) or (
        state.intents_seen[0] if state.intents_seen else None
    )
    call.detected_intent = primary
    call.outcome = _outcome(state, transferred)
    unresolved = call.outcome in ("unresolved",) and state.turns > 0
    acts = call.actions or []
    done = [
        a
        for a in acts
        if a.get("ok")
        and a["tool"]
        in (
            "create_reservation",
            "modify_reservation",
            "cancel_reservation",
            "transfer_to_human",
            "request_callback",
        )
    ]
    failed = [
        a
        for a in acts
        if not a.get("ok")
        and a["tool"]
        in ("create_reservation", "modify_reservation", "cancel_reservation", "transfer_to_human")
    ]
    # Written for the staff member reading Call History, not for an engineer.
    action_text = {
        "create_reservation": "Booked a reservation",
        "modify_reservation": "Changed a reservation",
        "cancel_reservation": "Cancelled a reservation",
        "transfer_to_human": "Passed the call to staff",
        "request_callback": "Arranged a callback",
    }
    lines = [f"Caller {mask_phone(call.from_number) or 'with a withheld number'}."]
    for a in done:
        detail = f" (code {a['confirmation_code']})" if a.get("confirmation_code") else ""
        lines.append(f"{action_text.get(a['tool'], a['tool'])}{detail}.")
    for a in failed:
        lines.append(f"Tried to {action_text.get(a['tool'], a['tool']).lower()} but could not ({a['code']}).")
    if not done and not failed:
        lines.append("No booking changes were made.")
    # When a person took the call, the follow-up is theirs: don't also flag it for the queue.
    follow_up = (state.follow_up or unresolved) and call.status != CallStatus.TRANSFERRED
    if follow_up:
        lines.append("Follow-up required.")
    unanswered = [a["question"] for a in acts if a.get("tool") == "answer_question" and a.get("question")]
    if unanswered:
        lines.append("Could not answer: " + "; ".join(f'"{q}"' for q in unanswered[:3]) + ".")
    # A call marked "follow-up required" must always land in the staff queue. Previously only
    # unresolved calls created a task, so other flagged calls were shown as needing follow-up but
    # nobody was ever asked to do it.
    transferred_ok = call.status == CallStatus.TRANSFERRED
    has_task = db.scalar(
        select(func.count())
        .select_from(FollowUpTask)
        .where(FollowUpTask.business_id == call.business_id, FollowUpTask.call_id == call.id)
    )
    if follow_up and not transferred_ok and not has_task:
        title = (
            "Caller asked something the AI couldn't answer"
            if unanswered
            else "Review unresolved AI call"
            if unresolved
            else "Review AI call"
        )
        details = (
            "Unanswered: " + "; ".join(unanswered[:5])
            if unanswered
            else "The AI receptionist flagged this call for a person to review."
        )
        create_task(
            db, call, TaskType.REVIEW, title, details, {"outcome": call.outcome, "unanswered": unanswered}
        )
    db.add(
        CallSummary(
            business_id=call.business_id,
            call_id=call.id,
            summary=" ".join(lines),
            intent=primary,
            outcome=call.outcome,
            actions_performed=[a["tool"] for a in done],
            follow_up_required=follow_up,
            generated_by="deterministic",
        )
    )
    meter(db, call.business_id, "call_seconds", call.duration_seconds or 0, f"call:{call.id}")
    if call.customer_id:
        db.execute(
            update(BusinessCustomer)
            .where(
                BusinessCustomer.business_id == call.business_id,
                BusinessCustomer.customer_id == call.customer_id,
                BusinessCustomer.location_id == call.location_id,
            )
            .values(total_calls=BusinessCustomer.total_calls + 1, last_interaction_at=now)
        )
    record_audit(
        db,
        business_id=call.business_id,
        actor_type="system",
        actor_id=call.provider,
        action="call.ended",
        entity_type="call",
        entity_id=call.id,
        details={"outcome": call.outcome, "duration": call.duration_seconds},
    )


def close_stale_calls(max_idle_minutes: int = 15, now: datetime | None = None) -> int:
    """End calls left "in progress" with no activity (caller hung up without a status event, a
    closed browser tab, a lost webhook). Without this they would show as live calls for ever and
    never get a summary or a review task. Run periodically by the worker."""
    cutoff = (now or datetime.now(UTC)) - timedelta(minutes=max_idle_minutes)
    with system_session() as db:
        stale = db.execute(
            select(Call.id, Call.business_id)
            .where(Call.status == CallStatus.IN_PROGRESS, Call.updated_at < cutoff)
            .limit(200)
        ).all()
    closed = 0
    for call_id, business_id in stale:
        with tenant_session(business_id) as db:
            call = get_call(db, business_id, call_id)
            if call is None or call.status != CallStatus.IN_PROGRESS:
                continue
            last_activity = call.updated_at
            _append(db, call, Speaker.SYSTEM, "Call closed automatically after inactivity.")
            # Duration = until the caller's last activity, not until the sweep ran (that skewed averages).
            end_call(db, call, ended_at=last_activity)
            db.commit()
            closed += 1
    return closed
