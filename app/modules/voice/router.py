"""Browser voice simulator API and mock-telephony webhooks.

Both drive the same orchestrator. Speech-to-text and text-to-speech happen in
the browser for the simulator (Web Speech API); for real telephony the provider
media stream will be bridged to streaming STT/TTS adapters (milestone 3)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.config import get_settings
from app.core.phone import normalize_phone
from app.core.ratelimit import enforce
from app.db.session import tenant_session
from app.models import Call, CallStatus, CallTranscript
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.notifications.providers import read_simulated_inbox
from app.modules.telephony.providers import get_telephony
from app.modules.voice import orchestrator as orch

router = APIRouter(tags=["voice"])


class SimStartIn(BaseModel):
    to_number: str = Field(description="The business phone number being 'dialed'")
    caller_number: str = Field(description="Simulated caller ID")


class SimTurnIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    interrupted: bool = False


@router.post("/voice/simulator/calls", status_code=201)
def sim_start(body: SimStartIn, ctx: TenantContext = Depends(require(P.VOICE_SIMULATE))) -> dict[str, Any]:
    routed = orch.route_number(body.to_number)
    # The dialed number decides the tenant; it must belong to the caller's own business.
    if routed is None or routed.business_id != ctx.business_id:
        raise HTTPException(404, "Number is not configured for this business")
    call, greeting = orch.start_call(
        ctx.db,
        routed,
        provider="simulator",
        provider_call_id=f"sim-{uuid.uuid4().hex}",
        from_number=body.caller_number,
    )
    ctx.db.commit()
    return {"call_id": str(call.id), "text": greeting, "recording_enabled": call.recording_consent}


def _active_call(ctx: TenantContext, call_id: uuid.UUID) -> Call:
    call = orch.get_call(ctx.db, ctx.business_id, call_id)
    if call is None:
        raise HTTPException(404, "Call not found")
    if call.status != CallStatus.IN_PROGRESS:
        raise HTTPException(409, "Call has ended")
    return call


@router.post("/voice/simulator/calls/{call_id}/turns")
def sim_turn(
    call_id: uuid.UUID,
    body: SimTurnIn,
    request: Request,
    ctx: TenantContext = Depends(require(P.VOICE_SIMULATE)),
) -> dict[str, Any]:
    enforce(request, f"turn:{call_id}", 60)
    call = _active_call(ctx, call_id)
    out = orch.handle_turn(ctx.db, call, body.text, interrupted=body.interrupted)
    ctx.db.commit()
    return {
        "text": out.text,
        "ended": out.ended,
        "transferred": out.transferred,
        "actions": out.actions,
        "expecting": out.state.get("expecting"),
    }


@router.post("/voice/simulator/calls/{call_id}/end")
def sim_end(call_id: uuid.UUID, ctx: TenantContext = Depends(require(P.VOICE_SIMULATE))) -> dict[str, Any]:
    call = orch.get_call(ctx.db, ctx.business_id, call_id)
    if call is None:
        raise HTTPException(404, "Call not found")
    orch.end_call(ctx.db, call)
    ctx.db.commit()
    return {"status": call.status.value, "outcome": call.outcome}


@router.get("/voice/simulator/inbox")
def sim_inbox(phone: str, ctx: TenantContext = Depends(require(P.VOICE_SIMULATE))) -> list[dict[str, Any]]:
    """Development only: text messages the mock SMS provider "sent" to `phone` for this business."""
    s = get_settings()
    if s.is_production or s.sms_provider != "mock":
        raise HTTPException(404, "Not available")
    number = normalize_phone(phone)
    if number is None:
        raise HTTPException(422, "Invalid phone number")
    return read_simulated_inbox(number, str(ctx.business_id))


# ------------------------------------------------------------------ mock telephony webhooks
async def _verified_payload(request: Request, provider_name: str) -> dict[str, Any]:
    body = await request.body()
    provider = get_telephony(provider_name)
    # Only the configured real-telephony provider accepts webhooks (never "simulator", never unknown names).
    if provider is None or provider_name != get_settings().telephony_provider:
        raise HTTPException(404, "Unknown provider")
    if not provider.verify_webhook({k.lower(): v for k, v in request.headers.items()}, body):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid payload")
    return payload


@router.post("/telephony/{provider_name}/inbound")
async def telephony_inbound(provider_name: str, request: Request) -> dict[str, Any]:
    payload = await _verified_payload(request, provider_name)
    provider = get_telephony(provider_name)
    assert provider is not None  # checked in _verified_payload
    inbound = provider.parse_inbound(payload)
    routed = orch.route_number(inbound.to_number)
    if routed is None:
        raise HTTPException(404, "Number not configured")
    with tenant_session(routed.business_id) as db:
        # Providers retry webhooks: a repeated inbound event must return the same call, not fail.
        existing = db.scalar(
            select(Call).where(
                Call.business_id == routed.business_id,
                Call.provider == provider_name,
                Call.provider_call_id == inbound.provider_call_id,
            )
        )
        if existing is not None:
            first = db.scalar(
                select(CallTranscript.text)
                .where(
                    CallTranscript.business_id == routed.business_id, CallTranscript.call_id == existing.id
                )
                .order_by(CallTranscript.sequence)
                .limit(1)
            )
            return {"call_id": str(existing.id), "say": first or "", "duplicate": True}
        call, greeting = orch.start_call(
            db,
            routed,
            provider=provider_name,
            provider_call_id=inbound.provider_call_id,
            from_number=inbound.from_number,
        )
        db.commit()
        return {"call_id": str(call.id), "say": greeting}


@router.post("/telephony/{provider_name}/speech")
async def telephony_speech(provider_name: str, request: Request) -> dict[str, Any]:
    """Recognised caller speech for a live call (mock provider does STT upstream)."""
    payload = await _verified_payload(request, provider_name)
    routed = orch.route_number(str(payload.get("to", "")))
    if routed is None:
        raise HTTPException(404, "Number not configured")
    with tenant_session(routed.business_id) as db:
        call = db.scalar(
            select(Call)
            .where(
                Call.business_id == routed.business_id,
                Call.provider == provider_name,
                Call.provider_call_id == str(payload.get("call_id")),
            )
            .with_for_update()
        )
        if call is None or call.status != CallStatus.IN_PROGRESS:
            raise HTTPException(404, "Call not active")
        out = orch.handle_turn(
            db, call, str(payload.get("text", ""))[:1000], interrupted=bool(payload.get("interrupted"))
        )
        db.commit()
        return {"say": out.text, "hangup": out.ended and not out.transferred, "transferred": out.transferred}


@router.post("/telephony/{provider_name}/status")
async def telephony_status(provider_name: str, request: Request) -> dict[str, Any]:
    payload = await _verified_payload(request, provider_name)
    routed = orch.route_number(str(payload.get("to", "")))
    if routed is None:
        raise HTTPException(404, "Number not configured")
    with tenant_session(routed.business_id) as db:
        call = db.scalar(
            select(Call)
            .where(
                Call.business_id == routed.business_id,
                Call.provider == provider_name,
                Call.provider_call_id == str(payload.get("call_id")),
            )
            .with_for_update()
        )
        if call is None:
            raise HTTPException(404, "Unknown call")
        if payload.get("status") in ("completed", "hangup", "failed"):
            orch.end_call(db, call)
            if payload.get("status") == "failed":
                call.status = CallStatus.FAILED
        db.commit()
        return {"ok": True}
