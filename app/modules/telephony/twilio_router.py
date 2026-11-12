"""Twilio webhooks: voice calls (TwiML) and SMS. Mounted under /api/v1.

Configure your Twilio number with:
  Voice "A call comes in"   -> POST {PUBLIC_BASE_URL}/api/v1/telephony/twilio/voice
  Voice status callback     -> POST {PUBLIC_BASE_URL}/api/v1/telephony/twilio/status
  Messaging "A message..."  -> POST {PUBLIC_BASE_URL}/api/v1/messaging/twilio/inbound
(`scripts/twilio_setup.py` does this for you.)
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import tenant_session
from app.models import Call, CallStatus, CallTranscript
from app.modules.handoff.service import dial_failed, transfer_target
from app.modules.notifications.worker import record_delivery_status
from app.modules.reminders.service import handle_inbound_sms
from app.modules.telephony import twilio as tw
from app.modules.tenancy.service import get_location, load_config
from app.modules.voice import orchestrator as orch

router = APIRouter(tags=["twilio"])
log = logging.getLogger(__name__)
XML = "application/xml"
MAX_SILENCES = 2


async def _verified_form(request: Request) -> dict[str, str]:
    if get_settings().telephony_provider != "twilio" and get_settings().sms_provider != "twilio":
        raise HTTPException(404, "Twilio is not enabled")
    form = {k: str(v) for k, v in (await request.form()).items()}
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    if not tw.is_valid(tw.public_url(path), form, request.headers.get("x-twilio-signature")):
        raise HTTPException(403, "Invalid Twilio signature")
    return form


def _xml(body: str) -> Response:
    return Response(content=body, media_type=XML)


def _find_call(db: Session, business_id: object, call_sid: str) -> Call | None:
    return db.scalar(
        select(Call)
        .where(Call.business_id == business_id, Call.provider == "twilio", Call.provider_call_id == call_sid)
        .with_for_update()
    )


@router.post("/telephony/twilio/voice")
async def voice(request: Request) -> Response:
    form = await _verified_form(request)
    routed = orch.route_number(form.get("To", ""))
    if routed is None:
        return _xml(tw.say_and_hangup("Sorry, this number is not in service."))
    with tenant_session(routed.business_id) as db:
        existing = _find_call(db, routed.business_id, form["CallSid"])
        if existing is not None:  # Twilio retried the webhook: replay the greeting
            greeting = (
                db.scalar(
                    select(CallTranscript.text)
                    .where(
                        CallTranscript.business_id == routed.business_id,
                        CallTranscript.call_id == existing.id,
                    )
                    .order_by(CallTranscript.sequence)
                    .limit(1)
                )
                or ""
            )
        else:
            _, greeting = orch.start_call(
                db, routed, provider="twilio", provider_call_id=form["CallSid"], from_number=form.get("From")
            )
            db.commit()
    return _xml(tw.twiml(tw.gather(greeting, "/api/v1/telephony/twilio/gather?silences=0")))


@router.post("/telephony/twilio/gather")
async def gather(request: Request, silences: int = 0) -> Response:
    form = await _verified_form(request)
    routed = orch.route_number(form.get("To", ""))
    if routed is None:
        return _xml(tw.say_and_hangup("Sorry, something went wrong. Goodbye."))
    speech = (form.get("SpeechResult") or "").strip()
    with tenant_session(routed.business_id) as db:
        call = _find_call(db, routed.business_id, form.get("CallSid", ""))
        if call is None or call.status != CallStatus.IN_PROGRESS:
            return _xml(tw.say_and_hangup("Goodbye."))
        if not speech:
            if silences + 1 >= MAX_SILENCES:
                orch.end_call(db, call)
                db.commit()
                return _xml(tw.say_and_hangup("I'm sorry, I can't hear you. Please call us again. Goodbye."))
            return _xml(
                tw.twiml(
                    tw.gather(
                        "Sorry, I didn't catch that. Are you still there?",
                        f"/api/v1/telephony/twilio/gather?silences={silences + 1}",
                    )
                )
            )
        out = orch.handle_turn(db, call, speech[:1000])
        if out.transferred:
            config = load_config(db, call.business_id)
            target = transfer_target(config, get_location(db, call.business_id, call.location_id))
            db.commit()
            if target:
                return _xml(tw.say_and_dial(out.text, target, "/api/v1/telephony/twilio/dial-status"))
        db.commit()
    if out.ended:
        return _xml(tw.say_and_hangup(out.text))
    return _xml(tw.twiml(tw.gather(out.text, "/api/v1/telephony/twilio/gather?silences=0")))


@router.post("/telephony/twilio/dial-status")
async def dial_status(request: Request) -> Response:
    form = await _verified_form(request)
    status = form.get("DialCallStatus", "")
    if status in ("completed", "answered"):
        return _xml(tw.twiml("<Hangup/>"))
    routed = orch.route_number(form.get("To", ""))
    if routed is not None:
        with tenant_session(routed.business_id) as db:
            call = _find_call(db, routed.business_id, form.get("CallSid", ""))
            if call is not None:
                dial_failed(db, call, status or "no-answer")
                db.commit()
    return _xml(
        tw.say_and_hangup(
            "I'm sorry, nobody from our team could pick up right now. "
            "I've asked them to call you back shortly. Goodbye."
        )
    )


@router.post("/telephony/twilio/status")
async def call_status(request: Request) -> dict[str, bool]:
    form = await _verified_form(request)
    if form.get("CallStatus") in ("completed", "busy", "failed", "no-answer", "canceled"):
        routed = orch.route_number(form.get("To", ""))
        if routed is not None:
            with tenant_session(routed.business_id) as db:
                call = _find_call(db, routed.business_id, form.get("CallSid", ""))
                if call is not None and call.ended_at is None:
                    orch.end_call(db, call)
                    db.commit()
    return {"ok": True}


@router.post("/messaging/twilio/inbound")
async def sms_inbound(request: Request) -> Response:
    form = await _verified_form(request)
    result = handle_inbound_sms(form.get("From", ""), form.get("Body", ""))
    log.info("sms.inbound", extra={"extra_fields": {"result": result}})
    return _xml(tw.twiml())  # replies (e.g. "cancelled") go out through the outbox


@router.post("/messaging/twilio/status")
async def sms_status(request: Request) -> dict[str, bool]:
    form = await _verified_form(request)
    mapping = {"delivered": "delivered", "read": "read", "failed": "failed", "undelivered": "failed"}
    status = mapping.get(form.get("MessageStatus", ""))
    if status:
        record_delivery_status(form.get("MessageSid", ""), status)
    return {"ok": True}
