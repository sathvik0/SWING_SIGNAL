"""Backend tools available to the voice agent.

Security model
--------------
* The executor is constructed with a `ToolContext` derived server-side from the
  dialed phone number (business, location, call, caller ID). Tool arguments can
  never select a tenant: every argument model uses `extra="forbid"`, so a
  `business_id` (or any other unexpected field) injected by an LLM or by a
  crafted utterance is rejected before execution.
* Tools call the reservation engine; they never touch tables directly, and the
  agent actor has no override privileges.
* Every invocation is appended to `call.actions` for the dashboard/audit trail.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.models import Call
from app.modules.handoff.service import HandoffResult, request_callback, transfer_to_human
from app.modules.knowledge.service import search as kb_search
from app.modules.reservations.engine import ReservationEngine, reservation_out
from app.modules.reservations.schemas import (
    Actor,
    AvailabilityQuery,
    AvailabilityResult,
    CancelReservationIn,
    CreateReservationIn,
    CustomerIn,
    ModifyReservationIn,
    OperationResult,
    ReservationOut,
)
from app.modules.tenancy.service import BusinessConfig
from app.modules.verification.service import SendResult, check_code, send_code


@dataclass(frozen=True)
class ToolContext:
    business_id: uuid.UUID
    location_id: uuid.UUID
    call_id: uuid.UUID
    caller_phone: str | None


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CheckAvailabilityArgs(_Args):
    on_date: date
    party_size: int = Field(ge=1, le=500)
    preferred_time: time | None = None
    exclude_reservation_id: uuid.UUID | None = None


class _ConfirmedArgs(_Args):
    # One token per caller-confirmed proposal. It scopes the idempotency key to that single
    # confirmation, so a retry of the same "yes" is deduplicated but a later, separately confirmed
    # request with identical details (book -> cancel -> book again) is executed for real.
    request_token: str | None = Field(default=None, pattern=r"^[0-9a-f]{8,32}$")


class CreateReservationArgs(_ConfirmedArgs):
    starts_at: datetime
    party_size: int = Field(ge=1, le=500)
    customer_name: str = Field(min_length=1, max_length=120)
    # Used only when the call has no caller ID (withheld number).
    customer_phone: str | None = Field(default=None, max_length=24)


class FindReservationArgs(_Args):
    confirmation_code: str = Field(pattern=r"^\d{6}$")
    caller_name: str | None = Field(default=None, max_length=120)


class ModifyReservationArgs(_ConfirmedArgs):
    reservation_id: uuid.UUID
    starts_at: datetime | None = None
    party_size: int | None = Field(default=None, ge=1, le=500)


class CancelReservationArgs(_ConfirmedArgs):
    reservation_id: uuid.UUID
    reason: str | None = Field(default=None, max_length=255)


class SendVerificationArgs(_Args):
    # Only used when the call has no caller ID. The code still goes to this number only if a
    # customer with a live booking already has it on file.
    phone: str | None = Field(default=None, max_length=24)


class CheckVerificationArgs(_Args):
    code: str = Field(pattern=r"^\d{6}$")


class AnswerQuestionArgs(_Args):
    question: str = Field(min_length=1, max_length=500)


class HandoffArgs(_Args):
    reason: str = Field(min_length=1, max_length=500)


class ToolError(Exception):
    pass


class VoiceTools:
    def __init__(self, db: Session, ctx: ToolContext, call: Call, config: BusinessConfig) -> None:
        self.db, self.ctx, self.call, self.config = db, ctx, call, config
        self.engine = ReservationEngine(db, ctx.business_id, config=config)
        self.actor = Actor(type="agent", id=f"call:{ctx.call_id}")
        # Reservations this caller has *verified* during this call; modify/cancel are restricted to these.
        self.verified: set[uuid.UUID] = {
            uuid.UUID(x) for x in (call.dialogue_state or {}).get("verified_ids", [])
        }

    # ------------------------------------------------------------------ dispatcher
    def execute(self, name: str, raw_args: dict[str, Any]) -> Any:
        """Validated entry point (also the surface an LLM function-calling loop would use)."""
        spec: dict[str, tuple[type[_Args], Callable[[Any], Any]]] = {
            "check_availability": (CheckAvailabilityArgs, self.check_availability),
            "create_reservation": (CreateReservationArgs, self.create_reservation),
            "find_reservation": (FindReservationArgs, self.find_reservation),
            "modify_reservation": (ModifyReservationArgs, self.modify_reservation),
            "cancel_reservation": (CancelReservationArgs, self.cancel_reservation),
            "answer_question": (AnswerQuestionArgs, self.answer_question),
            "send_verification_code": (SendVerificationArgs, self.send_verification_code),
            "check_verification_code": (CheckVerificationArgs, self.check_verification_code),
            "transfer_to_human": (HandoffArgs, self.transfer_to_human),
            "request_callback": (HandoffArgs, self.request_callback),
        }
        if name not in spec:
            self._log(name, False, "UNKNOWN_TOOL")
            raise ToolError(f"unknown tool {name}")
        model, fn = spec[name]
        try:
            args = model.model_validate(raw_args)
        except ValidationError as exc:
            self._log(name, False, "INVALID_ARGUMENTS")
            raise ToolError("invalid tool arguments") from exc
        return fn(args)

    def _log(self, tool: str, ok: bool, code: str, **extra: Any) -> None:
        entry = {"tool": tool, "ok": ok, "code": code, "at": datetime.now(UTC).isoformat(), **extra}
        self.call.actions = [*(self.call.actions or []), entry]

    # ------------------------------------------------------------------ tools
    def check_availability(self, a: CheckAvailabilityArgs) -> AvailabilityResult:
        res = self.engine.check_availability(
            AvailabilityQuery(
                location_id=self.ctx.location_id,
                on_date=a.on_date,
                party_size=a.party_size,
                preferred_time=a.preferred_time,
                exclude_reservation_id=a.exclude_reservation_id,
            )
        )
        self._log(
            "check_availability",
            res.ok,
            res.code,
            on_date=a.on_date.isoformat(),
            time=a.preferred_time.isoformat() if a.preferred_time else None,
            party_size=a.party_size,
        )
        return res

    def create_reservation(self, a: CreateReservationArgs) -> OperationResult:
        phone = self.ctx.caller_phone or a.customer_phone
        if not phone:
            self._log("create_reservation", False, "NO_CALLER_ID")
            return OperationResult(
                ok=False, code="NO_CALLER_ID", message="I need a phone number for the booking."
            )
        cmd = CreateReservationIn(
            location_id=self.ctx.location_id,
            starts_at=a.starts_at,
            party_size=a.party_size,
            customer=CustomerIn(full_name=a.customer_name, phone=phone),
            source="voice",
            call_id=self.ctx.call_id,
        )
        key = self._key("create", a.request_token, f"{a.starts_at.isoformat()}:{a.party_size}")
        res = self.engine.create_reservation(cmd, self.actor, idempotency_key=key)
        if res.ok and res.reservation:
            self.verified.add(res.reservation.id)
            self.call.customer_id = res.reservation.customer_id
        self._log(
            "create_reservation",
            res.ok,
            res.code,
            reservation_id=str(res.reservation.id) if res.reservation else None,
            confirmation_code=res.reservation.confirmation_code if res.reservation else None,
        )
        return res

    def find_reservation(self, a: FindReservationArgs) -> OperationResult:
        r = self.engine.find_for_caller(a.confirmation_code, self.ctx.caller_phone, a.caller_name)
        if r is None:
            self._log("find_reservation", False, "VERIFICATION_FAILED")
            return OperationResult(
                ok=False, code="VERIFICATION_FAILED", message="Could not verify reservation."
            )
        self.verified.add(r.id)
        self.call.customer_id = r.customer_id
        self._log("find_reservation", True, "OK", reservation_id=str(r.id))
        return OperationResult(ok=True, code="OK", message="Verified.", reservation=reservation_out(r))

    def _key(self, action: str, token: str | None, fallback: str) -> str:
        return f"call:{self.ctx.call_id}:{action}:{token or fallback}"

    def _require_verified(self, tool: str, rid: uuid.UUID) -> OperationResult | None:
        if rid not in self.verified:
            self._log(tool, False, "NOT_VERIFIED", reservation_id=str(rid))
            return OperationResult(
                ok=False, code="FORBIDDEN", message="Reservation not verified for this caller."
            )
        return None

    def modify_reservation(self, a: ModifyReservationArgs) -> OperationResult:
        denied = self._require_verified("modify_reservation", a.reservation_id)
        if denied:
            return denied
        key = self._key("modify", a.request_token, f"{a.reservation_id}:{a.starts_at}:{a.party_size}")
        res = self.engine.modify_reservation(
            a.reservation_id,
            ModifyReservationIn(
                starts_at=a.starts_at, party_size=a.party_size, reason="caller request via AI receptionist"
            ),
            self.actor,
            idempotency_key=key,
        )
        self._log("modify_reservation", res.ok, res.code, reservation_id=str(a.reservation_id))
        return res

    def cancel_reservation(self, a: CancelReservationArgs) -> OperationResult:
        denied = self._require_verified("cancel_reservation", a.reservation_id)
        if denied:
            return denied
        res = self.engine.cancel_reservation(
            a.reservation_id,
            CancelReservationIn(reason=a.reason or "caller request via AI receptionist"),
            self.actor,
            idempotency_key=self._key("cancel", a.request_token, str(a.reservation_id)),
        )
        self._log("cancel_reservation", res.ok, res.code, reservation_id=str(a.reservation_id))
        return res

    def send_verification_code(self, a: SendVerificationArgs) -> SendResult:
        if not self.config.agent.sms_verification_enabled:
            self._log("send_verification_code", False, "DISABLED")
            return SendResult(False, "disabled")
        res = send_code(
            self.db,
            self.config,
            business_id=self.ctx.business_id,
            phone=self.ctx.caller_phone or a.phone,
            call_id=self.ctx.call_id,
        )
        self._log("send_verification_code", res.sent, res.reason.upper())
        return res

    def check_verification_code(self, a: CheckVerificationArgs) -> list[ReservationOut] | None:
        customer_id, reservations = check_code(
            self.db, business_id=self.ctx.business_id, call_id=self.ctx.call_id, code=a.code
        )
        if customer_id is None:
            self._log("check_verification_code", False, "VERIFICATION_FAILED")
            return None
        self.call.customer_id = customer_id
        for r in reservations:
            self.verified.add(r.id)  # the caller proved they hold the phone on these bookings
        self._log("check_verification_code", True, "OK", reservations=len(reservations))
        return [reservation_out(r) for r in reservations]

    def answer_question(self, a: AnswerQuestionArgs) -> str | None:
        hits = kb_search(self.db, self.ctx.business_id, a.question, limit=1, location_id=self.ctx.location_id)
        self._log(
            "answer_question",
            bool(hits),
            "OK" if hits else "NO_ANSWER",
            knowledge_id=str(hits[0].id) if hits else None,
            # Kept so owners can see which questions callers ask that the knowledge base can't answer.
            question=None if hits else a.question[:200],
        )
        return hits[0].content if hits else None

    def transfer_to_human(self, a: HandoffArgs) -> HandoffResult:
        res = transfer_to_human(self.db, self.config, self.call, a.reason)
        self._log(
            "transfer_to_human",
            res.transferred,
            "OK" if res.transferred else "TRANSFER_FAILED",
            task_id=res.task_id,
        )
        return res

    def request_callback(self, a: HandoffArgs) -> str:
        task = request_callback(self.db, self.call, a.reason)
        self._log("request_callback", True, "OK", task_id=str(task.id))
        return str(task.id)
