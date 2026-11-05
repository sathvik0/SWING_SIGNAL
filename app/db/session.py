"""Engines and tenant-scoped sessions.

Tenant isolation is enforced twice:

1. Application level: every tenant query goes through a `TenantContext` whose
   business_id was derived from a verified membership, and services filter on it.
2. Database level: the API connects as `rcp_app` (NOBYPASSRLS). Every tenant table
   has a Row Level Security policy comparing `business_id` with the transaction-local
   setting `app.current_business_id`. The setting is (re)applied at the start of
   every transaction from `session.info`, so a forgotten WHERE clause cannot leak
   another tenant's rows.

The `system` engine connects as `rcp_system` (BYPASSRLS) and is used only by the
notification worker, inbound-number routing and platform-admin endpoints.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


@lru_cache
def app_engine() -> Engine:
    return create_engine(get_settings().database_url_app, pool_pre_ping=True, pool_size=10, max_overflow=20)


@lru_cache
def system_engine() -> Engine:
    return create_engine(get_settings().database_url_system, pool_pre_ping=True, pool_size=5)


def _make_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=True)


@lru_cache
def app_session_factory() -> sessionmaker[Session]:
    return _make_factory(app_engine())


@lru_cache
def system_session_factory() -> sessionmaker[Session]:
    return _make_factory(system_engine())


# Register once, for all sessions; only acts on sessions flagged as tenant sessions.
@event.listens_for(Session, "after_begin")
def _after_begin(session: Session, transaction: object, connection: object) -> None:
    if session.info.get("tenant_scoped"):
        bid = session.info.get("business_id")
        uid = session.info.get("user_id")
        connection.execute(  # type: ignore[attr-defined]
            text(
                "SELECT set_config('app.current_business_id', :bid, true),"
                " set_config('app.current_user_id', :uid, true)"
            ),
            {"bid": str(bid) if bid else "", "uid": str(uid) if uid else ""},
        )


def new_app_session() -> Session:
    s = app_session_factory()()
    s.info["tenant_scoped"] = True
    return s


def bind_tenant(session: Session, business_id: uuid.UUID | None, user_id: uuid.UUID | None = None) -> None:
    """Bind (or re-bind) the tenant for subsequent transactions on this session."""
    if session.in_transaction():
        session.commit()
    session.info["business_id"] = business_id
    if user_id is not None:
        session.info["user_id"] = user_id


@contextmanager
def tenant_session(business_id: uuid.UUID, user_id: uuid.UUID | None = None) -> Iterator[Session]:
    s = new_app_session()
    bind_tenant(s, business_id, user_id)
    try:
        yield s
    finally:
        s.close()


@contextmanager
def system_session() -> Iterator[Session]:
    s = system_session_factory()()
    try:
        yield s
    finally:
        s.close()
