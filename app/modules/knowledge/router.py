from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.models import BusinessKnowledge, Call
from app.modules.audit.service import record_audit
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.knowledge.service import KnowledgeIn, KnowledgeOut, list_items, search
from app.modules.tenancy.service import get_location

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


@router.get("", response_model=list[KnowledgeOut])
def list_knowledge(ctx: TenantContext = Depends(require(P.KNOWLEDGE_READ))) -> list[BusinessKnowledge]:
    return list_items(ctx.db, ctx.business_id)


@router.post("", response_model=KnowledgeOut, status_code=201)
def create(body: KnowledgeIn, ctx: TenantContext = Depends(require(P.KNOWLEDGE_WRITE))) -> BusinessKnowledge:
    _check_location(ctx, body)
    item = BusinessKnowledge(business_id=ctx.business_id, **body.model_dump())
    ctx.db.add(item)
    ctx.db.flush()
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="knowledge.created",
        entity_type="knowledge",
        entity_id=item.id,
        ip=ctx.ip,
    )
    ctx.db.commit()
    return item


def _check_location(ctx: TenantContext, body: KnowledgeIn) -> None:
    if body.location_id is not None:
        get_location(ctx.db, ctx.business_id, body.location_id)  # 404 unless it is this tenant's location


def _get(ctx: TenantContext, item_id: uuid.UUID) -> BusinessKnowledge:
    item = ctx.db.get(BusinessKnowledge, item_id)
    if item is None or item.business_id != ctx.business_id:
        raise HTTPException(404, "Not found")
    return item


@router.put("/{item_id}", response_model=KnowledgeOut)
def update(
    item_id: uuid.UUID, body: KnowledgeIn, ctx: TenantContext = Depends(require(P.KNOWLEDGE_WRITE))
) -> BusinessKnowledge:
    item = _get(ctx, item_id)
    _check_location(ctx, body)
    for k, v in body.model_dump().items():
        setattr(item, k, v)
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="knowledge.updated",
        entity_type="knowledge",
        entity_id=item.id,
        ip=ctx.ip,
    )
    ctx.db.commit()
    ctx.db.refresh(item)
    return item


@router.delete("/{item_id}", status_code=204)
def delete(item_id: uuid.UUID, ctx: TenantContext = Depends(require(P.KNOWLEDGE_WRITE))) -> None:
    item = _get(ctx, item_id)
    ctx.db.delete(item)
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="knowledge.deleted",
        entity_type="knowledge",
        entity_id=item_id,
        ip=ctx.ip,
    )
    ctx.db.commit()


class SearchHit(BaseModel):
    id: uuid.UUID
    title: str
    content: str
    kind: str
    rank: float


@router.get("/search", response_model=list[SearchHit])
def search_knowledge(q: str, ctx: TenantContext = Depends(require(P.KNOWLEDGE_READ))) -> list[SearchHit]:
    return [SearchHit(**h.__dict__) for h in search(ctx.db, ctx.business_id, q, limit=5)]


class KnowledgeGap(BaseModel):
    question: str
    count: int
    last_asked: datetime
    call_id: uuid.UUID


@router.get("/gaps", response_model=list[KnowledgeGap])
def knowledge_gaps(
    days: int = 30, ctx: TenantContext = Depends(require(P.KNOWLEDGE_READ))
) -> list[KnowledgeGap]:
    """Questions callers asked that the knowledge base could not answer, most frequent first.
    Each one is a lost answer today and an entry worth adding."""
    since = datetime.now(UTC) - timedelta(days=min(max(days, 1), 365))
    calls = ctx.db.execute(
        select(Call.id, Call.started_at, Call.actions)
        .where(Call.business_id == ctx.business_id, Call.started_at >= since)
        .order_by(Call.started_at.desc())
        .limit(2000)
    ).all()
    gaps: dict[str, KnowledgeGap] = {}
    for call_id, started_at, actions in calls:
        for a in actions or []:
            q = a.get("question") if a.get("tool") == "answer_question" else None
            if not q:
                continue
            key = " ".join(re.findall(r"[a-z0-9]+", q.lower()))
            if key in gaps:
                gaps[key].count += 1
            else:
                gaps[key] = KnowledgeGap(question=q, count=1, last_asked=started_at, call_id=call_id)
    return sorted(gaps.values(), key=lambda g: (-g.count, -g.last_asked.timestamp()))[:100]
