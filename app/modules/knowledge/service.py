"""Tenant-scoped knowledge retrieval (PostgreSQL full-text search).

Retrieval is always filtered by business_id *and* protected by RLS, so the agent
cannot surface another tenant's content. Embedding-based retrieval (pgvector) is
a planned upgrade behind the same `search()` signature."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import BusinessKnowledge, KnowledgeKind

MIN_RANK = 0.01


class KnowledgeIn(BaseModel):
    kind: KnowledgeKind = KnowledgeKind.FAQ
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, max_length=20000)
    tags: list[str] = Field(default_factory=list)
    location_id: uuid.UUID | None = None
    is_published: bool = True


class KnowledgeOut(KnowledgeIn):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID


@dataclass
class KnowledgeHit:
    id: uuid.UUID
    title: str
    content: str
    kind: str
    rank: float


def search(
    db: Session, business_id: uuid.UUID, query: str, limit: int = 3, location_id: uuid.UUID | None = None
) -> list[KnowledgeHit]:
    if not query.strip():
        return []
    return _run(db, business_id, query, limit, location_id)


def _run(
    db: Session, business_id: uuid.UUID, query: str, limit: int, location_id: uuid.UUID | None
) -> list[KnowledgeHit]:
    rows = db.execute(
        text(
            """
            WITH q AS (
              SELECT NULLIF(replace(plainto_tsquery('english', :q)::text, '&', '|'), '') AS qt
            )
            SELECT k.id, k.title, k.content, k.kind,
                   ts_rank_cd(k.search_vector, to_tsquery('english', q.qt)) AS rank
            FROM business_knowledge k, q
            WHERE q.qt IS NOT NULL
              AND k.business_id = :bid
              AND k.is_published
              AND (CAST(:loc AS uuid) IS NULL OR k.location_id IS NULL OR k.location_id = CAST(:loc AS uuid))
              AND k.search_vector @@ to_tsquery('english', q.qt)
            ORDER BY rank DESC
            LIMIT :limit
            """
        ),
        {"q": query, "bid": business_id, "loc": str(location_id) if location_id else None, "limit": limit},
    ).all()
    return [KnowledgeHit(r.id, r.title, r.content, r.kind, float(r.rank)) for r in rows if r.rank >= MIN_RANK]


def list_items(db: Session, business_id: uuid.UUID) -> list[BusinessKnowledge]:
    return list(
        db.scalars(
            select(BusinessKnowledge)
            .where(BusinessKnowledge.business_id == business_id)
            .order_by(BusinessKnowledge.kind, BusinessKnowledge.title)
        )
    )
