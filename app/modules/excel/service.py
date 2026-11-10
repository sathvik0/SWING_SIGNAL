"""Excel import/export (prototype convenience). PostgreSQL stays authoritative:
imports go through the reservation engine row by row (validation, capacity,
idempotency), never by bulk-writing tables."""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy.orm import Session

from app.models import BusinessLocation, Reservation
from app.modules.reservations.engine import ReservationEngine
from app.modules.reservations.schemas import Actor, CreateReservationIn, CustomerIn
from app.modules.tenancy.schemas import WEEKDAYS, validate_operating_hours

MAX_ROWS = 2000
RES_HEADERS = [
    "Confirmation code",
    "Date",
    "Start",
    "End",
    "Party size",
    "Customer",
    "Phone",
    "Status",
    "Table/Resource",
    "Source",
    "Special requests",
]
IMPORT_HEADERS = ["date", "time", "party_size", "customer_name", "phone", "special_requests"]


def _sanitize(v: Any) -> Any:
    # Prevent spreadsheet formula injection from user-supplied text.
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
        return "'" + v
    return v


def _book(headers: list[str]) -> tuple[Workbook, Any]:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="334155")
    return wb, ws


def _bytes(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_reservations(rows: list[Reservation], tz: ZoneInfo, *, reveal_phone: bool) -> bytes:
    wb, ws = _book(RES_HEADERS)
    ws.title = "Reservations"
    for r in rows:
        s, e = r.starts_at.astimezone(tz), r.ends_at.astimezone(tz)
        phone = r.customer.phone_e164 if (r.customer and reveal_phone) else None
        ws.append(
            [
                _sanitize(x)
                for x in [
                    r.confirmation_code,
                    s.date(),
                    s.strftime("%H:%M"),
                    e.strftime("%H:%M"),
                    r.party_size,
                    r.customer.full_name if r.customer else "",
                    phone or "",
                    r.status.value,
                    r.resource.name if r.resource else "",
                    r.source.value,
                    r.special_requests,
                ]
            ]
        )
    for col, width in zip("ABCDEFGHIJK", [16, 12, 8, 8, 10, 24, 16, 12, 16, 12, 30], strict=True):
        ws.column_dimensions[col].width = width
    return _bytes(wb)


def export_weekly_schedule(rows: list[Reservation], week_start: date, tz: ZoneInfo) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for i in range(7):
        d = week_start + timedelta(days=i)
        ws = wb.create_sheet(d.strftime("%a %d %b"))
        ws.append(["Time", "Party", "Name", "Table/Resource", "Status", "Code"])
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in sorted(
            (r for r in rows if r.starts_at.astimezone(tz).date() == d), key=lambda r: r.starts_at
        ):
            ws.append(
                [
                    _sanitize(x)
                    for x in [
                        r.starts_at.astimezone(tz).strftime("%H:%M"),
                        r.party_size,
                        r.customer.full_name if r.customer else "",
                        r.resource.name if r.resource else "",
                        r.status.value,
                        r.confirmation_code,
                    ]
                ]
            )
    return _bytes(wb)


def _cell_date(v: Any) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v).strip())


def _cell_time(v: Any) -> time:
    if isinstance(v, datetime):
        return v.time()
    if isinstance(v, time):
        return v
    return time.fromisoformat(str(v).strip())


def _cell_phone(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def import_reservations(
    db: Session, business_id: uuid.UUID, location: BusinessLocation, content: bytes, actor: Actor
) -> list[dict[str, Any]]:
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    header = [str(h or "").strip().lower() for h in rows[0]]
    missing = [h for h in IMPORT_HEADERS[:5] if h not in header]
    if missing:
        raise ValueError(f"missing columns: {', '.join(missing)}")
    if len(rows) - 1 > MAX_ROWS:
        raise ValueError(f"at most {MAX_ROWS} rows per import")
    idx = {h: header.index(h) for h in IMPORT_HEADERS if h in header}
    tz = ZoneInfo(location.timezone)
    engine = ReservationEngine(db, business_id)
    results: list[dict[str, Any]] = []
    for n, row in enumerate(rows[1:], start=2):
        if not any(row):
            continue
        try:
            d = _cell_date(row[idx["date"]])
            tm = _cell_time(row[idx["time"]])
            cmd = CreateReservationIn(
                location_id=location.id,
                starts_at=datetime.combine(d, tm, tz),
                party_size=int(row[idx["party_size"]]),
                customer=CustomerIn(
                    full_name=str(row[idx["customer_name"]]).strip(), phone=_cell_phone(row[idx["phone"]])
                ),
                special_requests=str(row[idx["special_requests"]] or "") if "special_requests" in idx else "",
                source="import",
            )
        except (ValueError, TypeError, KeyError) as exc:
            results.append({"row": n, "ok": False, "code": "INVALID_ROW", "message": str(exc)[:200]})
            continue
        key = (
            "import:"
            + hashlib.sha256(repr((d, tm, cmd.party_size, cmd.customer.phone)).encode()).hexdigest()[:32]
        )
        sp = db.begin_nested()
        res = engine.create_reservation(cmd, actor, idempotency_key=key)
        if res.ok:
            sp.commit()
        else:
            sp.rollback()
        results.append(
            {
                "row": n,
                "ok": res.ok,
                "code": res.code,
                "message": res.message,
                "confirmation_code": res.reservation.confirmation_code if res.reservation else None,
                "replay": res.idempotent_replay,
            }
        )
    return results


def import_operating_hours(content: bytes) -> dict[str, list[list[str]]]:
    """Expected sheet: columns `day` (mon..sun or Monday..), `open`, `close`; one row per window."""
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    rows = list(wb.active.iter_rows(values_only=True))
    header = [str(h or "").strip().lower() for h in rows[0]] if rows else []
    if not {"day", "open", "close"} <= set(header):
        raise ValueError("expected columns: day, open, close")
    i_day, i_open, i_close = header.index("day"), header.index("open"), header.index("close")
    hours: dict[str, list[list[str]]] = {d: [] for d in WEEKDAYS}
    for row in rows[1:]:
        if not row or row[i_day] is None:
            continue
        day = str(row[i_day]).strip().lower()[:3]
        if day not in WEEKDAYS:
            raise ValueError(f"unknown day {row[i_day]!r}")
        if row[i_open] in (None, "", "closed"):
            continue
        hours[day].append(
            [_cell_time(row[i_open]).strftime("%H:%M"), _cell_time(row[i_close]).strftime("%H:%M")]
        )
    return validate_operating_hours(hours)


def hours_template() -> bytes:
    wb, ws = _book(["day", "open", "close"])
    for d in WEEKDAYS:
        ws.append([d, "12:00", "15:00"])
        ws.append([d, "18:00", "23:00"])
    return _bytes(wb)


def reservations_template() -> bytes:
    wb, ws = _book(IMPORT_HEADERS)
    ws.append(
        [
            (date.today() + timedelta(days=3)).isoformat(),
            "19:30",
            4,
            "Sample Guest",
            "+919800000000",
            "Window seat",
        ]
    )
    return _bytes(wb)
