"""Test harness: runs against a real PostgreSQL database (RLS, advisory locks and
exclusion constraints cannot be faithfully tested on SQLite)."""

from __future__ import annotations

import os

_TEST_DB = os.environ.get("RCP_TEST_DB", "receptionist_test")
_HOST = os.environ.get("RCP_TEST_DB_HOST", "localhost")
os.environ.setdefault("RCP_ENVIRONMENT", "test")
os.environ["RCP_DATABASE_URL_OWNER"] = f"postgresql+psycopg://rcp_owner:rcp_owner_dev@{_HOST}:5432/{_TEST_DB}"
os.environ["RCP_DATABASE_URL_APP"] = f"postgresql+psycopg://rcp_app:rcp_app_dev@{_HOST}:5432/{_TEST_DB}"
os.environ["RCP_DATABASE_URL_SYSTEM"] = (
    f"postgresql+psycopg://rcp_system:rcp_system_dev@{_HOST}:5432/{_TEST_DB}"
)
os.environ["RCP_LOCAL_STORAGE_PATH"] = os.environ.get("RCP_TEST_STORAGE", "/tmp/rcp-test-storage")
os.environ["RCP_NLU_PROVIDER"] = "rule_based"
os.environ["RCP_NOTIFICATION_BASE_BACKOFF_SECONDS"] = "0"

import uuid  # noqa: E402
from collections.abc import Iterator  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from datetime import date, datetime, timedelta  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.ratelimit import limiter  # noqa: E402
from app.db.session import system_session, tenant_session  # noqa: E402
from app.models import TENANT_TABLES  # noqa: E402
from app.modules.admin.service import (  # noqa: E402
    OwnerIn,
    ProvisionBusinessIn,
    ResourceIn,
    provision_business,
)
from app.modules.notifications.providers import MockMessagingProvider, set_provider  # noqa: E402
from app.modules.telephony.providers import MockTelephonyProvider, set_telephony  # noqa: E402
from app.modules.tenancy.schemas import LocationIn  # noqa: E402

TZ = ZoneInfo("Asia/Kolkata")
HOURS = {
    d: [["12:00", "15:00"], ["18:00", "23:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
}
PASSWORD = "correct-horse-battery"


@pytest.fixture(scope="session", autouse=True)
def _migrate() -> Iterator[None]:
    eng = create_engine(get_settings().database_url_owner)
    with eng.begin() as conn:  # start from an empty schema every session
        conn.execute(
            text(
                "DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;"
                "GRANT USAGE ON SCHEMA public TO rcp_app, rcp_system"
            )
        )
    eng.dispose()
    command.upgrade(Config("alembic.ini"), "head")
    yield


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    eng = create_engine(get_settings().database_url_owner)
    with eng.begin() as conn:
        tables = ", ".join([*TENANT_TABLES, "audit_logs", "users"])
        conn.execute(text(f"TRUNCATE {tables}"))
        # DELETE (not TRUNCATE ... CASCADE) so the seeded system roles (business_id NULL) survive.
        conn.execute(text("DELETE FROM businesses"))
    eng.dispose()
    limiter.reset()
    set_provider("whatsapp", MockMessagingProvider(name="mock-whatsapp"))
    set_provider("sms", MockMessagingProvider(name="mock-sms"))
    set_telephony("mock", MockTelephonyProvider())
    yield


@pytest.fixture(autouse=True)
def _staff_available(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Transfers depend on whether the business is open *now*. Pin tests to "open" so they don't
    depend on the wall clock; tests marked `real_hours` exercise the real opening-hours logic."""
    if request.node.get_closest_marker("real_hours"):
        return
    from app.modules.reservations.engine import ReservationEngine

    monkeypatch.setattr(ReservationEngine, "next_opening", lambda self, loc, now: (True, None))


@dataclass
class Tenant:
    business_id: uuid.UUID
    location_id: uuid.UUID
    phone: str
    owner_email: str
    owner_id: uuid.UUID


def make_tenant(
    name: str,
    phone: str,
    *,
    tables: list[tuple[str, int, int]] | None = None,
    capacity_mode: str = "resources",
    **policy: object,
) -> Tenant:
    email = f"owner-{uuid.uuid4().hex[:6]}@{name.lower().replace(' ', '')}.test"
    data = ProvisionBusinessIn(
        name=name,
        location=LocationIn(
            name=f"{name} Main",
            address="1 Road, Hyderabad",
            operating_hours=HOURS,
            escalation_phone="+919800000000",
        ),
        phone_number=phone,
        booking_policy={"capacity_mode": capacity_mode, "min_lead_time_minutes": 0, **policy},  # type: ignore[arg-type]
        resources=[
            ResourceIn(name=n, min_capacity=a, max_capacity=b)
            for n, a, b in (tables if tables is not None else [("T1", 1, 2), ("T2", 2, 4), ("T3", 4, 6)])
        ],
        owner=OwnerIn(email=email, full_name=f"{name} Owner", password=PASSWORD),
    )
    with system_session() as db:
        out = provision_business(db, data)
        db.commit()
    return Tenant(out["business_id"], out["location_id"], out["phone_number"], email, out["owner_user_id"])


@pytest.fixture
def tenant() -> Tenant:
    return make_tenant("Spice Garden", "+914012345678")


@pytest.fixture
def other_tenant() -> Tenant:
    return make_tenant("Blue Lotus Spa", "+914087654321")


def future_day(days: int = 2) -> date:
    return (datetime.now(TZ) + timedelta(days=days)).date()


def at(day: date, hh: int, mm: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=TZ)


@pytest.fixture
def tdb(tenant: Tenant) -> Iterator[object]:
    with tenant_session(tenant.business_id) as s:
        yield s
