from __future__ import annotations

import threading
from datetime import time, timedelta

from sqlalchemy import func, select

from app.db.session import tenant_session
from app.models import AuditLog, AvailabilitySlot, Notification, Reservation, ReservationChangeHistory
from app.modules.reservations.engine import ReservationEngine
from app.modules.reservations.schemas import (
    Actor,
    AvailabilityQuery,
    CancelReservationIn,
    CreateReservationIn,
    CustomerIn,
    ErrorCode,
    ModifyReservationIn,
)
from tests.conftest import Tenant, at, future_day, make_tenant

STAFF = Actor(type="user", id=None, can_override=True)
AGENT = Actor(type="agent", id="voice")


def _create(
    t: Tenant,
    hh: int,
    party: int = 4,
    phone: str = "+919811111111",
    name: str = "Ravi Kumar",
    key: str | None = None,
    day=None,
    actor: Actor = AGENT,
    **kw,
):
    day = day or future_day()
    with tenant_session(t.business_id) as db:
        res = ReservationEngine(db, t.business_id).create_reservation(
            CreateReservationIn(
                location_id=t.location_id,
                starts_at=at(day, hh),
                party_size=party,
                customer=CustomerIn(full_name=name, phone=phone),
                source="voice",
                **kw,
            ),
            actor,
            idempotency_key=key,
        )
        db.commit()
        return res


def test_check_availability_lists_slots_within_hours(tenant: Tenant, tdb):
    eng = ReservationEngine(tdb, tenant.business_id)
    res = eng.check_availability(
        AvailabilityQuery(
            location_id=tenant.location_id, on_date=future_day(), party_size=4, preferred_time=time(19, 0)
        )
    )
    assert res.ok and res.code == ErrorCode.OK
    starts = {s.starts_at.astimezone(at(future_day(), 0).tzinfo).strftime("%H:%M") for s in res.slots}
    assert "12:00" in starts and "21:30" in starts
    assert "22:00" not in starts  # 90 min would run past 23:00 close
    assert "16:00" not in starts  # between windows


def test_validation_rules(tenant: Tenant):
    assert _create(tenant, 16).code == ErrorCode.OUTSIDE_HOURS
    assert _create(tenant, 19, party=0 + 11).code == ErrorCode.INVALID_PARTY_SIZE
    assert _create(tenant, 19, day=future_day(-3)).code == ErrorCode.INVALID_DATE
    assert _create(tenant, 19, day=future_day(90)).code == ErrorCode.TOO_FAR_AHEAD


def test_closed_override_day(tenant: Tenant):
    day = future_day(3)
    with tenant_session(tenant.business_id) as db:
        db.add(
            AvailabilitySlot(
                business_id=tenant.business_id,
                location_id=tenant.location_id,
                on_date=day,
                is_closed=True,
                reason="Diwali",
            )
        )
        db.commit()
    assert _create(tenant, 19, day=day).code == ErrorCode.CLOSED


def test_create_reservation_writes_history_audit_and_outbox(tenant: Tenant):
    res = _create(tenant, 19)
    assert res.ok, res
    r = res.reservation
    assert r.status == "confirmed" and len(r.confirmation_code) == 6 and r.resource_name == "T2"
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(ReservationChangeHistory)) == 1
        assert (
            db.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.action == "reservation.created")
            )
            == 1
        )
        n = db.scalar(select(Notification))
        assert n.template_key == "reservation_created" and n.channel.value == "sms"
        assert n.payload["confirmation_code"] == r.confirmation_code


def test_capacity_enforced_and_alternatives_offered(tenant: Tenant):
    # Only T2 (2-4) and T3 (4-6) fit a party of 4
    assert _create(tenant, 19, phone="+919800000001").ok
    assert _create(tenant, 19, phone="+919800000002").ok
    third = _create(tenant, 19, phone="+919800000003")
    assert not third.ok and third.code == ErrorCode.UNAVAILABLE
    assert third.alternatives, "should offer alternatives"
    assert all(a.available for a in third.alternatives)
    assert all(a.starts_at != at(future_day(), 19) for a in third.alternatives)


def test_pooled_capacity_mode():
    t = make_tenant("Covers Cafe", "+914011112222", tables=[], capacity_mode="pooled", pooled_capacity=10)
    assert _create(t, 19, party=6, phone="+919800000011").ok
    assert _create(t, 19, party=4, phone="+919800000012").ok
    assert _create(t, 20, party=1, phone="+919800000013").code == ErrorCode.UNAVAILABLE  # overlaps both
    assert _create(t, 21, party=4, phone="+919800000014").ok  # earlier ones end at 20:30


def test_concurrent_bookings_never_overbook(tenant: Tenant):
    """20 parallel requests compete for the 2 tables that fit a party of 4."""
    results = []
    lock = threading.Lock()
    barrier = threading.Barrier(20)

    def worker(i: int) -> None:
        barrier.wait()
        r = _create(tenant, 20, phone=f"+91982000{i:04d}", name=f"Guest {i}")
        with lock:
            results.append(r)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sum(r.ok for r in results) == 2
    assert all(r.code == ErrorCode.UNAVAILABLE for r in results if not r.ok)
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(Reservation)) == 2


def test_exclusion_constraint_blocks_overlap_even_without_engine(tenant: Tenant):
    import pytest
    from sqlalchemy.exc import IntegrityError

    ok = _create(tenant, 19, party=2)
    with tenant_session(tenant.business_id) as db:
        r = db.get(Reservation, ok.reservation.id)
        dup = Reservation(
            business_id=r.business_id,
            location_id=r.location_id,
            customer_id=r.customer_id,
            resource_id=r.resource_id,
            confirmation_code="999999",
            party_size=2,
            starts_at=r.starts_at + timedelta(minutes=30),
            ends_at=r.ends_at + timedelta(minutes=30),
            source=r.source,
        )
        db.add(dup)
        with pytest.raises(IntegrityError):
            db.flush()


def test_idempotent_create_replays_and_detects_conflicts(tenant: Tenant):
    a = _create(tenant, 19, key="call-1:create")
    b = _create(tenant, 19, key="call-1:create")
    assert a.ok and b.ok and b.idempotent_replay
    assert a.reservation.id == b.reservation.id
    c = _create(tenant, 20, key="call-1:create")
    assert c.code == ErrorCode.IDEMPOTENCY_CONFLICT
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(Reservation)) == 1
        assert db.scalar(select(func.count()).select_from(Notification)) == 1


def test_idempotent_create_concurrent_same_key(tenant: Tenant):
    results = []
    barrier = threading.Barrier(5)

    def worker() -> None:
        barrier.wait()
        results.append(_create(tenant, 19, key="same-key"))

    threads = [threading.Thread(target=worker) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert all(r.ok for r in results)
    assert len({r.reservation.id for r in results}) == 1
    assert sum(not r.idempotent_replay for r in results) == 1


def test_modify_reservation_success_and_history(tenant: Tenant):
    r = _create(tenant, 19).reservation
    with tenant_session(tenant.business_id) as db:
        eng = ReservationEngine(db, tenant.business_id)
        res = eng.modify_reservation(r.id, ModifyReservationIn(starts_at=at(future_day(), 20)), AGENT, "m1")
        db.commit()
    assert res.ok and res.reservation.version == 2
    assert "starts_at" in res.details["changes"]
    with tenant_session(tenant.business_id) as db:
        actions = db.scalars(
            select(ReservationChangeHistory.action).order_by(ReservationChangeHistory.created_at)
        )
        assert list(actions) == ["created", "modified"]
        assert db.scalar(select(func.count()).select_from(Notification)) == 2


def test_modify_to_full_slot_offers_alternatives_and_keeps_original(tenant: Tenant):
    _create(tenant, 20, phone="+919800000021")
    _create(tenant, 20, phone="+919800000022")
    mine = _create(tenant, 18, phone="+919800000023").reservation
    with tenant_session(tenant.business_id) as db:
        res = ReservationEngine(db, tenant.business_id).modify_reservation(
            mine.id, ModifyReservationIn(starts_at=at(future_day(), 20)), AGENT
        )
        db.commit()
    assert res.code == ErrorCode.UNAVAILABLE and res.alternatives
    with tenant_session(tenant.business_id) as db:
        assert db.get(Reservation, mine.id).starts_at == at(future_day(), 18)


def test_modify_can_keep_own_table(tenant: Tenant):
    """Moving 30 minutes later must not conflict with the reservation's own current slot."""
    only = make_tenant("One Table", "+914033334444", tables=[("Solo", 1, 4)])
    r = _create(only, 19).reservation
    with tenant_session(only.business_id) as db:
        res = ReservationEngine(db, only.business_id).modify_reservation(
            r.id, ModifyReservationIn(starts_at=at(future_day(), 19, 30)), AGENT
        )
        db.commit()
    assert res.ok, res


def test_version_conflict(tenant: Tenant):
    r = _create(tenant, 19).reservation
    with tenant_session(tenant.business_id) as db:
        res = ReservationEngine(db, tenant.business_id).modify_reservation(
            r.id, ModifyReservationIn(party_size=3, expected_version=99), STAFF
        )
    assert res.code == ErrorCode.VERSION_CONFLICT


def test_cancel_releases_capacity_and_is_idempotent(tenant: Tenant):
    a = _create(tenant, 20, phone="+919800000031").reservation
    _create(tenant, 20, phone="+919800000032")
    assert _create(tenant, 20, phone="+919800000033").code == ErrorCode.UNAVAILABLE
    with tenant_session(tenant.business_id) as db:
        eng = ReservationEngine(db, tenant.business_id)
        res = eng.cancel_reservation(a.id, CancelReservationIn(reason="plans changed"), AGENT, "c1")
        db.commit()
        again = eng.cancel_reservation(a.id, CancelReservationIn(reason="plans changed"), AGENT, "c1")
        db.commit()
        third = eng.cancel_reservation(a.id, CancelReservationIn(reason="plans changed"), AGENT, "c2")
    assert res.ok and res.reservation.status == "cancelled" and res.details["late"] is False
    assert again.ok and again.idempotent_replay
    assert third.code == ErrorCode.NOT_ACTIVE
    assert _create(tenant, 20, phone="+919800000033").ok  # capacity released


def test_late_cancellation_flagged(tenant: Tenant):
    r = _create(tenant, 19).reservation
    fake_now = r.starts_at - timedelta(minutes=90)
    with tenant_session(tenant.business_id) as db:
        eng = ReservationEngine(db, tenant.business_id, now=lambda: fake_now)
        res = eng.cancel_reservation(r.id, CancelReservationIn(), AGENT)
        db.commit()
    assert res.ok and res.details["late"] is True and res.reservation.late_cancellation


def test_modification_cutoff_applies_to_agent_not_staff(tenant: Tenant):
    r = _create(tenant, 19).reservation
    fake_now = r.starts_at - timedelta(minutes=30)
    with tenant_session(tenant.business_id) as db:
        eng = ReservationEngine(db, tenant.business_id, now=lambda: fake_now)
        res = eng.modify_reservation(r.id, ModifyReservationIn(party_size=3), AGENT)
        assert res.code == ErrorCode.PAST_CUTOFF
        res2 = eng.modify_reservation(r.id, ModifyReservationIn(party_size=3), STAFF)
        assert res2.ok


def test_staff_override_requires_permission_and_is_audited(tenant: Tenant):
    _create(tenant, 20, phone="+919800000041")
    _create(tenant, 20, phone="+919800000042")
    denied = _create(tenant, 20, phone="+919800000043", override_capacity=True)
    assert denied.code == ErrorCode.FORBIDDEN
    ok = _create(tenant, 20, phone="+919800000043", override_capacity=True, actor=STAFF)
    assert ok.ok and ok.reservation.is_override and ok.reservation.resource_id is None
    with tenant_session(tenant.business_id) as db:
        assert (
            db.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.action == "reservation.override")
            )
            == 1
        )


def test_caller_verification_requires_code_plus_second_factor(tenant: Tenant):
    r = _create(tenant, 19, phone="+919811111111", name="Ravi Kumar").reservation
    with tenant_session(tenant.business_id) as db:
        eng = ReservationEngine(db, tenant.business_id)
        assert eng.find_for_caller(r.confirmation_code, "+919811111111", None) is not None
        assert eng.find_for_caller(r.confirmation_code, None, "ravi") is not None
        assert eng.find_for_caller(r.confirmation_code, "+919899999999", "someone else") is None
        assert (
            eng.find_for_caller("000000", "+919811111111", "Ravi Kumar") is None
        )  # phone alone is not enough
        assert eng.find_for_caller("", "+919811111111", "Ravi Kumar") is None
