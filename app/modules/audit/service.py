from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import request_id_var
from app.models import AuditLog


def record_audit(
    db: Session,
    *,
    business_id: uuid.UUID | None,
    actor_type: str,
    actor_id: str | None,
    action: str,
    entity_type: str,
    entity_id: str | uuid.UUID | None,
    details: dict[str, Any] | None = None,
    ip: str | None = None,
) -> None:
    """Append an audit event in the caller's transaction (it commits or rolls back with the change)."""
    db.add(
        AuditLog(
            business_id=business_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id else None,
            details=details or {},
            request_id=request_id_var.get(),
            ip_address=ip,
        )
    )
