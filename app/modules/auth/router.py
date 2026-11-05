from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.ratelimit import enforce
from app.core.security import DUMMY_PASSWORD_HASH, create_access_token, verify_password
from app.db.session import system_session
from app.models import Business, BusinessUser, MembershipStatus, User
from app.modules.audit.service import record_audit
from app.modules.auth.deps import Principal, get_db, get_principal

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth token type, not a secret
    expires_in: int


class MembershipOut(BaseModel):
    business_id: uuid.UUID
    business_name: str
    role: str
    permissions: list[str]


class MeOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    is_platform_admin: bool
    memberships: list[MembershipOut]


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request) -> TokenOut:
    enforce(request, "login", get_settings().rate_limit_login_per_minute)
    # Pre-authentication lookup by email is a system operation (no tenant context exists yet).
    with system_session() as db:
        user = db.scalar(select(User).where(User.email == body.email))
        ok = verify_password(body.password, user.password_hash if user else DUMMY_PASSWORD_HASH)
        if not user or not ok or not user.is_active:
            record_audit(
                db,
                business_id=None,
                actor_type="user",
                actor_id=None,
                action="auth.login_failed",
                entity_type="user",
                entity_id=user.id if user else None,
                ip=request.client.host if request.client else None,
            )
            db.commit()
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
        user.last_login_at = datetime.now(UTC)
        record_audit(
            db,
            business_id=None,
            actor_type="user",
            actor_id=str(user.id),
            action="auth.login",
            entity_type="user",
            entity_id=user.id,
            ip=request.client.host if request.client else None,
        )
        db.commit()
        token = create_access_token(user.id)
    return TokenOut(access_token=token, expires_in=get_settings().access_token_ttl_minutes * 60)


@router.get("/me", response_model=MeOut)
def me(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> MeOut:
    rows = (
        db.execute(
            select(BusinessUser, Business.name)
            .join(Business, Business.id == BusinessUser.business_id)
            .where(BusinessUser.user_id == principal.user_id, BusinessUser.status == MembershipStatus.ACTIVE)
        )
        .unique()
        .all()
    )
    user = db.get(User, principal.user_id)
    assert user is not None
    return MeOut(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_platform_admin=user.is_platform_admin,
        memberships=[
            MembershipOut(
                business_id=m.business_id,
                business_name=name,
                role=m.role.name,
                permissions=sorted(p.code for p in m.role.permissions),
            )
            for m, name in rows
        ],
    )
