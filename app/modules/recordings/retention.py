"""Data-retention enforcement: deletes expired recordings and redacts old transcripts per tenant policy.
Runs from the worker process under the system role (it spans tenants)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.db.session import system_session
from app.models import Business, Call, CallRecording, CallTranscript
from app.modules.audit.service import record_audit
from app.modules.recordings.storage import get_storage
from app.modules.tenancy.service import load_config

log = logging.getLogger(__name__)
REDACTED = "[redacted: retention period expired]"


def purge_expired(now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    storage = get_storage()
    stats = {"recordings_deleted": 0, "transcript_lines_redacted": 0}
    with system_session() as db:
        for rec in db.scalars(select(CallRecording).where(CallRecording.retain_until < now).limit(500)):
            storage.delete(rec.storage_key)
            record_audit(
                db,
                business_id=rec.business_id,
                actor_type="system",
                actor_id="retention",
                action="recording.purged",
                entity_type="call_recording",
                entity_id=rec.id,
            )
            db.delete(rec)
            stats["recordings_deleted"] += 1
        db.commit()
        for bid in db.scalars(select(Business.id)):
            days = load_config(db, bid).retention.transcript_days
            cutoff = now - timedelta(days=days)
            old_calls = select(Call.id).where(Call.business_id == bid, Call.started_at < cutoff)
            res = db.execute(
                update(CallTranscript)
                .where(
                    CallTranscript.business_id == bid,
                    CallTranscript.call_id.in_(old_calls),
                    CallTranscript.text != REDACTED,
                )
                .values(text=REDACTED, meta={})
            )
            stats["transcript_lines_redacted"] += res.rowcount or 0  # type: ignore[attr-defined]
        db.commit()
    log.info("retention.purge", extra={"extra_fields": stats})
    return stats
