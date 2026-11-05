"""Request authentication and tenant authorization.

The client may *request* a tenant via the `X-Business-Id` header, but the value is
never trusted: it is accepted only if the authenticated user has an active
membership in that business, and the effective permissions come from that
membership's role.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import business_id_var
from app.core.security import decode_access_token
from app.db.session import bind_tenant, new_app_session
from app.models import Business, BusinessStatus, BusinessUser, MembershipStatus, User

_bearer = HTTPBearer(auto_error=False)


@dataclass
class Principal:
    user_id: uuid.UUID
    email: str
    is_platform_admin: bool


@dataclass
class TenantContext:
    principal: Principal
    business_id: uuid.UUID
    role: str
    permissions: set[str] = field(default_factory=set)
    db: Session = field(repr=False, default=None)  # type: ignore[assignment]
    ip: str | None = None

    def require(self, perm: str) -> None:
        if perm not in self.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing permission: {perm}")

    @property
    def actor_id(self) -> str:
        return str(self.principal.user_id)


def get_db() -> Iterator[Session]:
    db = new_app_session()
    try:
        yield db
    finally:
        db.close()


def get_principal(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer), db: Session = Depends(get_db)
) -> Principal:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Not authenticated", headers={"WWW-Authenticate": "Bearer"}
        )
    try:
        claims = decode_access_token(creds.credentials)
        user_id = uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token") from exc
    bind_tenant(db, None, user_id)
    user = db.get(User, user_id)
    db.commit()
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token")
    return Principal(user_id=user.id, email=user.email, is_platform_admin=user.is_platform_admin)


def get_tenant(
    request: Request,
    x_business_id: str | None = Header(default=None, alias="X-Business-Id"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> TenantContext:
    if not x_business_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "X-Business-Id header required")
    try:
        requested = uuid.UUID(x_business_id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid X-Business-Id") from exc

    # Membership lookup runs with only the user context bound: RLS exposes just this user's memberships.
    bind_tenant(db, None, principal.user_id)
    membership = db.scalar(
        select(BusinessUser).where(
            BusinessUser.user_id == principal.user_id,
            BusinessUser.business_id == requested,
            BusinessUser.status == MembershipStatus.ACTIVE,
        )
    )
    business = db.get(Business, requested) if membership else None
    if membership is None or business is None or business.status != BusinessStatus.ACTIVE:
        db.rollback()
        # Same response whether the business exists or not: do not leak tenant existence.
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not a member of this business")
    perms = {p.code for p in membership.role.permissions}
    role = membership.role.name
    db.commit()
    bind_tenant(db, requested, principal.user_id)
    business_id_var.set(str(requested))
    return TenantContext(
        principal=principal,
        business_id=requested,
        role=role,
        permissions=perms,
        db=db,
        ip=request.client.host if request.client else None,
    )


def require(perm: str) -> Callable[[TenantContext], TenantContext]:
    def _dep(ctx: TenantContext = Depends(get_tenant)) -> TenantContext:
        ctx.require(perm)
        return ctx

    return _dep


def require_platform_admin(principal: Principal = Depends(get_principal)) -> Principal:
    if not principal.is_platform_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Platform administrator only")
    return principal
