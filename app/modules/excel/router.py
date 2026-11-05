from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response

from app.modules.audit.service import record_audit
from app.modules.auth.deps import TenantContext, require
from app.modules.auth.permissions import P
from app.modules.excel import service as xl
from app.modules.reservations.engine import ReservationEngine
from app.modules.reservations.schemas import Actor
from app.modules.tenancy.service import default_location, get_location

router = APIRouter(prefix="/excel", tags=["excel"])
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD = 5 * 1024 * 1024


def _file(data: bytes, name: str) -> Response:
    return Response(
        content=data, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


async def _read(file: UploadFile) -> bytes:
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large")
    if not data.startswith(b"PK"):
        raise HTTPException(415, "Expected an .xlsx file")
    return data


@router.get("/reservations.xlsx")
def export_reservations(
    start: date,
    end: date,
    location_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_READ)),
) -> Response:
    if (end - start).days > 366 or end < start:
        raise HTTPException(422, "Range must be 0-366 days")
    loc = (
        get_location(ctx.db, ctx.business_id, location_id)
        if location_id
        else default_location(ctx.db, ctx.business_id)
    )
    tz = ZoneInfo(loc.timezone)
    rows = ReservationEngine(ctx.db, ctx.business_id).list_reservations(
        location_id=loc.id,
        start=datetime.combine(start, time.min, tz),
        end=datetime.combine(end + timedelta(days=1), time.min, tz),
        limit=2000,
    )
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="export.reservations",
        entity_type="reservation",
        entity_id=None,
        details={"start": start.isoformat(), "end": end.isoformat(), "rows": len(rows)},
        ip=ctx.ip,
    )
    ctx.db.commit()
    data = xl.export_reservations(rows, tz, reveal_phone=P.CUSTOMERS_WRITE in ctx.permissions)
    return _file(data, f"reservations_{start}_{end}.xlsx")


@router.get("/weekly-schedule.xlsx")
def export_week(
    week_start: date,
    location_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_READ)),
) -> Response:
    loc = (
        get_location(ctx.db, ctx.business_id, location_id)
        if location_id
        else default_location(ctx.db, ctx.business_id)
    )
    tz = ZoneInfo(loc.timezone)
    rows = ReservationEngine(ctx.db, ctx.business_id).list_reservations(
        location_id=loc.id,
        start=datetime.combine(week_start, time.min, tz),
        end=datetime.combine(week_start + timedelta(days=7), time.min, tz),
        status="confirmed",
    )
    return _file(xl.export_weekly_schedule(rows, week_start, tz), f"schedule_{week_start}.xlsx")


@router.get("/templates/{name}.xlsx")
def template(name: str, ctx: TenantContext = Depends(require(P.CONFIG_READ))) -> Response:
    if name == "reservations":
        return _file(xl.reservations_template(), "reservations_import_template.xlsx")
    if name == "hours":
        return _file(xl.hours_template(), "operating_hours_template.xlsx")
    raise HTTPException(404, "Unknown template")


@router.post("/reservations/import")
async def import_reservations(
    file: UploadFile = File(...),
    location_id: uuid.UUID | None = None,
    ctx: TenantContext = Depends(require(P.RESERVATIONS_WRITE)),
) -> dict[str, Any]:
    data = await _read(file)
    loc = (
        get_location(ctx.db, ctx.business_id, location_id)
        if location_id
        else default_location(ctx.db, ctx.business_id)
    )
    try:
        results = xl.import_reservations(
            ctx.db, ctx.business_id, loc, data, Actor(type="import", id=ctx.actor_id, ip=ctx.ip)
        )
    except ValueError as exc:
        ctx.db.rollback()
        raise HTTPException(422, str(exc)) from exc
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="import.reservations",
        entity_type="reservation",
        entity_id=None,
        details={"rows": len(results), "created": sum(r["ok"] for r in results)},
        ip=ctx.ip,
    )
    ctx.db.commit()
    return {
        "created": sum(1 for r in results if r["ok"] and not r.get("replay")),
        "failed": sum(1 for r in results if not r["ok"]),
        "rows": results,
    }


@router.post("/locations/{location_id}/hours/import")
async def import_hours(
    location_id: uuid.UUID,
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(require(P.CONFIG_WRITE)),
) -> dict[str, Any]:
    data = await _read(file)
    loc = get_location(ctx.db, ctx.business_id, location_id)
    try:
        hours = xl.import_operating_hours(data)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    before = loc.operating_hours
    loc.operating_hours = hours
    record_audit(
        ctx.db,
        business_id=ctx.business_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="location.hours_imported",
        entity_type="location",
        entity_id=loc.id,
        details={"before": before, "after": hours},
        ip=ctx.ip,
    )
    ctx.db.commit()
    return {"operating_hours": hours}
