"""Reservation engine: the only component allowed to change reservation state.

Concurrency strategy
--------------------
* Every operation that consumes capacity takes a transaction-scoped advisory lock
  per (location, local date) before reading occupancy, so availability checks and
  inserts for the same day are serialized (locks are taken in sorted order to
  avoid deadlocks when a modification moves across days).
* A PostgreSQL exclusion constraint (`ex_reservations_no_overlap`) additionally
  guarantees that no two active reservations overlap on the same resource, even
  if a future code path forgets to lock.
* All state-changing operations accept an idempotency key; successful results are
  persisted in the same transaction and replayed on retry.

The engine never commits: the caller owns the unit of work, so the reservation,
history, audit entry and notification outbox row commit atomically.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.phone import mask_phone, normalize_phone
from app.models import (
    ACTIVE_RESERVATION_STATUSES,
    AvailabilitySlot,
    BusinessCustomer,
    BusinessLocation,
    Customer,
    IdempotencyRecord,
    Reservation,
    ReservationChangeHistory,
    ReservationResource,
    ReservationSource,
    ReservationStatus,
)
from app.modules.audit.service import record_audit
from app.modules.notifications.outbox import enqueue_reservation_notification
from app.modules.reservations.schemas import (
    Actor,
    AvailabilityQuery,
    AvailabilityResult,
    CancelReservationIn,
    CreateReservationIn,
    CustomerIn,
    ErrorCode,
    ModifyReservationIn,
    OperationResult,
    ReservationOut,
    SlotOut,
)
from app.modules.tenancy.schemas import WEEKDAYS
from app.modules.tenancy.service import BusinessConfig, get_location, load_config

Window = tuple[datetime, datetime]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _hash_payload(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def reservation_out(r: Reservation) -> ReservationOut:
    out = ReservationOut.model_validate(r)
    # Always express times in the location's own timezone. Staff read and edit these values; a UTC
    # timestamp shown as "14:00" for a 7:30 PM booking is wrong to a person and dangerous to a form.
    if r.location is not None:
        tz = ZoneInfo(r.location.timezone)
        out.starts_at, out.ends_at = r.starts_at.astimezone(tz), r.ends_at.astimezone(tz)
        if out.cancelled_at is not None:
            out.cancelled_at = out.cancelled_at.astimezone(tz)
        out.timezone = r.location.timezone
    out.status = r.status.value if hasattr(r.status, "value") else str(r.status)
    out.source = r.source.value if hasattr(r.source, "value") else str(r.source)
    if r.customer is not None:
        out.customer_name = r.customer.full_name
        out.customer_phone_masked = mask_phone(r.customer.phone_e164)
    if r.resource is not None:
        out.resource_name = r.resource.name
    return out


class ReservationEngine:
    def __init__(
        self,
        db: Session,
        business_id: uuid.UUID,
        *,
        now: Callable[[], datetime] = _utcnow,
        config: BusinessConfig | None = None,
    ) -> None:
        self.db = db
        self.business_id = business_id
        self._now = now
        self._config = config
        self._idem_record_id: uuid.UUID | None = None

    # ------------------------------------------------------------------ helpers
    @property
    def config(self) -> BusinessConfig:
        if self._config is None:
            self._config = load_config(self.db, self.business_id)
        return self._config

    def _location(self, location_id: uuid.UUID) -> BusinessLocation:
        return get_location(self.db, self.business_id, location_id)

    @staticmethod
    def _tz(loc: BusinessLocation) -> ZoneInfo:
        return ZoneInfo(loc.timezone)

    def _localize(self, loc: BusinessLocation, dt: datetime) -> datetime:
        tz = self._tz(loc)
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)

    def opening_windows(self, loc: BusinessLocation, on_date: date) -> list[Window]:
        return self._windows(loc, on_date)[0]

    def next_opening(self, loc: BusinessLocation, now: datetime) -> tuple[bool, datetime | None]:
        """(open right now, start of the next opening window within 14 days)."""
        local = now.astimezone(self._tz(loc))
        for offset in range(15):
            for ws, we in self.opening_windows(loc, local.date() + timedelta(days=offset)):
                if ws <= now < we:
                    return True, None
                if ws > now:
                    return False, ws
        return False, None

    def _windows(self, loc: BusinessLocation, on_date: date) -> tuple[list[Window], int | None, str | None]:
        """Opening windows for a local date, honoring date-specific overrides."""
        tz = self._tz(loc)
        override = self.db.scalar(
            select(AvailabilitySlot).where(
                AvailabilitySlot.business_id == self.business_id,
                AvailabilitySlot.location_id == loc.id,
                AvailabilitySlot.on_date == on_date,
            )
        )
        if override is not None:
            if override.is_closed:
                return [], None, override.reason or "closed"
            assert override.opens_at and override.closes_at
            return (
                [
                    (
                        datetime.combine(on_date, override.opens_at, tz),
                        datetime.combine(on_date, override.closes_at, tz),
                    )
                ],
                override.capacity_override,
                None,
            )
        raw = (loc.operating_hours or {}).get(WEEKDAYS[on_date.weekday()], [])
        windows = [
            (
                datetime.combine(on_date, time.fromisoformat(a), tz),
                datetime.combine(on_date, time.fromisoformat(b), tz),
            )
            for a, b in raw
        ]
        return windows, None, None if windows else "closed"

    def _lock_days(self, location_id: uuid.UUID, days: list[date]) -> None:
        for d in sorted(set(days)):
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                {"k": f"rsv:{location_id}:{d.isoformat()}"},
            )

    def _active_reservations(
        self, location_id: uuid.UUID, start: datetime, end: datetime, exclude_id: uuid.UUID | None
    ) -> list[Reservation]:
        stmt = select(Reservation).where(
            Reservation.business_id == self.business_id,
            Reservation.location_id == location_id,
            Reservation.status.in_(ACTIVE_RESERVATION_STATUSES),
            Reservation.starts_at < end,
            Reservation.ends_at > start,
        )
        if exclude_id:
            stmt = stmt.where(Reservation.id != exclude_id)
        return list(self.db.scalars(stmt).unique())

    def _resources(self, location_id: uuid.UUID) -> list[ReservationResource]:
        return list(
            self.db.scalars(
                select(ReservationResource)
                .where(
                    ReservationResource.business_id == self.business_id,
                    ReservationResource.location_id == location_id,
                    ReservationResource.is_active.is_(True),
                )
                .order_by(ReservationResource.max_capacity, ReservationResource.name)
            )
        )

    def _capacity_at(
        self,
        start: datetime,
        end: datetime,
        party_size: int,
        existing: list[Reservation],
        resources: list[ReservationResource],
        capacity_override: int | None,
    ) -> tuple[bool, int, ReservationResource | None]:
        """Returns (available, remaining_capacity, chosen_resource)."""
        overlapping = [r for r in existing if r.starts_at < end and r.ends_at > start]
        if self.config.booking.capacity_mode == "resources":
            busy = {r.resource_id for r in overlapping if r.resource_id}
            fitting = [
                res
                for res in resources
                if res.min_capacity <= party_size <= res.max_capacity and res.id not in busy
            ]
            return (bool(fitting), len(fitting), fitting[0] if fitting else None)
        capacity = capacity_override if capacity_override is not None else self.config.booking.pooled_capacity
        # Peak concurrent occupancy within [start, end) via sweep line.
        events: list[tuple[datetime, int]] = []
        for r in overlapping:
            events.append((max(r.starts_at, start), r.party_size))
            events.append((min(r.ends_at, end), -r.party_size))
        events.sort(key=lambda e: (e[0], e[1]))
        peak = cur = 0
        for _, delta in events:
            cur += delta
            peak = max(peak, cur)
        remaining = capacity - peak
        return (remaining >= party_size, max(remaining, 0), None)

    def _no_resource_fits(self, resources: list[ReservationResource], party_size: int) -> bool:
        """True when no single resource could ever take this party, on any date. Reporting this as
        "fully booked" would send the caller hunting for another time that cannot exist."""
        return self.config.booking.capacity_mode == "resources" and not any(
            res.min_capacity <= party_size <= res.max_capacity for res in resources
        )

    def _no_fit_message(self, party_size: int) -> str:
        label = self.config.booking.resource_label
        return f"We don't have a single {label} for a group of {party_size}; our team can arrange it."

    def _validate(
        self, loc: BusinessLocation, start: datetime, end: datetime, party_size: int, *, staff: bool = False
    ) -> tuple[str, str, int | None]:
        """Policy validation. Returns (code, message, capacity_override).
        Staff may book inside the minimum-notice window (walk-ins, phone bookings at the desk);
        every other rule applies to everyone."""
        bp = self.config.booking
        if not bp.min_party_size <= party_size <= bp.max_party_size:
            return (
                ErrorCode.INVALID_PARTY_SIZE,
                f"Party size must be between {bp.min_party_size} and {bp.max_party_size}.",
                None,
            )
        now = self._now()
        if start <= now:
            return ErrorCode.INVALID_DATE, "That time is in the past.", None
        if not staff and start < now + timedelta(minutes=bp.min_lead_time_minutes):
            return (
                ErrorCode.TOO_SOON,
                f"Bookings need at least {bp.min_lead_time_minutes} minutes notice.",
                None,
            )
        local_start = start.astimezone(self._tz(loc))
        today_local = now.astimezone(self._tz(loc)).date()
        if (local_start.date() - today_local).days > bp.max_advance_days:
            return ErrorCode.TOO_FAR_AHEAD, f"Bookings open {bp.max_advance_days} days in advance.", None
        windows, cap_override, closed_reason = self._windows(loc, local_start.date())
        if not windows:
            return ErrorCode.CLOSED, f"We are closed on that day ({closed_reason}).", None
        if not any(ws <= start and end <= we for ws, we in windows):
            return ErrorCode.OUTSIDE_HOURS, "That time is outside our booking hours.", None
        return ErrorCode.OK, "", cap_override

    # ------------------------------------------------------------------ idempotency
    def _idem_begin(self, operation: str, key: str | None, payload: dict[str, Any]) -> OperationResult | None:
        self._idem_record_id = None
        if not key:
            return None
        req_hash = _hash_payload(payload)
        new_id = uuid.uuid4()
        # Blocks on a concurrent in-flight request with the same key until it commits/rolls back.
        inserted = self.db.execute(
            insert(IdempotencyRecord)
            .values(
                id=new_id, business_id=self.business_id, operation=operation, key=key, request_hash=req_hash
            )
            .on_conflict_do_nothing(index_elements=["business_id", "operation", "key"])
            .returning(IdempotencyRecord.id)
        ).scalar()
        if inserted:
            self._idem_record_id = new_id
            return None
        rec = self.db.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.business_id == self.business_id,
                IdempotencyRecord.operation == operation,
                IdempotencyRecord.key == key,
            )
        )
        if rec is None or rec.request_hash != req_hash:
            return OperationResult(
                ok=False,
                code=ErrorCode.IDEMPOTENCY_CONFLICT,
                message="Idempotency key was reused with a different request.",
            )
        if rec.completed and rec.response:
            replay = OperationResult.model_validate(rec.response)
            replay.idempotent_replay = True
            return replay
        return OperationResult(
            ok=False, code=ErrorCode.IDEMPOTENCY_CONFLICT, message="Request is still in progress."
        )

    def _idem_finish(self, result: OperationResult) -> OperationResult:
        if self._idem_record_id is not None:
            if result.ok:
                self.db.execute(
                    update(IdempotencyRecord)
                    .where(IdempotencyRecord.id == self._idem_record_id)
                    .values(response=result.model_dump(mode="json"), completed=True)
                )
            else:
                # Business failures are not cached: a retry re-evaluates current availability.
                self.db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id == self._idem_record_id))
            self._idem_record_id = None
        return result

    # ------------------------------------------------------------------ queries
    def check_availability(self, q: AvailabilityQuery) -> AvailabilityResult:
        loc = self._location(q.location_id)
        bp = self.config.booking
        duration = timedelta(minutes=q.duration_minutes or bp.default_duration_minutes)
        base = AvailabilityResult(
            ok=False, code=ErrorCode.OK, message="", on_date=q.on_date, party_size=q.party_size
        )
        if not bp.min_party_size <= q.party_size <= bp.max_party_size:
            base.code = ErrorCode.INVALID_PARTY_SIZE
            base.message = f"Party size must be between {bp.min_party_size} and {bp.max_party_size}."
            return base
        windows, cap_override, closed_reason = self._windows(loc, q.on_date)
        if not windows:
            base.code, base.message = (
                ErrorCode.CLOSED,
                f"Closed on {q.on_date.isoformat()} ({closed_reason}).",
            )
            return base
        day_start, day_end = windows[0][0], windows[-1][1]
        existing = self._active_reservations(loc.id, day_start, day_end, q.exclude_reservation_id)
        resources = self._resources(loc.id)
        if self._no_resource_fits(resources, q.party_size):
            base.code, base.message = ErrorCode.NO_SUITABLE_RESOURCE, self._no_fit_message(q.party_size)
            return base
        now = self._now()
        step = timedelta(minutes=bp.slot_interval_minutes)
        slots: list[SlotOut] = []
        for ws, we in windows:
            t = ws
            while t + duration <= we:
                end = t + duration
                if t >= now + timedelta(minutes=bp.min_lead_time_minutes):
                    ok, remaining, _ = self._capacity_at(
                        t, end, q.party_size, existing, resources, cap_override
                    )
                    slots.append(
                        SlotOut(starts_at=t, ends_at=end, available=ok, remaining_capacity=remaining)
                    )
                t += step
        base.slots = slots
        if q.preferred_time is not None:
            tz = self._tz(loc)
            pref = datetime.combine(q.on_date, q.preferred_time, tz)
            pend = pref + duration
            code, msg, _ = self._validate(loc, pref, pend, q.party_size)
            if code == ErrorCode.OK:
                ok, remaining, _ = self._capacity_at(
                    pref, pend, q.party_size, existing, resources, cap_override
                )
                base.requested = SlotOut(
                    starts_at=pref, ends_at=pend, available=ok, remaining_capacity=remaining
                )
                code = ErrorCode.OK if ok else ErrorCode.UNAVAILABLE
                msg = "Available." if ok else "That time is fully booked."
            base.code, base.message, base.ok = code, msg, code == ErrorCode.OK
            if not base.ok:
                free = [s for s in slots if s.available]
                free.sort(key=lambda s: abs((s.starts_at - pref).total_seconds()))
                base.alternatives = sorted(free[: bp.max_alternatives], key=lambda s: s.starts_at)
        else:
            base.ok = any(s.available for s in slots)
            base.code = ErrorCode.OK if base.ok else ErrorCode.UNAVAILABLE
            base.message = "Availability retrieved." if base.ok else "Fully booked on that date."
        return base

    def get_reservation(self, reservation_id: uuid.UUID, *, for_update: bool = False) -> Reservation | None:
        stmt = select(Reservation).where(
            Reservation.id == reservation_id, Reservation.business_id == self.business_id
        )
        if for_update:
            stmt = stmt.with_for_update(of=Reservation).execution_options(populate_existing=True)
        return self.db.scalars(stmt).unique().first()

    def list_reservations(
        self,
        *,
        location_id: uuid.UUID | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        status: str | None = None,
        customer_id: uuid.UUID | None = None,
        limit: int = 500,
    ) -> list[Reservation]:
        stmt = select(Reservation).where(Reservation.business_id == self.business_id)
        if location_id:
            stmt = stmt.where(Reservation.location_id == location_id)
        if start:
            stmt = stmt.where(Reservation.starts_at >= start)
        if end:
            stmt = stmt.where(Reservation.starts_at < end)
        if status:
            stmt = stmt.where(Reservation.status == status)
        if customer_id:
            stmt = stmt.where(Reservation.customer_id == customer_id)
        return list(self.db.scalars(stmt.order_by(Reservation.starts_at).limit(min(limit, 2000))).unique())

    def find_for_caller(
        self, confirmation_code: str, caller_phone: str | None, caller_name: str | None
    ) -> Reservation | None:
        """Caller verification for voice: the confirmation code is required and must be backed
        by a second factor (matching caller ID *or* matching name). A phone number alone is
        never sufficient, because caller ID can be spoofed."""
        code = "".join(ch for ch in (confirmation_code or "") if ch.isalnum()).upper()
        if not code:
            return None
        r = (
            self.db.scalars(
                select(Reservation).where(
                    Reservation.business_id == self.business_id, Reservation.confirmation_code == code
                )
            )
            .unique()
            .first()
        )
        if r is None or r.customer is None:
            return None
        phone_ok = bool(caller_phone) and normalize_phone(caller_phone) == r.customer.phone_e164
        name_ok = False
        if caller_name and r.customer.full_name:
            given = {t for t in caller_name.lower().split() if len(t) > 1}
            stored = {t for t in r.customer.full_name.lower().split() if len(t) > 1}
            name_ok = bool(given & stored)
        return r if (phone_ok or name_ok) else None

    def cancellation_assessment(self, r: Reservation) -> dict[str, Any]:
        cp = self.config.cancellation
        hours_until = (r.starts_at - self._now()).total_seconds() / 3600
        allowed = hours_until > 0 or cp.allow_cancellation_after_start
        late = hours_until < cp.free_cancellation_hours
        return {
            "allowed": allowed,
            "late": late,
            "hours_until": round(hours_until, 2),
            "fee_text": cp.late_cancellation_fee if late else None,
            "policy_text": cp.policy_text,
        }

    # ------------------------------------------------------------------ commands
    def _upsert_customer(self, loc: BusinessLocation, c: CustomerIn) -> Customer:
        phone = normalize_phone(c.phone)
        if phone is None:
            raise ValueError("invalid phone")
        cid = self.db.execute(
            insert(Customer)
            .values(
                id=uuid.uuid4(),
                business_id=self.business_id,
                phone_e164=phone,
                full_name=c.full_name,
                email=c.email,
                whatsapp_opt_in=c.whatsapp_opt_in,
            )
            .on_conflict_do_update(
                index_elements=["business_id", "phone_e164"],
                set_={"full_name": func.coalesce(Customer.full_name, c.full_name), "updated_at": func.now()},
            )
            .returning(Customer.id)
        ).scalar_one()
        self.db.execute(
            insert(BusinessCustomer)
            .values(
                id=uuid.uuid4(),
                business_id=self.business_id,
                customer_id=cid,
                location_id=loc.id,
                total_reservations=1,
                last_interaction_at=func.now(),
            )
            .on_conflict_do_update(
                index_elements=["business_id", "customer_id", "location_id"],
                set_={
                    "total_reservations": BusinessCustomer.total_reservations + 1,
                    "last_interaction_at": func.now(),
                },
            )
        )
        customer = self.db.get(Customer, cid)
        assert customer is not None
        return customer

    def _new_code(self) -> str:
        for _ in range(20):
            code = f"{secrets.randbelow(900000) + 100000}"
            exists = self.db.scalar(
                select(func.count())
                .select_from(Reservation)
                .where(Reservation.business_id == self.business_id, Reservation.confirmation_code == code)
            )
            if not exists:
                return code
        raise RuntimeError("could not allocate confirmation code")

    def _history(
        self, r: Reservation, action: str, actor: Actor, changes: dict[str, Any], reason: str | None
    ) -> None:
        self.db.add(
            ReservationChangeHistory(
                business_id=self.business_id,
                reservation_id=r.id,
                action=action,
                actor_type=actor.type,
                actor_id=actor.id,
                changes=changes,
                reason=reason,
            )
        )

    def create_reservation(
        self, cmd: CreateReservationIn, actor: Actor, idempotency_key: str | None = None
    ) -> OperationResult:
        replay = self._idem_begin("create_reservation", idempotency_key, cmd.model_dump(mode="json"))
        if replay:
            return replay
        return self._idem_finish(self._create(cmd, actor))

    def _create(self, cmd: CreateReservationIn, actor: Actor) -> OperationResult:
        if cmd.override_capacity and not actor.can_override:
            return OperationResult(
                ok=False, code=ErrorCode.FORBIDDEN, message="Capacity override not permitted."
            )
        loc = self._location(cmd.location_id)
        start = self._localize(loc, cmd.starts_at)
        duration = timedelta(minutes=cmd.duration_minutes or self.config.booking.default_duration_minutes)
        end = start + duration
        code, msg, cap_override = self._validate(loc, start, end, cmd.party_size, staff=actor.type == "user")
        if code != ErrorCode.OK:
            return OperationResult(ok=False, code=code, message=msg)
        if normalize_phone(cmd.customer.phone) is None:
            return OperationResult(ok=False, code="INVALID_PHONE", message="Phone number is invalid.")

        self._lock_days(loc.id, [start.date()])
        existing = self._active_reservations(loc.id, start, end, None)
        resources = self._resources(loc.id)
        available, _, resource = self._capacity_at(
            start, end, cmd.party_size, existing, resources, cap_override
        )
        if not available and not cmd.override_capacity:
            if self._no_resource_fits(resources, cmd.party_size):
                return OperationResult(
                    ok=False,
                    code=ErrorCode.NO_SUITABLE_RESOURCE,
                    message=self._no_fit_message(cmd.party_size),
                )
            alts = self.check_availability(
                AvailabilityQuery(
                    location_id=loc.id,
                    on_date=start.date(),
                    party_size=cmd.party_size,
                    preferred_time=start.timetz().replace(tzinfo=None),
                    duration_minutes=int(duration.total_seconds() // 60),
                )
            ).alternatives
            return OperationResult(
                ok=False, code=ErrorCode.UNAVAILABLE, message="That time is fully booked.", alternatives=alts
            )

        customer = self._upsert_customer(loc, cmd.customer)
        r = Reservation(
            business_id=self.business_id,
            location_id=loc.id,
            customer_id=customer.id,
            resource_id=resource.id if resource else None,
            call_id=cmd.call_id,
            confirmation_code=self._new_code(),
            party_size=cmd.party_size,
            starts_at=start,
            ends_at=end,
            status=ReservationStatus.CONFIRMED,
            source=ReservationSource(cmd.source),
            special_requests=cmd.special_requests,
            is_override=not available,
            created_by_user_id=uuid.UUID(actor.id) if actor.type == "user" and actor.id else None,
        )
        try:
            with self.db.begin_nested():
                self.db.add(r)
                self.db.flush()
        except IntegrityError:
            return OperationResult(
                ok=False, code=ErrorCode.UNAVAILABLE, message="That time was just booked by someone else."
            )
        self.db.refresh(r)
        self._history(
            r, "created", actor, {"starts_at": start.isoformat(), "party_size": cmd.party_size}, None
        )
        record_audit(
            self.db,
            business_id=self.business_id,
            actor_type=actor.type,
            actor_id=actor.id,
            action="reservation.override" if r.is_override else "reservation.created",
            entity_type="reservation",
            entity_id=r.id,
            ip=actor.ip,
            details={"party_size": r.party_size, "starts_at": start.isoformat(), "source": cmd.source},
        )
        enqueue_reservation_notification(self.db, self.config, r, customer, loc, "reservation_created")
        return OperationResult(
            ok=True, code=ErrorCode.OK, message="Reservation confirmed.", reservation=reservation_out(r)
        )

    def modify_reservation(
        self,
        reservation_id: uuid.UUID,
        cmd: ModifyReservationIn,
        actor: Actor,
        idempotency_key: str | None = None,
    ) -> OperationResult:
        payload = {"id": str(reservation_id), **cmd.model_dump(mode="json")}
        replay = self._idem_begin("modify_reservation", idempotency_key, payload)
        if replay:
            return replay
        return self._idem_finish(self._modify(reservation_id, cmd, actor))

    def _modify(self, reservation_id: uuid.UUID, cmd: ModifyReservationIn, actor: Actor) -> OperationResult:
        if cmd.override_capacity and not actor.can_override:
            return OperationResult(
                ok=False, code=ErrorCode.FORBIDDEN, message="Capacity override not permitted."
            )
        current = self.get_reservation(reservation_id)
        if current is None:
            return OperationResult(ok=False, code=ErrorCode.NOT_FOUND, message="Reservation not found.")
        loc = self._location(current.location_id)
        new_start = self._localize(loc, cmd.starts_at) if cmd.starts_at else current.starts_at
        duration = current.ends_at - current.starts_at
        new_end = new_start + duration
        new_party = cmd.party_size or current.party_size
        # Lock both affected days, then the row itself.
        tz = self._tz(loc)
        self._lock_days(loc.id, [current.starts_at.astimezone(tz).date(), new_start.astimezone(tz).date()])
        r = self.get_reservation(reservation_id, for_update=True)
        assert r is not None
        self.db.refresh(r)
        if r.status.value not in ACTIVE_RESERVATION_STATUSES:
            return OperationResult(
                ok=False, code=ErrorCode.NOT_ACTIVE, message=f"Reservation is {r.status.value}."
            )
        if cmd.expected_version is not None and cmd.expected_version != r.version:
            return OperationResult(
                ok=False,
                code=ErrorCode.VERSION_CONFLICT,
                message="Reservation was changed by someone else; reload and retry.",
            )
        if actor.type != "user" and r.starts_at - self._now() < timedelta(
            minutes=self.config.booking.modification_cutoff_minutes
        ):
            return OperationResult(
                ok=False,
                code=ErrorCode.PAST_CUTOFF,
                message="It is too close to the booking time to change it automatically.",
            )
        changes: dict[str, Any] = {}
        if new_start != r.starts_at:
            changes["starts_at"] = [r.starts_at.isoformat(), new_start.isoformat()]
        if new_party != r.party_size:
            changes["party_size"] = [r.party_size, new_party]
        if cmd.special_requests is not None and cmd.special_requests != r.special_requests:
            changes["special_requests"] = [r.special_requests, cmd.special_requests]
        if not changes:
            return OperationResult(
                ok=False,
                code=ErrorCode.NO_CHANGES,
                message="Nothing to change.",
                reservation=reservation_out(r),
            )

        resource = r.resource
        is_override = r.is_override
        if "starts_at" in changes or "party_size" in changes:
            code, msg, cap_override = self._validate(
                loc, new_start, new_end, new_party, staff=actor.type == "user"
            )
            if code != ErrorCode.OK:
                return OperationResult(ok=False, code=code, message=msg)
            existing = self._active_reservations(loc.id, new_start, new_end, r.id)
            resources = self._resources(loc.id)
            available, _, resource = self._capacity_at(
                new_start, new_end, new_party, existing, resources, cap_override
            )
            if not available and not cmd.override_capacity:
                if self._no_resource_fits(resources, new_party):
                    return OperationResult(
                        ok=False, code=ErrorCode.NO_SUITABLE_RESOURCE, message=self._no_fit_message(new_party)
                    )
                alts = self.check_availability(
                    AvailabilityQuery(
                        location_id=loc.id,
                        on_date=new_start.astimezone(tz).date(),
                        party_size=new_party,
                        preferred_time=new_start.astimezone(tz).time(),
                        exclude_reservation_id=r.id,
                        duration_minutes=int(duration.total_seconds() // 60),
                    )
                ).alternatives
                return OperationResult(
                    ok=False,
                    code=ErrorCode.UNAVAILABLE,
                    message="The requested change is not available.",
                    alternatives=alts,
                )
            is_override = not available
        try:
            with self.db.begin_nested():
                if new_start != r.starts_at:
                    r.reminder_sent_at = None  # remind again about the new time
                r.starts_at, r.ends_at, r.party_size = new_start, new_end, new_party
                r.resource_id = resource.id if resource else None
                r.is_override = is_override
                if cmd.special_requests is not None:
                    r.special_requests = cmd.special_requests
                r.version += 1
                self.db.flush()
        except IntegrityError:
            self.db.expire(r)
            return OperationResult(
                ok=False, code=ErrorCode.UNAVAILABLE, message="That time was just booked by someone else."
            )
        self.db.refresh(r)
        self._history(r, "modified", actor, changes, cmd.reason)
        record_audit(
            self.db,
            business_id=self.business_id,
            actor_type=actor.type,
            actor_id=actor.id,
            action="reservation.override" if is_override else "reservation.modified",
            entity_type="reservation",
            entity_id=r.id,
            details={"changes": changes},
            ip=actor.ip,
        )
        enqueue_reservation_notification(self.db, self.config, r, r.customer, loc, "reservation_modified")
        return OperationResult(
            ok=True,
            code=ErrorCode.OK,
            message="Reservation updated.",
            reservation=reservation_out(r),
            details={"changes": changes},
        )

    # Allowed staff-driven lifecycle moves. Cancellation has its own operation (policy + notification).
    _TRANSITIONS: dict[str, set[str]] = {
        "confirmed": {"seated", "no_show", "completed"},
        "seated": {"completed", "confirmed"},
        "no_show": {"confirmed"},
    }

    def set_status(
        self, reservation_id: uuid.UUID, new_status: str, actor: Actor, expected_version: int | None = None
    ) -> OperationResult:
        """Front-of-house status changes (arrived, finished, did not show). Staff only."""
        if actor.type != "user":
            return OperationResult(
                ok=False, code=ErrorCode.FORBIDDEN, message="Only staff can change status."
            )
        r = self.get_reservation(reservation_id, for_update=True)
        if r is None:
            return OperationResult(ok=False, code=ErrorCode.NOT_FOUND, message="Reservation not found.")
        old = r.status.value
        if expected_version is not None and expected_version != r.version:
            return OperationResult(
                ok=False,
                code=ErrorCode.VERSION_CONFLICT,
                message="Reservation was changed by someone else; reload and retry.",
            )
        if new_status not in self._TRANSITIONS.get(old, set()):
            return OperationResult(
                ok=False, code=ErrorCode.INVALID_TRANSITION, message=f"Cannot change {old} to {new_status}."
            )
        try:
            with self.db.begin_nested():
                r.status = ReservationStatus(new_status)
                r.version += 1
                self.db.flush()
        except IntegrityError:
            # Re-activating (e.g. undoing a no-show) can collide with a booking made since.
            self.db.expire(r)
            return OperationResult(
                ok=False, code=ErrorCode.UNAVAILABLE, message="That table has been booked by someone else."
            )
        self._history(r, "status_changed", actor, {"status": [old, new_status]}, None)
        record_audit(
            self.db,
            business_id=self.business_id,
            actor_type=actor.type,
            actor_id=actor.id,
            action="reservation.status_changed",
            entity_type="reservation",
            entity_id=r.id,
            details={"from": old, "to": new_status},
            ip=actor.ip,
        )
        return OperationResult(
            ok=True, code=ErrorCode.OK, message=f"Marked {new_status}.", reservation=reservation_out(r)
        )

    def cancel_reservation(
        self,
        reservation_id: uuid.UUID,
        cmd: CancelReservationIn,
        actor: Actor,
        idempotency_key: str | None = None,
    ) -> OperationResult:
        payload = {"id": str(reservation_id), **cmd.model_dump(mode="json")}
        replay = self._idem_begin("cancel_reservation", idempotency_key, payload)
        if replay:
            return replay
        return self._idem_finish(self._cancel(reservation_id, cmd, actor))

    def _cancel(self, reservation_id: uuid.UUID, cmd: CancelReservationIn, actor: Actor) -> OperationResult:
        r = self.get_reservation(reservation_id, for_update=True)
        if r is None:
            return OperationResult(ok=False, code=ErrorCode.NOT_FOUND, message="Reservation not found.")
        self.db.refresh(r)
        if r.status.value not in ACTIVE_RESERVATION_STATUSES:
            return OperationResult(
                ok=False, code=ErrorCode.NOT_ACTIVE, message=f"Reservation is {r.status.value}."
            )
        if cmd.expected_version is not None and cmd.expected_version != r.version:
            return OperationResult(
                ok=False,
                code=ErrorCode.VERSION_CONFLICT,
                message="Reservation was changed by someone else; reload and retry.",
            )
        assessment = self.cancellation_assessment(r)
        if not assessment["allowed"] and actor.type != "user":
            return OperationResult(
                ok=False,
                code=ErrorCode.PAST_CUTOFF,
                message="This reservation can no longer be cancelled automatically.",
                details=assessment,
            )
        r.status = ReservationStatus.CANCELLED
        r.cancelled_at = self._now()
        r.cancellation_reason = cmd.reason
        r.late_cancellation = bool(assessment["late"])
        r.version += 1
        self.db.flush()
        self.db.execute(
            update(BusinessCustomer)
            .where(
                BusinessCustomer.business_id == self.business_id,
                BusinessCustomer.customer_id == r.customer_id,
                BusinessCustomer.location_id == r.location_id,
            )
            .values(
                total_cancellations=BusinessCustomer.total_cancellations + 1, last_interaction_at=func.now()
            )
        )
        self._history(
            r,
            "cancelled",
            actor,
            {"status": ["confirmed", "cancelled"], "late": assessment["late"]},
            cmd.reason,
        )
        record_audit(
            self.db,
            business_id=self.business_id,
            actor_type=actor.type,
            actor_id=actor.id,
            action="reservation.cancelled",
            entity_type="reservation",
            entity_id=r.id,
            details={"late": assessment["late"], "reason": cmd.reason},
            ip=actor.ip,
        )
        loc = self._location(r.location_id)
        enqueue_reservation_notification(self.db, self.config, r, r.customer, loc, "reservation_cancelled")
        return OperationResult(
            ok=True,
            code=ErrorCode.OK,
            message="Reservation cancelled.",
            reservation=reservation_out(r),
            details=assessment,
        )
