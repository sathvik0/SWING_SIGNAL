from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import UsageRecord


def meter(db: Session, business_id: uuid.UUID, metric: str, quantity: float, reference: str) -> None:
    """Idempotent usage metering: the same (metric, reference) is only counted once."""
    db.execute(
        insert(UsageRecord)
        .values(
            id=uuid.uuid4(), business_id=business_id, metric=metric, quantity=quantity, reference=reference
        )
        .on_conflict_do_nothing(index_elements=["business_id", "metric", "reference"])
    )
