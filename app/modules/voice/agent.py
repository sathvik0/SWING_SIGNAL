"""Dialogue policy for the AI receptionist.

The policy is a deterministic, vertical-agnostic state machine. Language
understanding (rules or an LLM) only proposes an `NLUResult`; the policy decides
which backend tool to call, and *only after explicit caller confirmation* for
state-changing actions. Success is announced only when the engine returns
`ok=True`, so the agent cannot claim a booking that does not exist.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from app.models import BusinessLocation
from app.modules.reservations.engine import reservation_out
from app.modules.reservations.schemas import ErrorCode, OperationResult, SlotOut
from app.modules.tenancy.schemas import WEEKDAYS
from app.modules.tenancy.service import BusinessConfig
from app.modules.voice.nlu import NLU, Expecting, NLUContext, NLUResult, TimeEntity
from app.modules.voice.responses import (
    join_or,
    spoken_code,
    spoken_party,
    spoken_time,
    spoken_when,
    t,
)
from app.modules.voice.tools import VoiceTools

_REPEAT = re.compile(r"what|sorry|pardon|come again|repeat( that)?|say (that|it) again|excuse me|huh")
_ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "last": -1}


@dataclass
class DialogueState:
    intent: str | None = None  # book | modify | cancel
    date: str | None = None
    time: dict[str, Any] | None = None
    party_size: int | None = None
    name: str | None = None
    phone: str | None = None  # asked for only when the call has no caller ID
    code: str | None = None
    new_date: str | None = None
    new_time: dict[str, Any] | None = None
    new_party_size: int | None = None
    reservation_id: str | None = None
    verify_attempts: int = 0
    pending: dict[str, Any] | None = None
    expecting: Expecting = None
    offered: list[str] = field(default_factory=list)
    misunderstandings: int = 0
    stalls: int = 0  # consecutive turns that changed nothing
    intents_seen: list[str] = field(default_factory=list)
    completed: list[str] = field(default_factory=list)
    verified_ids: list[str] = field(default_factory=list)
    last_prompt: str | None = None
    last_unanswered: str | None = None  # the caller's last question we could not answer
    otp_pending: bool = False  # verifying by SMS code instead of the confirmation code
    otp_sent: bool = False
    otp_attempts: int = 0
    candidates: list[str] = field(default_factory=list)  # verified reservation ids to choose from
    turns: int = 0
    ended: bool = False
    transferred: bool = False
    follow_up: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> DialogueState:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})

    def reset_task(self) -> None:
        keep_name, keep_verified, keep_phone = self.name, self.verified_ids, self.phone
        for f in (
            "intent",
            "date",
            "time",
            "party_size",
            "code",
            "new_date",
            "new_time",
            "new_party_size",
            "reservation_id",
            "pending",
            "expecting",
        ):
            setattr(self, f, None)
        self.verify_attempts, self.offered = 0, []
        self.otp_pending, self.otp_sent, self.otp_attempts, self.candidates = False, False, 0, []
        self.name, self.verified_ids, self.phone = keep_name, keep_verified, keep_phone


@dataclass
class TurnResult:
    text: str
    ended: bool = False
    transferred: bool = False


class ReceptionistAgent:
    def __init__(
        self,
        *,
        tools: VoiceTools,
        config: BusinessConfig,
        location: BusinessLocation,
        nlu: NLU,
        state: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> None:
        self.tools, self.config, self.location, self.nlu = tools, config, location, nlu
        self.tz = ZoneInfo(location.timezone)
        self.now = (now or datetime.now(UTC)).astimezone(self.tz)
        self.s = DialogueState.from_dict(state)
        self.lang = config.agent.language
        self.noun = config.booking.booking_noun
        self._answered = False  # set when this turn answered an information question
        self.last_nlu: NLUResult | None = None
        self.last_context: NLUContext | None = None

    # ------------------------------------------------------------------ public
    def greeting(self) -> str:
        a = self.config.agent
        recording = f" {a.recording_notice}" if a.record_calls else ""
        return t(
            "greeting",
            self.lang,
            greeting=a.greeting.format(business_name=self.config.business.name),
            disclosure=a.ai_disclosure,
            recording=recording,
        )

    def state(self) -> dict[str, Any]:
        self.s.verified_ids = sorted(str(x) for x in self.tools.verified)
        return asdict(self.s)

    def _progress(self) -> tuple[Any, ...]:
        s = self.s
        return (
            s.intent, s.date, str(s.time), s.party_size, s.name, s.phone, s.code, s.new_date, str(s.new_time),
            s.new_party_size, s.reservation_id, s.pending is None, len(s.completed), s.verify_attempts,
            s.expecting, s.follow_up, s.otp_pending, s.otp_sent, s.otp_attempts, tuple(s.candidates),
        )  # fmt: skip

    def handle(self, text: str) -> TurnResult:
        """One caller turn. Wraps the policy with a stall guard: if consecutive turns make no
        progress (the same question keeps being asked), offer a person instead of looping."""
        before = self._progress()
        self._answered = False
        result = self._handle(text)
        s = self.s
        if result.ended or self._answered or self._progress() != before:
            s.stalls = 0
            return result
        s.stalls += 1
        if s.stalls >= self.config.agent.escalate_after_misunderstandings and s.expecting != "offer_human":
            s.stalls = 0
            s.follow_up = True
            return self._say(t("offer_human", self.lang), expecting="offer_human")
        return result

    def _handle(self, text: str) -> TurnResult:
        s = self.s
        s.turns += 1
        text = (text or "").strip()[:1000]
        self.last_context = NLUContext(
            today=self.now.date(), expecting=s.expecting, active_intent=s.intent, language=self.lang
        )
        nlu = self.nlu.parse(text, self.last_context)
        self.last_nlu = nlu
        if nlu.intent not in ("unknown", "provide_info", "goodbye") and nlu.intent not in s.intents_seen:
            s.intents_seen.append(nlu.intent)
        has_info = any(
            getattr(nlu, f) is not None
            for f in (
                "date",
                "time",
                "party_size",
                "new_date",
                "new_time",
                "new_party_size",
                "confirmation_code",
                "phone",
            )
        )

        if nlu.intent == "speak_to_human":
            return self._transfer("Caller asked to speak to a person.")
        if nlu.intent == "callback":
            self.tools.execute("request_callback", {"reason": f"Caller requested a callback: {text[:300]}"})
            s.follow_up = True
            return self._say(t("callback", self.lang), expecting="anything_else")

        if s.expecting == "offer_human":
            if nlu.affirm:
                return self._transfer(
                    f"Caller asked: {s.last_unanswered}"
                    if s.last_unanswered
                    else "The AI receptionist could not help with the caller's request."
                )
            if nlu.deny and not has_info:
                s.misunderstandings = 0
                if s.intent:  # they would rather continue with the assistant: pick the task back up
                    s.expecting = None
                    return self._step()
                return self._say(t("anything_else", self.lang), expecting="anything_else")

        if s.expecting == "confirm" and s.pending:
            if nlu.affirm and not has_info:
                return self._execute_pending()
            if nlu.deny and not has_info:
                action = s.pending["action"]
                s.pending = None
                if action == "cancel":
                    s.reset_task()
                    return self._say(t("kept", self.lang), expecting="anything_else")
                return self._say(
                    t("change_what", self.lang), expecting="change" if s.intent == "modify" else None
                )
            s.pending = None  # new information supersedes the pending proposal

        if (
            s.expecting == "anything_else"
            and (nlu.deny or nlu.intent == "goodbye")
            and nlu.intent not in ("book", "modify", "cancel")
        ):
            return self._end()
        if nlu.intent == "goodbye" and not has_info:
            return self._end()

        if _REPEAT.fullmatch(text.lower().strip(" ?.!")):
            self._answered = True  # "sorry?" / "what?" asks us to say it again, it is not a new request
            return self._say(s.last_prompt or t("how_can_i_help", self.lang), s.expecting)
        if nlu.intent == "thanks" and not has_info:
            if s.expecting == "anything_else" or (s.intent is None and s.turns > 1):
                return self._end()
            self._answered = True
            return self._say(self._p(t("welcome", self.lang), s.last_prompt or ""), s.expecting)
        if nlu.intent == "question_opener":
            self._answered = True
            s.misunderstandings = 0
            return self._say(t("what_to_know", self.lang), expecting=None)
        if nlu.intent == "greeting" and not has_info:
            self._answered = True
            follow = s.last_prompt if (s.intent and s.last_prompt) else t("how_can_i_help", self.lang)
            return self._say(self._p(t("hello", self.lang), follow), s.expecting)
        if (
            s.expecting == "code"
            and nlu.confirmation_code is None
            and re.search(
                r"\b(don'?t|do not|no|forgot|forgotten|lost|can'?t|cannot|not sure)\b", text.lower()
            )
        ):
            if self.config.agent.sms_verification_enabled:
                s.otp_pending, s.code = True, None
                return self._verify_then("")
            # Without the code we cannot verify the caller: hand over rather than keep asking.
            s.follow_up = True
            return self._say(t("no_code", self.lang, noun=self.noun), expecting="offer_human")
        if (
            s.expecting == "otp"
            and nlu.confirmation_code is None
            and re.search(
                r"\b(didn'?t|did not|haven'?t|not|no)\b.*\b(get|got|receive|received|come|arrive)|\bresend|send (it )?again",
                text.lower(),
            )
        ):
            s.otp_sent = False  # resend (send_code enforces the hourly limit)
            return self._verify_then("")
        if s.expecting == "pick" and s.candidates:
            return self._pick_candidate(nlu, text)

        prefix = ""
        if nlu.intent == "ask_hours":
            prefix = self._hours_answer()
        elif nlu.intent == "ask_cancellation_policy":
            self.tools._log("answer_cancellation_policy", True, "OK")
            prefix = self.config.cancellation.policy_text
        elif nlu.intent == "ask_location":
            prefix = self._location_answer()
        elif nlu.intent == "question" and not has_info:
            answer = self.tools.execute("answer_question", {"question": text[:500]})
            if answer is None:
                if s.intent and s.expecting and s.expecting != "anything_else" and s.last_prompt:
                    # Mid-task: admit we don't know, then carry on with the question we were asking.
                    self._answered = True
                    base = s.last_prompt.removeprefix(t("kb_unknown_short", self.lang)).strip()
                    return self._say(f"{t('kb_unknown_short', self.lang)} {base}", s.expecting)
                s.follow_up = True
                s.last_unanswered = text[:200]
                return self._say(t("kb_unknown", self.lang), expecting="offer_human")
            prefix = t("kb_answer", self.lang, answer=answer)

        if nlu.intent in ("book", "modify", "cancel") and nlu.intent != s.intent:
            s.reset_task()
            s.intent = nlu.intent
        self._merge(nlu, text)

        if prefix:
            self._answered = True
            s.misunderstandings = 0
            if s.intent is None:
                return self._say(f"{prefix} {t('anything_else', self.lang)}", expecting="anything_else")
            return self._step(prefix)

        if s.intent is None:
            if any([nlu.date, nlu.time, nlu.party_size]):
                s.intent = "book"
            else:
                s.misunderstandings += 1
                if s.misunderstandings >= self.config.agent.escalate_after_misunderstandings:
                    s.follow_up = True
                    return self._say(t("offer_human", self.lang), expecting="offer_human")
                return self._say(
                    t("clarify", self.lang, noun=self.noun, business=self.config.business.name),
                    expecting=None,
                )
        s.misunderstandings = 0
        return self._step()

    # ------------------------------------------------------------------ slot handling
    def _merge(self, nlu: NLUResult, text: str) -> None:
        s = self.s
        low = text.lower()
        # Choosing one of the offered alternatives ("the first one", "8 pm works")
        if s.offered:
            for word, idx in _ORDINALS.items():
                if re.search(rf"\b{word}\b", low):
                    chosen = datetime.fromisoformat(s.offered[idx]).astimezone(self.tz)
                    te = {"hour": chosen.hour, "minute": chosen.minute, "ambiguous": False}
                    if s.intent == "modify":
                        s.new_time, s.new_date = te, chosen.date().isoformat()
                    else:
                        s.time, s.date = te, chosen.date().isoformat()
                    s.offered = []
                    return
        # am/pm clarification
        target = "new_time" if s.intent == "modify" else "time"
        cur = getattr(s, target)
        if (
            cur
            and cur.get("ambiguous")
            and s.expecting in ("time", "change")
            and not (nlu.time or nlu.new_time)
        ):
            if re.search(r"\b(pm|p\.m|evening|night|afternoon|dinner)\b", low):
                setattr(s, target, {**cur, "hour": cur["hour"] % 12 + 12, "ambiguous": False})
            elif re.search(r"\b(am|a\.m|morning|lunch)\b", low):
                setattr(s, target, {**cur, "hour": cur["hour"] % 12, "ambiguous": False})

        def tdump(te: TimeEntity | None) -> dict[str, Any] | None:
            return te.model_dump() if te else None

        if s.intent == "modify":
            s.date = nlu.date.isoformat() if nlu.date else s.date
            s.time = tdump(nlu.time) or s.time
            if nlu.new_date:
                s.new_date = nlu.new_date.isoformat()
            if nlu.new_time:
                s.new_time = tdump(nlu.new_time)
            if nlu.new_party_size:
                s.new_party_size = nlu.new_party_size
            elif nlu.party_size and s.reservation_id and s.expecting == "change":
                s.new_party_size = nlu.party_size
            if s.expecting == "change" and nlu.time and not nlu.new_time:
                s.new_time = tdump(nlu.time)
            if s.expecting == "change" and nlu.date and not nlu.new_date:
                s.new_date = nlu.date.isoformat()
        else:
            if nlu.date:
                s.date = nlu.date.isoformat()
            if nlu.time:
                s.time = tdump(nlu.time)
            if nlu.party_size:
                s.party_size = nlu.party_size
        if nlu.name:
            s.name = nlu.name
        if nlu.phone:
            s.phone = nlu.phone
        if nlu.confirmation_code:
            s.code = nlu.confirmation_code

    def _windows(self, on: date) -> list[tuple[time, time]]:
        windows, _, _ = self.tools.engine._windows(self.location, on)
        return [(a.timetz().replace(tzinfo=None), b.timetz().replace(tzinfo=None)) for a, b in windows]

    def _resolve_time(self, te: dict[str, Any], on: date) -> time | None:
        h, m = te["hour"], te.get("minute", 0)
        if not te.get("ambiguous"):
            return time(h, m)
        cands = [h % 12, h % 12 + 12] if h <= 12 else [h]
        inside = [c for c in cands if any(a <= time(c, m) < b for a, b in self._windows(on))]
        if len(inside) == 1:
            return time(inside[0], m)
        return None

    # ------------------------------------------------------------------ flows
    def _step(self, prefix: str = "") -> TurnResult:
        s = self.s
        if s.intent == "book":
            return self._book(prefix)
        if s.intent in ("modify", "cancel"):
            return self._verify_then(prefix)
        return self._say(f"{prefix} {t('anything_else', self.lang)}".strip(), expecting="anything_else")

    def _book(self, prefix: str) -> TurnResult:
        s = self.s
        if not s.date:
            return self._say(self._p(prefix, t("ask_date", self.lang, noun=self.noun)), expecting="date")
        on = date.fromisoformat(s.date)
        if not s.time:
            return self._say(self._p(prefix, t("ask_time", self.lang)), expecting="time")
        at = self._resolve_time(s.time, on)
        if at is None:
            h = s.time["hour"] % 12 or 12
            return self._say(self._p(prefix, t("ask_time_ampm", self.lang, hour=h)), expecting="time")
        if not s.party_size:
            return self._say(self._p(prefix, t("ask_party", self.lang)), expecting="party_size")
        # Check the slot before collecting personal details, so a caller is never asked for a name
        # and number for a time that turns out to be closed, full or too large.
        res = self.tools.execute(
            "check_availability",
            {"on_date": on.isoformat(), "party_size": s.party_size, "preferred_time": at.isoformat()},
        )
        when = spoken_when(datetime.combine(on, at, self.tz), self.now)
        if res.ok and not s.name:
            return self._say(self._p(prefix, t("ask_name", self.lang, noun=self.noun)), expecting="name")
        if res.ok and not self.tools.ctx.caller_phone and not s.phone:
            return self._say(self._p(prefix, t("ask_phone", self.lang, noun=self.noun)), expecting="phone")
        if res.ok:
            starts = datetime.combine(on, at, self.tz)
            s.pending = {
                "action": "create",
                "token": uuid.uuid4().hex[:16],
                "starts_at": starts.isoformat(),
                "party_size": s.party_size,
                "name": s.name,
                "phone": s.phone,
            }
            return self._say(
                self._p(
                    prefix,
                    t(
                        "confirm_create",
                        self.lang,
                        party=spoken_party(s.party_size),
                        when=when,
                        name=s.name,
                        noun=self.noun,
                    ),
                ),
                expecting="confirm",
            )
        return self._unavailable(prefix, res.code, res.message, when, res.alternatives, slot="time")

    def _unavailable(
        self, prefix: str, code: str, message: str, when: str, alternatives: list[SlotOut], slot: str
    ) -> TurnResult:
        s = self.s
        target_time = "new_time" if s.intent == "modify" else "time"
        target_date = "new_date" if s.intent == "modify" else "date"
        expecting: Expecting = "change" if s.intent == "modify" else "time"
        if code == ErrorCode.NO_SUITABLE_RESOURCE:
            # No table/room of that size exists: another time cannot help, a person can.
            if s.intent == "modify":
                s.new_party_size = None
            else:
                s.party_size = None
            s.follow_up = True
            return self._say(self._p(prefix, t("large_party", self.lang)), expecting="offer_human")
        if code == ErrorCode.UNAVAILABLE and alternatives:
            s.offered = [a.starts_at.isoformat() for a in alternatives]
            setattr(s, target_time, None)
            alts = join_or([spoken_time(a.starts_at.astimezone(self.tz)) for a in alternatives], self.lang)
            return self._say(
                self._p(prefix, t("unavailable_alts", self.lang, when=when, alts=alts)), expecting=expecting
            )
        if code in (ErrorCode.UNAVAILABLE, ErrorCode.CLOSED, ErrorCode.TOO_FAR_AHEAD, ErrorCode.INVALID_DATE):
            setattr(s, target_time, None)
            setattr(s, target_date, None)
            if code == ErrorCode.UNAVAILABLE:
                return self._say(
                    self._p(prefix, t("unavailable_none", self.lang, when=when)),
                    expecting="change" if s.intent == "modify" else "date",
                )
            return self._say(
                self._p(prefix, t("policy_problem", self.lang, message=message, what="date")),
                expecting="change" if s.intent == "modify" else "date",
            )
        if code == ErrorCode.INVALID_PARTY_SIZE:
            if s.intent == "modify":
                s.new_party_size = None
            else:
                s.party_size = None
            return self._say(
                self._p(prefix, t("policy_problem", self.lang, message=message, what="number of people")),
                expecting="change" if s.intent == "modify" else "party_size",
            )
        setattr(s, target_time, None)
        return self._say(
            self._p(prefix, t("policy_problem", self.lang, message=message, what="time")), expecting=expecting
        )

    def _verify_then(self, prefix: str) -> TurnResult:
        s = self.s
        intro = ""
        if not s.reservation_id and s.otp_pending:
            return self._verify_by_sms(prefix)
        if not s.reservation_id:
            if not s.code:
                return self._say(self._p(prefix, t("ask_code", self.lang, noun=self.noun)), expecting="code")
            res = self.tools.execute("find_reservation", {"confirmation_code": s.code, "caller_name": s.name})
            if not res.ok:
                if not s.name:
                    return self._say(
                        self._p(prefix, t("ask_verify_name", self.lang, noun=self.noun)), expecting="name"
                    )
                s.verify_attempts += 1
                s.code = None
                if s.verify_attempts >= self.config.agent.max_verification_attempts:
                    s.follow_up = True
                    out = self._transfer("Caller could not be verified for a reservation change.")
                    return TurnResult(
                        text=f"{t('verify_exhausted', self.lang, noun=self.noun)} {out.text}",
                        ended=out.ended,
                        transferred=out.transferred,
                    )
                s.name = None
                return self._say(
                    self._p(prefix, t("verify_failed", self.lang, noun=self.noun)), expecting="code"
                )
            r = res.reservation
            s.reservation_id = str(r.id)
            intro = t(
                "found_reservation",
                self.lang,
                noun=self.noun,
                party=spoken_party(r.party_size),
                when=spoken_when(r.starts_at.astimezone(self.tz), self.now),
            )
        prefix = self._p(prefix, intro)
        r = self.tools.engine.get_reservation(uuid.UUID(s.reservation_id))
        if r is None:
            s.reset_task()
            return self._say(t("action_failed", self.lang, message="reservation not found."), "anything_else")
        if r.status.value not in ("confirmed", "seated"):
            st = r.status.value
            s.reset_task()
            return self._say(
                self._p(prefix, t("not_active", self.lang, noun=self.noun, status=st)),
                expecting="anything_else",
            )
        if s.intent == "cancel":
            return self._propose_cancel(prefix, r)
        return self._propose_modify(prefix, r)

    # ------------------------------------------------------------------ SMS verification
    def _verify_by_sms(self, prefix: str) -> TurnResult:
        s = self.s
        if not s.otp_sent:
            if not self.tools.ctx.caller_phone and not s.phone:
                return self._say(self._p(prefix, t("ask_booking_phone", self.lang, noun=self.noun)), "phone")
            res = self.tools.execute("send_verification_code", {"phone": s.phone})
            if res.reason == "throttled":
                s.otp_pending, s.follow_up = False, True
                return self._say(self._p(prefix, t("otp_throttled", self.lang)), expecting="offer_human")
            s.otp_sent = True
            # Same words whether or not a code went out, so callers can't probe who has a booking.
            key = "otp_sent_caller_id" if self.tools.ctx.caller_phone else "otp_sent_number"
            return self._say(self._p(prefix, t(key, self.lang, noun=self.noun)), expecting="otp")
        if not s.code:
            return self._say(self._p(prefix, t("otp_ask", self.lang)), expecting="otp")
        found = self.tools.execute("check_verification_code", {"code": s.code})
        s.code = None
        if found is None:
            s.otp_attempts += 1
            if s.otp_attempts >= 3:
                s.otp_pending, s.follow_up = False, True
                return self._say(self._p(prefix, t("otp_failed_final", self.lang)), expecting="offer_human")
            return self._say(self._p(prefix, t("otp_wrong", self.lang)), expecting="otp")
        s.otp_pending = False
        if not found:
            s.reset_task()
            return self._say(t("otp_no_booking", self.lang, noun=self.noun), expecting="anything_else")
        if len(found) == 1:
            return self._use_reservation(prefix, found[0])
        s.candidates = [str(r.id) for r in found[:4]]
        options = join_or(
            [spoken_when(r.starts_at.astimezone(self.tz), self.now) for r in found[:4]], self.lang
        )
        return self._say(
            self._p(prefix, t("otp_pick", self.lang, n=len(found[:4]), noun=self.noun, options=options)),
            expecting="pick",
        )

    def _pick_candidate(self, nlu: NLUResult, text: str) -> TurnResult:
        s = self.s
        rows = [
            r
            for r in (self.tools.engine.get_reservation(uuid.UUID(i)) for i in s.candidates)
            if r is not None
        ]
        low = text.lower()
        chosen = None
        for word, idx in _ORDINALS.items():
            if re.search(rf"\b{word}\b", low) and -len(rows) <= idx < len(rows):
                chosen = rows[idx]
        if chosen is None and (nlu.date or nlu.time):
            for r in rows:
                local = r.starts_at.astimezone(self.tz)
                if (nlu.date is None or nlu.date == local.date()) and (
                    nlu.time is None or nlu.time.hour % 12 == local.hour % 12
                ):
                    chosen = r
                    break
        if chosen is None:
            return self._say(s.last_prompt or t("how_can_i_help", self.lang), expecting="pick")
        s.candidates = []
        return self._use_reservation("", reservation_out(chosen))

    def _use_reservation(self, prefix: str, r: Any) -> TurnResult:
        s = self.s
        s.reservation_id = str(r.id)
        intro = t(
            "found_reservation",
            self.lang,
            noun=self.noun,
            party=spoken_party(r.party_size),
            when=spoken_when(r.starts_at.astimezone(self.tz), self.now),
        )
        return self._verify_then(self._p(prefix, intro))

    def _propose_modify(self, prefix: str, r: Any) -> TurnResult:
        s = self.s
        current = r.starts_at.astimezone(self.tz)
        if not (s.new_date or s.new_time or s.new_party_size):
            return self._say(self._p(prefix, t("ask_change", self.lang)), expecting="change")
        on = date.fromisoformat(s.new_date) if s.new_date else current.date()
        if s.new_time:
            at = self._resolve_time(s.new_time, on)
            if at is None:
                h = s.new_time["hour"] % 12 or 12
                return self._say(self._p(prefix, t("ask_time_ampm", self.lang, hour=h)), expecting="change")
        else:
            at = current.time()
        party = s.new_party_size or r.party_size
        new_start = datetime.combine(on, at, self.tz)
        if new_start == current and party == r.party_size:
            s.new_date = s.new_time = s.new_party_size = None
            return self._say(self._p(prefix, t("ask_change", self.lang)), expecting="change")
        res = self.tools.execute(
            "check_availability",
            {
                "on_date": on.isoformat(),
                "party_size": party,
                "preferred_time": at.isoformat(),
                "exclude_reservation_id": str(r.id),
            },
        )
        when_new = spoken_when(new_start, self.now)
        if res.ok:
            s.pending = {
                "action": "modify",
                "token": uuid.uuid4().hex[:16],
                "reservation_id": str(r.id),
                "starts_at": new_start.isoformat(),
                "party_size": party,
            }
            return self._say(
                self._p(
                    prefix,
                    t(
                        "confirm_modify",
                        self.lang,
                        party_new=spoken_party(party),
                        when_new=when_new,
                        noun=self.noun,
                        when_old=spoken_when(current, self.now),
                    ),
                ),
                expecting="confirm",
            )
        return self._unavailable(prefix, res.code, res.message, when_new, res.alternatives, slot="new_time")

    def _propose_cancel(self, prefix: str, r: Any) -> TurnResult:
        s = self.s
        a = self.tools.engine.cancellation_assessment(r)
        if not a["allowed"]:
            self.tools.execute(
                "request_callback",
                {"reason": f"Caller wants to cancel reservation {r.confirmation_code} after start time."},
            )
            s.follow_up = True
            s.reset_task()
            return self._say(
                self._p(prefix, t("past_cutoff", self.lang, noun=self.noun)), expecting="anything_else"
            )
        policy = (
            t("cancel_late", self.lang, fee=a["fee_text"])
            if a["late"] and a["fee_text"]
            else t("cancel_free", self.lang, noun=self.noun)
        )
        s.pending = {"action": "cancel", "token": uuid.uuid4().hex[:16], "reservation_id": str(r.id)}
        return self._say(
            self._p(
                prefix,
                t(
                    "confirm_cancel",
                    self.lang,
                    policy=policy,
                    noun=self.noun,
                    party=spoken_party(r.party_size),
                    when=spoken_when(r.starts_at.astimezone(self.tz), self.now),
                ),
            ),
            expecting="confirm",
        )

    def _execute_pending(self) -> TurnResult:
        s = self.s
        p = s.pending or {}
        s.pending = None
        action = p.get("action")
        res: OperationResult
        if action == "create":
            res = self.tools.execute(
                "create_reservation",
                {
                    "starts_at": p["starts_at"],
                    "party_size": p["party_size"],
                    "customer_name": p["name"],
                    "customer_phone": p.get("phone"),
                    "request_token": p.get("token"),
                },
            )
            if res.ok and res.reservation:
                r = res.reservation
                s.completed.append("reservation_created")
                s.reset_task()
                return self._say(
                    t(
                        "created",
                        self.lang,
                        noun=self.noun,
                        party=spoken_party(r.party_size),
                        when=spoken_when(r.starts_at.astimezone(self.tz), self.now),
                        code_spoken=spoken_code(r.confirmation_code),
                    ),
                    expecting="anything_else",
                )
        elif action == "modify":
            res = self.tools.execute(
                "modify_reservation",
                {
                    "reservation_id": p["reservation_id"],
                    "starts_at": p["starts_at"],
                    "party_size": p["party_size"],
                    "request_token": p.get("token"),
                },
            )
            if res.ok and res.reservation:
                r = res.reservation
                s.completed.append("reservation_modified")
                s.reset_task()
                return self._say(
                    t(
                        "modified",
                        self.lang,
                        noun=self.noun,
                        party=spoken_party(r.party_size),
                        when=spoken_when(r.starts_at.astimezone(self.tz), self.now),
                    ),
                    expecting="anything_else",
                )
        elif action == "cancel":
            res = self.tools.execute(
                "cancel_reservation", {"reservation_id": p["reservation_id"], "request_token": p.get("token")}
            )
            if res.ok and res.reservation:
                s.completed.append("reservation_cancelled")
                when = spoken_when(res.reservation.starts_at.astimezone(self.tz), self.now)
                s.reset_task()
                return self._say(
                    t("cancelled", self.lang, noun=self.noun, when=when), expecting="anything_else"
                )
        else:
            return self._say(t("anything_else", self.lang), expecting="anything_else")

        # Failure paths: never claim success.
        if res.code == ErrorCode.PAST_CUTOFF:
            self.tools.execute(
                "request_callback", {"reason": f"Agent could not {action} reservation: past cutoff"}
            )
            s.follow_up = True
            s.reset_task()
            return self._say(t("past_cutoff", self.lang, noun=self.noun), expecting="anything_else")
        if res.code == ErrorCode.UNAVAILABLE:
            start = datetime.fromisoformat(p["starts_at"]).astimezone(self.tz)
            return self._unavailable(
                "", res.code, res.message, spoken_when(start, self.now), res.alternatives, slot="time"
            )
        s.follow_up = True
        s.reset_task()
        return self._say(
            t("action_failed", self.lang, message=res.message) + " " + t("anything_else", self.lang),
            expecting="anything_else",
        )

    # ------------------------------------------------------------------ info answers
    def _hours_answer(self) -> str:
        parts = []
        hours = self.location.operating_hours or {}
        names = {
            "mon": "Monday",
            "tue": "Tuesday",
            "wed": "Wednesday",
            "thu": "Thursday",
            "fri": "Friday",
            "sat": "Saturday",
            "sun": "Sunday",
        }
        for d in WEEKDAYS:
            w = hours.get(d) or []
            desc = (
                " and ".join(
                    f"{spoken_time(datetime.combine(self.now.date(), time.fromisoformat(a)))} to "
                    f"{spoken_time(datetime.combine(self.now.date(), time.fromisoformat(b)))}"
                    for a, b in w
                )
                or "closed"
            )
            parts.append((names[d], desc))
        # Compress identical days
        if len({p[1] for p in parts}) == 1:
            summary = f"every day, {parts[0][1]}"
        else:
            summary = "; ".join(f"{d} {h}" for d, h in parts)
        self.tools._log("answer_hours", True, "OK")
        return t("hours", self.lang, location=self.location.name, hours=summary)

    def _location_answer(self) -> str:
        self.tools._log("answer_location", True, "OK")
        maps = " I can also send you a map link by message." if self.location.google_maps_url else ""
        return t("location", self.lang, address=self.location.address or self.location.name, maps=maps)

    # ------------------------------------------------------------------ helpers
    def _transfer(self, reason: str) -> TurnResult:
        res = self.tools.execute("transfer_to_human", {"reason": reason})
        if res.transferred:
            self.s.transferred = True
            self.s.ended = True
            return TurnResult(text=t("transferring", self.lang), ended=True, transferred=True)
        self.s.follow_up = True
        if res.after_hours:
            when = (
                spoken_when(res.next_open.astimezone(self.tz), self.now)
                if res.next_open
                else t("next_opening_unknown", self.lang)
            )
            return self._say(
                t("after_hours", self.lang, when=when) + " " + t("anything_else", self.lang),
                expecting="anything_else",
            )
        return self._say(
            t("transfer_failed", self.lang) + " " + t("anything_else", self.lang), expecting="anything_else"
        )

    def _end(self) -> TurnResult:
        self.s.ended = True
        self.s.expecting = None
        return TurnResult(text=t("goodbye", self.lang, business=self.config.business.name), ended=True)

    def _say(self, text: str, expecting: Expecting) -> TurnResult:
        self.s.expecting = expecting
        self.s.last_prompt = text
        return TurnResult(text=text)

    @staticmethod
    def _p(prefix: str, text: str) -> str:
        return f"{prefix} {text}".strip() if prefix else text
