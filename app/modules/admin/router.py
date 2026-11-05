from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.session import system_session
from app.models import Business
from app.modules.admin.service import ProvisionBusinessIn, provision_business
from app.modules.auth.deps import Principal, require_platform_admin

router = APIRouter(prefix="/admin", tags=["platform-admin"])


@router.post("/businesses", status_code=201)
def create_business(
    body: ProvisionBusinessIn, admin: Principal = Depends(require_platform_admin)
) -> dict[str, Any]:
    with system_session() as db:
        try:
            out = provision_business(db, body, actor_id=str(admin.user_id))
            db.commit()
        except (IntegrityError, ValueError) as exc:
            db.rollback()
            raise HTTPException(
                409, "Could not provision business (duplicate phone number, slug or invalid data)"
            ) from exc
    return {k: str(v) if v is not None else None for k, v in out.items()}


@router.get("/businesses")
def list_businesses(admin: Principal = Depends(require_platform_admin)) -> list[dict[str, Any]]:
    with system_session() as db:
        return [
            {
                "id": str(b.id),
                "name": b.name,
                "slug": b.slug,
                "vertical": b.vertical,
                "status": b.status.value,
                "created_at": b.created_at.isoformat(),
            }
            for b in db.scalars(select(Business).order_by(Business.name))
        ]
