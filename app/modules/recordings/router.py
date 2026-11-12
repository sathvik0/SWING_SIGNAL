from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import select

from app.core.config import get_settings
from app.core.phone import mask_phone
from app.core.security import verify_signed_path
from app.models import BusinessLocation, Call, CallRecording, CallSummary, CallTranscript, Customer
from app.modules.audit.service import record_audit
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.recordings.storage import LocalObjectStorage, get_storage
from app.modules.tenancy.service import load_config

router = APIRouter(tags=["calls"])

MAX_RECORDING_BYTES = 25 * 1024 * 1024
# Accepted upload types -> file extension. The extension is part of the storage key so the signed
# download can be served with a playable audio content type (never one chosen by the requester).
ALLOWED_AUDIO = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
}
_SERVE_TYPES = {
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
}


def _location_zones(ctx: TenantContext) -> dict[Any, ZoneInfo]:
    rows = ctx.db.execute(
        select(BusinessLocation.id, BusinessLocation.timezone).where(
            BusinessLocation.business_id == ctx.business_id
        )
    ).all()
    return {lid: ZoneInfo(tzname) for lid, tzname in rows}


def _call_row(c: Call, zone: ZoneInfo | None = None) -> dict[str, Any]:
    tz: tzinfo = zone or UTC
    return {
        "id": str(c.id),
        "location_id": str(c.location_id),
        "from_masked": mask_phone(c.from_number),
        "customer_id": str(c.customer_id) if c.customer_id else None,
        "to_number": c.to_number,
        "status": c.status.value,
        "started_at": c.started_at.astimezone(tz).isoformat(),
        "ended_at": c.ended_at.astimezone(tz).isoformat() if c.ended_at else None,
        "duration_seconds": c.duration_seconds,
        "detected_intent": c.detected_intent,
        "outcome": c.outcome,
        "provider": c.provider,
        "actions": c.actions or [],
    }


@router.get("/calls")
def list_calls(
    status: str | None = None,
    limit: int = Query(default=100, le=500),
    ctx: TenantContext = Depends(require(P.CALLS_READ)),
) -> list[dict[str, Any]]:
    stmt = select(Call).where(Call.business_id == ctx.business_id)
    if status:
        stmt = stmt.where(Call.status == status)
    calls = list(ctx.db.scalars(stmt.order_by(Call.started_at.desc()).limit(limit)))
    names = (
        {
            c.id: c.full_name
            for c in ctx.db.scalars(
                select(Customer).where(
                    Customer.business_id == ctx.business_id,
                    Customer.id.in_([c.customer_id for c in calls if c.customer_id]),
                )
            )
        }
        if calls
        else {}
    )
    summaries = (
        {
            s.call_id: s
            for s in ctx.db.scalars(
                select(CallSummary).where(
                    CallSummary.business_id == ctx.business_id, CallSummary.call_id.in_([c.id for c in calls])
                )
            )
        }
        if calls
        else {}
    )
    zones = _location_zones(ctx)
    out = []
    for c in calls:
        row = _call_row(c, zones.get(c.location_id))
        row["caller_name"] = names.get(c.customer_id) if c.customer_id else None
        s = summaries.get(c.id)
        row["summary"] = s.summary if s else None
        row["follow_up_required"] = s.follow_up_required if s else None
        out.append(row)
    return out


@router.get("/calls/{call_id}")
def call_detail(call_id: uuid.UUID, ctx: TenantContext = Depends(require(P.CALLS_READ))) -> dict[str, Any]:
    c = ctx.db.scalar(select(Call).where(Call.id == call_id, Call.business_id == ctx.business_id))
    if c is None:
        raise HTTPException(404, "Not found")
    transcript = ctx.db.scalars(
        select(CallTranscript)
        .where(CallTranscript.business_id == ctx.business_id, CallTranscript.call_id == c.id)
        .order_by(CallTranscript.sequence)
    )
    summary = ctx.db.scalar(
        select(CallSummary).where(CallSummary.business_id == ctx.business_id, CallSummary.call_id == c.id)
    )
    recs = list(
        ctx.db.scalars(
            select(CallRecording).where(
                CallRecording.business_id == ctx.business_id, CallRecording.call_id == c.id
            )
        )
    )
    out = _call_row(c, _location_zones(ctx).get(c.location_id))
    out["transcript"] = [
        {
            "seq": t.sequence,
            "speaker": t.speaker.value,
            "text": t.text,
            "interrupted": t.interrupted,
            "at": t.created_at.isoformat(),
        }
        for t in transcript
    ]
    out["summary"] = (
        None
        if summary is None
        else {
            "summary": summary.summary,
            "intent": summary.intent,
            "outcome": summary.outcome,
            "actions_performed": summary.actions_performed,
            "follow_up_required": summary.follow_up_required,
        }
    )
    out["recordings"] = []
    if P.RECORDINGS_READ in ctx.permissions:
        ttl = get_settings().recording_url_ttl_seconds
        for r in recs:
            out["recordings"].append(
                {
                    "id": str(r.id),
                    "content_type": r.content_type,
                    "size_bytes": r.size_bytes,
                    "url": get_storage().signed_url(r.storage_key, ttl),
                    "expires_in": ttl,
                }
            )
            record_audit(
                ctx.db,
                business_id=ctx.business_id,
                actor_type="user",
                actor_id=ctx.actor_id,
                action="recording.url_issued",
                entity_type="call_recording",
                entity_id=r.id,
                ip=ctx.ip,
            )
        ctx.db.commit()
    return out


@router.post("/calls/{call_id}/recording", status_code=201)
async def upload_recording(
    call_id: uuid.UUID,
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(require(P.RECORDINGS_WRITE)),
) -> dict[str, Any]:
    c = ctx.db.scalar(select(Call).where(Call.id == call_id, Call.business_id == ctx.business_id))
    if c is None:
        raise HTTPException(404, "Not found")
    if not c.recording_consent:
        raise HTTPException(409, "Recording is disabled or consent was not given for this call")
    ctype = (file.content_type or "").split(";")[0]
    if ctype not in ALLOWED_AUDIO:
        raise HTTPException(415, "Unsupported audio type")
    data = await file.read(MAX_RECORDING_BYTES + 1)
    if len(data) > MAX_RECORDING_BYTES:
        raise HTTPException(413, "Recording too large")
    key = f"tenants/{ctx.business_id}/recordings/{c.id}/{uuid.uuid4().hex}.{ALLOWED_AUDIO[ctype]}"
    get_storage().put(key, data, ctype)
    retention = load_config(ctx.db, ctx.business_id).retention
    rec = CallRecording(
        business_id=ctx.business_id,
        call_id=c.id,
        storage_key=key,
        content_type=ctype,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        retain_until=datetime.now(UTC) + timedelta(days=retention.recording_days),
    )
    ctx.db.add(rec)
    ctx.db.flush()
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="recording.stored",
        entity_type="call_recording",
        entity_id=rec.id,
        ip=ctx.ip,
    )
    ctx.db.commit()
    return {"id": str(rec.id), "size_bytes": rec.size_bytes}


@router.get("/files/{key:path}", include_in_schema=False)
def serve_signed_file(key: str, exp: int, sig: str) -> Response:
    """Serves local-storage objects only via unexpired HMAC-signed URLs (S3 uses native presigned URLs)."""
    storage = get_storage()
    if not isinstance(storage, LocalObjectStorage):
        raise HTTPException(404, "Not found")
    if not verify_signed_path(f"/api/v1/files/{key}", exp, sig):
        raise HTTPException(403, "Invalid or expired link")
    try:
        data = storage.get(key)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(404, "Not found") from exc
    return Response(
        content=data,
        media_type=_SERVE_TYPES.get(key.rsplit(".", 1)[-1], "application/octet-stream"),
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
        },
    )
