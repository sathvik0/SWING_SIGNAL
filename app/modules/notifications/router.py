from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.config import get_settings
from app.core.security import verify_hmac_signature
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.notifications.worker import process_outbox, record_delivery_status
from app.modules.reminders.service import handle_inbound_sms

router = APIRouter(tags=["notifications"])


@router.post("/notifications/dispatch")
def dispatch_now(ctx: TenantContext = Depends(require(P.CONFIG_WRITE))) -> dict[str, Any]:
    """Development convenience: run one outbox batch inline. In production the worker process does this."""
    if get_settings().is_production:
        raise HTTPException(404, "Not found")
    return {"processed": process_outbox()}


@router.post("/messaging/{provider}/status")
async def delivery_status(provider: str, request: Request) -> dict[str, Any]:
    body = await request.body()
    secret = get_settings().telephony_webhook_secret.get_secret_value()
    if provider != "mock" or not verify_hmac_signature(
        secret, body, request.headers.get("x-mock-signature", "")
    ):
        raise HTTPException(401, "Invalid signature")
    payload = json.loads(body or b"{}")
    ok = record_delivery_status(str(payload.get("message_id", "")), str(payload.get("status", "")))
    if not ok:
        raise HTTPException(404, "Unknown message")
    return {"ok": True}


@router.post("/messaging/{provider}/inbound")
async def inbound_message(provider: str, request: Request) -> dict[str, Any]:
    """Guest SMS replies (mock provider; Twilio replies arrive at /messaging/twilio/inbound)."""
    body = await request.body()
    secret = get_settings().telephony_webhook_secret.get_secret_value()
    if provider != "mock" or not verify_hmac_signature(
        secret, body, request.headers.get("x-mock-signature", "")
    ):
        raise HTTPException(401, "Invalid signature")
    payload = json.loads(body or b"{}")
    return {"result": handle_inbound_sms(str(payload.get("from", "")), str(payload.get("body", "")))}
