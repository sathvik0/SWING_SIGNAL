from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.config import get_settings
from app.core.errors import DomainError
from app.core.logging import business_id_var, configure_logging, request_id_var
from app.core.ratelimit import limiter
from app.db.session import app_engine
from app.modules.admin.router import router as admin_router
from app.modules.auth.router import router as auth_router
from app.modules.customers.router import router as customers_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.excel.router import router as excel_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.notifications.router import router as notifications_router
from app.modules.recordings.router import router as recordings_router
from app.modules.reservations.router import router as reservations_router
from app.modules.telephony.twilio import configure_providers
from app.modules.telephony.twilio_router import router as twilio_router
from app.modules.tenancy.router import router as tenancy_router
from app.modules.voice.router import router as voice_router

log = logging.getLogger("app")
STATIC = Path(__file__).parent / "static"


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        request_id_var.set(rid[:64])
        business_id_var.set(None)
        client = request.client.host if request.client else "unknown"
        if not limiter.check(f"api:{client}", get_settings().rate_limit_api_per_minute):
            return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429)
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid[:64]
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
        if get_settings().is_production:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        log.info(
            "request",
            extra={
                "extra_fields": {
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                }
            },
        )
        return response


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    configure_providers()  # fails fast if Twilio is selected but not fully configured
    app = FastAPI(
        title="AI Receptionist Platform",
        version="0.1.0",
        docs_url=None if settings.is_production else "/docs",
    )
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Business-Id", "Idempotency-Key"],
    )

    @app.exception_handler(DomainError)
    async def _domain(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            {"detail": {"code": exc.code, "message": exc.message, **exc.details}}, status_code=exc.http_status
        )

    @app.exception_handler(IntegrityError)
    async def _conflict(_: Request, exc: IntegrityError) -> JSONResponse:
        # Unique/foreign-key/check violations are client conflicts, not server faults. No SQL is echoed.
        log.warning("integrity_error", extra={"extra_fields": {"error": type(exc.orig).__name__}})
        return JSONResponse(
            {"detail": "The change conflicts with existing data (duplicate or invalid reference)."},
            status_code=409,
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled_error")
        return JSONResponse(
            {"detail": "Internal server error", "request_id": request_id_var.get()}, status_code=500
        )

    # Specific provider routes first: the generic /telephony/{provider}/... and
    # /messaging/{provider}/... routes would otherwise capture "twilio".
    for r in (
        twilio_router,
        auth_router,
        tenancy_router,
        reservations_router,
        knowledge_router,
        customers_router,
        recordings_router,
        voice_router,
        dashboard_router,
        notifications_router,
        excel_router,
        admin_router,
    ):
        app.include_router(r, prefix="/api/v1")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        """Readiness: verifies the database is reachable (use for load-balancer health checks)."""
        try:
            with app_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception:
            log.exception("readiness_check_failed")
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.get("/simulator", include_in_schema=False)
    def simulator() -> FileResponse:
        return FileResponse(
            STATIC / "simulator.html",
            headers={
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; connect-src 'self'; media-src 'self' blob:"
            },
        )

    return app


app = create_app()
