"""HTTP-level tests: authentication, authorization, tenant isolation and the vertical slice."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.db.session import new_app_session, system_session, tenant_session
from app.main import app
from app.models import AuditLog, Notification, Reservation
from app.modules.admin.service import add_member, get_or_create_user
from app.modules.notifications.providers import MockMessagingProvider, set_provider
from app.modules.notifications.worker import process_outbox
from tests.conftest import PASSWORD, Tenant, future_day

client = TestClient(app)


def login(email: str, password: str = PASSWORD) -> str:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def hdr(token: str, t: Tenant | uuid.UUID) -> dict[str, str]:
    bid = getattr(t, "business_id", t)
    return {"Authorization": f"Bearer {token}", "X-Business-Id": str(bid)}


def member(t: Tenant, role: str) -> str:
    email = f"{role}-{uuid.uuid4().hex[:6]}@example.test"
    with system_session() as db:
        u = get_or_create_user(db, email, role.title(), PASSWORD)
        add_member(db, t.business_id, u.id, role)
        db.commit()
    return login(email)


# ------------------------------------------------------------------ authentication
def test_login_success_and_me(tenant: Tenant):
    token = login(tenant.owner_email)
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["email"] == tenant.owner_email
    assert [m["business_name"] for m in me["memberships"]] == ["Spice Garden"]
    assert "reservations:override" in me["memberships"][0]["permissions"]


def test_login_failures_are_uniform_and_audited(tenant: Tenant):
    r1 = client.post("/api/v1/auth/login", json={"email": tenant.owner_email, "password": "wrong-password!"})
    r2 = client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.test", "password": "wrong-password!"}
    )
    assert r1.status_code == r2.status_code == 401 and r1.json() == r2.json()
    with system_session() as db:
        assert (
            db.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.action == "auth.login_failed")
            )
            == 2
        )


def test_login_rate_limited(tenant: Tenant):
    codes = [
        client.post(
            "/api/v1/auth/login", json={"email": tenant.owner_email, "password": "x" * 12}
        ).status_code
        for _ in range(12)
    ]
    assert 429 in codes


def test_invalid_and_missing_tokens_rejected(tenant: Tenant):
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer junk"}).status_code == 401
    import jwt

    forged = jwt.encode(
        {"sub": str(tenant.owner_id), "typ": "access", "iat": 0, "exp": 9999999999},
        "an-attacker-chosen-secret-that-is-long-enough",
        algorithm="HS256",
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


# ------------------------------------------------------------------ tenant isolation
def test_client_supplied_tenant_id_is_not_trusted(tenant: Tenant, other_tenant: Tenant):
    token = login(tenant.owner_email)
    r = client.get("/api/v1/reservations", headers=hdr(token, other_tenant))
    assert r.status_code == 403
    r = client.get("/api/v1/reservations", headers=hdr(token, uuid.uuid4()))
    assert r.status_code == 403 and r.json()["detail"] == "Not a member of this business"
    assert client.get("/api/v1/reservations", headers={"Authorization": f"Bearer {token}"}).status_code == 400


def test_cross_tenant_object_access_returns_404(tenant: Tenant, other_tenant: Tenant):
    other_token = login(other_tenant.owner_email)
    day = future_day()
    r = client.post(
        "/api/v1/reservations",
        headers=hdr(other_token, other_tenant),
        json={
            "location_id": str(other_tenant.location_id),
            "starts_at": f"{day}T19:00:00",
            "party_size": 2,
            "customer": {"full_name": "Spa Guest", "phone": "+919822222222"},
        },
    )
    assert r.status_code == 201, r.text
    rid = r.json()["reservation"]["id"]
    token = login(tenant.owner_email)
    assert client.get(f"/api/v1/reservations/{rid}", headers=hdr(token, tenant)).status_code == 404
    r = client.post(f"/api/v1/reservations/{rid}/cancel", headers=hdr(token, tenant), json={})
    assert r.status_code == 404
    # Using my business but the other tenant's location id
    r = client.post(
        "/api/v1/reservations",
        headers=hdr(token, tenant),
        json={
            "location_id": str(other_tenant.location_id),
            "starts_at": f"{day}T19:00:00",
            "party_size": 2,
            "customer": {"full_name": "X", "phone": "+919822222223"},
        },
    )
    assert r.status_code == 404
    with tenant_session(other_tenant.business_id) as db:
        assert db.scalar(select(Reservation)).status.value == "confirmed"


def test_database_rls_blocks_unfiltered_queries(tenant: Tenant, other_tenant: Tenant):
    """Even a query with *no* tenant filter only sees the bound tenant's rows."""
    for t in (tenant, other_tenant):
        tok = login(t.owner_email)
        client.post(
            "/api/v1/reservations",
            headers=hdr(tok, t),
            json={
                "location_id": str(t.location_id),
                "starts_at": f"{future_day()}T19:00:00",
                "party_size": 2,
                "customer": {"full_name": "Guest", "phone": "+919844444444"},
            },
        )
    with tenant_session(tenant.business_id) as db:
        rows = db.execute(text("SELECT business_id FROM reservations")).all()
        assert {r[0] for r in rows} == {tenant.business_id}
        assert db.execute(text("SELECT count(*) FROM customers")).scalar() == 1
        assert db.execute(text("SELECT count(*) FROM businesses")).scalar() == 1
    s = new_app_session()  # no tenant bound at all
    try:
        assert s.execute(text("SELECT count(*) FROM reservations")).scalar() == 0
        with pytest.raises(Exception):  # noqa: B017 - RLS WITH CHECK violation
            s.execute(
                text(
                    "INSERT INTO business_knowledge (id, business_id, kind, title, content, tags, "
                    "is_published, created_at, updated_at) VALUES (gen_random_uuid(), :b, 'faq', 't', 'c', "
                    "'[]', true, now(), now())"
                ),
                {"b": other_tenant.business_id},
            )
    finally:
        s.close()


def test_audit_log_is_append_only_for_app_role(tenant: Tenant):
    with tenant_session(tenant.business_id) as db, pytest.raises(Exception):  # noqa: B017 - permission denied
        db.execute(text("DELETE FROM audit_logs"))


# ------------------------------------------------------------------ permissions
def test_viewer_cannot_write_and_receptionist_cannot_override(tenant: Tenant):
    viewer = member(tenant, "viewer")
    body = {
        "location_id": str(tenant.location_id),
        "starts_at": f"{future_day()}T19:00:00",
        "party_size": 2,
        "customer": {"full_name": "A", "phone": "+919855555555"},
    }
    assert client.get("/api/v1/reservations", headers=hdr(viewer, tenant)).status_code == 200
    assert client.post("/api/v1/reservations", headers=hdr(viewer, tenant), json=body).status_code == 403
    assert client.patch("/api/v1/business/config", headers=hdr(viewer, tenant), json={}).status_code == 403
    rec = member(tenant, "receptionist")
    r = client.post(
        "/api/v1/reservations", headers=hdr(rec, tenant), json={**body, "override_capacity": True}
    )
    assert r.status_code == 403 and r.json()["detail"]["code"] == "FORBIDDEN"
    assert (
        client.post(
            "/api/v1/team",
            headers=hdr(rec, tenant),
            json={
                "email": "x@y.test",
                "full_name": "X",
                "role": "owner",
                "temporary_password": "abcdefghijk",
            },
        ).status_code
        == 403
    )
    assert client.post("/api/v1/admin/businesses", headers=hdr(rec, tenant), json={}).status_code == 403


def test_viewer_sees_masked_phone_numbers(tenant: Tenant):
    owner = login(tenant.owner_email)
    client.post(
        "/api/v1/reservations",
        headers=hdr(owner, tenant),
        json={
            "location_id": str(tenant.location_id),
            "starts_at": f"{future_day()}T19:00:00",
            "party_size": 2,
            "customer": {"full_name": "Masked Guest", "phone": "+919866666666"},
        },
    )
    viewer = member(tenant, "viewer")
    c = client.get("/api/v1/customers", headers=hdr(viewer, tenant)).json()[0]
    assert c["phone"] is None and c["phone_masked"].endswith("6666") and "*" in c["phone_masked"]


# ------------------------------------------------------------------ reservations API
def test_reservation_api_idempotency_and_modify_cancel(tenant: Tenant):
    tok = login(tenant.owner_email)
    h = {**hdr(tok, tenant), "Idempotency-Key": "abc-123"}
    body = {
        "location_id": str(tenant.location_id),
        "starts_at": f"{future_day()}T19:00:00",
        "party_size": 4,
        "customer": {"full_name": "Priya", "phone": "+919877777777"},
    }
    a = client.post("/api/v1/reservations", headers=h, json=body).json()
    b = client.post("/api/v1/reservations", headers=h, json=body).json()
    assert a["reservation"]["id"] == b["reservation"]["id"] and b["idempotent_replay"]
    rid = a["reservation"]["id"]
    r = client.patch(
        f"/api/v1/reservations/{rid}",
        headers=hdr(tok, tenant),
        json={"starts_at": f"{future_day()}T20:00:00", "expected_version": 1},
    )
    assert r.status_code == 200 and r.json()["reservation"]["version"] == 2
    stale = client.patch(
        f"/api/v1/reservations/{rid}", headers=hdr(tok, tenant), json={"party_size": 3, "expected_version": 1}
    )
    assert stale.status_code == 409
    detail = client.get(f"/api/v1/reservations/{rid}", headers=hdr(tok, tenant)).json()
    assert [h["action"] for h in detail["history"]] == ["created", "modified"]
    assert (
        client.post(f"/api/v1/reservations/{rid}/cancel", headers=hdr(tok, tenant), json={}).status_code
        == 200
    )


# ------------------------------------------------------------------ the vertical slice over HTTP
def test_vertical_slice_simulator_to_dashboard_to_notification(tenant: Tenant):
    provider = MockMessagingProvider(name="mock-sms")
    set_provider("sms", provider)
    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    start = client.post(
        "/api/v1/voice/simulator/calls",
        headers=h,
        json={"to_number": tenant.phone, "caller_number": "98111 11111"},
    )
    assert start.status_code == 201, start.text
    call_id = start.json()["call_id"]
    assert "AI assistant" in start.json()["text"]

    live = client.get("/api/v1/calls?status=in_progress", headers=h).json()
    assert [c["id"] for c in live] == [call_id]

    day = future_day().strftime("%A")
    for utterance in [f"I want to book a table for 2 on {day} at 7:30 pm", "Name is Kavya"]:
        r = client.post(f"/api/v1/voice/simulator/calls/{call_id}/turns", headers=h, json={"text": utterance})
        assert r.status_code == 200
    assert "Shall I confirm" in r.json()["text"]
    r = client.post(f"/api/v1/voice/simulator/calls/{call_id}/turns", headers=h, json={"text": "yes"}).json()
    assert "confirmed" in r["text"]
    assert any(a["tool"] == "create_reservation" and a["ok"] for a in r["actions"])
    code = re.search(r"code is ((?:\d ){5}\d)", r["text"]).group(1).replace(" ", "")

    # Dashboard reflects it
    res = client.get(f"/api/v1/reservations?on_date={future_day()}", headers=h).json()
    assert len(res) == 1 and res[0]["confirmation_code"] == code and res[0]["source"] == "voice"
    cal = client.get(f"/api/v1/dashboard/calendar?start_date={future_day()}", headers=h).json()
    assert cal["days"][0]["reservations"][0]["code"] == code
    assert any(s["used"] == 1 for s in cal["days"][0]["slots"] if s["time"] == "19:30")

    # Confirmation notification is queued in the outbox and delivered by the worker
    notes = client.get("/api/v1/notifications", headers=h).json()
    assert notes[0]["status"] == "pending"
    assert process_outbox() == 1
    assert provider.sent and code in provider.sent[0]["body"] and provider.sent[0]["to"] == "+919811111111"
    assert client.get("/api/v1/notifications", headers=h).json()[0]["status"] == "sent"

    client.post(f"/api/v1/voice/simulator/calls/{call_id}/turns", headers=h, json={"text": "no that's all"})
    detail = client.get(f"/api/v1/calls/{call_id}", headers=h).json()
    assert detail["status"] == "completed" and detail["outcome"] == "reservation_created"
    assert detail["summary"]["follow_up_required"] is False
    assert detail["transcript"][0]["speaker"] == "agent"
    ov = client.get("/api/v1/dashboard/overview", headers=h).json()
    assert ov["calls_today"] == 1 and ov["ai_resolution_rate"] == 1.0
    an = client.get("/api/v1/analytics", headers=h).json()
    assert an["usage"]["messages_sent"] == 1 and an["reservations_by_source"]["voice"] == 1


def test_simulator_cannot_dial_other_tenants_number(tenant: Tenant, other_tenant: Tenant):
    tok = login(tenant.owner_email)
    r = client.post(
        "/api/v1/voice/simulator/calls",
        headers=hdr(tok, tenant),
        json={"to_number": other_tenant.phone, "caller_number": "+919800000000"},
    )
    assert r.status_code == 404


# ------------------------------------------------------------------ notifications
def _make_reservation(t: Tenant) -> None:
    tok = login(t.owner_email)
    r = client.post(
        "/api/v1/reservations",
        headers=hdr(tok, t),
        json={
            "location_id": str(t.location_id),
            "starts_at": f"{future_day()}T19:00:00",
            "party_size": 2,
            "customer": {"full_name": "Notify Me", "phone": "+919888888888"},
        },
    )
    assert r.status_code == 201


def test_notification_transient_failures_retry_then_succeed(tenant: Tenant):
    provider = MockMessagingProvider(name="mock-sms", fail_plan=["transient", "transient"])
    set_provider("sms", provider)
    _make_reservation(tenant)
    for _ in range(3):
        process_outbox()
    with tenant_session(tenant.business_id) as db:
        n = db.scalar(select(Notification))
        assert n.status.value == "sent" and n.attempts == 3
        assert db.scalar(select(Reservation)).status.value == "confirmed"
    assert len(provider.sent) == 1


def test_notification_permanent_failure_does_not_touch_reservation(tenant: Tenant):
    set_provider("sms", MockMessagingProvider(name="mock-sms", fail_plan=["permanent"]))
    _make_reservation(tenant)
    process_outbox()
    process_outbox()
    with tenant_session(tenant.business_id) as db:
        n = db.scalar(select(Notification))
        assert n.status.value == "failed" and n.attempts == 1
        assert db.scalar(select(Reservation)).status.value == "confirmed"
    tok = login(tenant.owner_email)
    assert (
        client.get("/api/v1/dashboard/overview", headers=hdr(tok, tenant)).json()["failed_notifications"] == 1
    )


def test_notification_gives_up_after_max_attempts(tenant: Tenant):
    set_provider("sms", MockMessagingProvider(name="mock-sms", fail_plan=["transient"] * 10))
    _make_reservation(tenant)
    for _ in range(get_settings().notification_max_attempts + 2):
        process_outbox()
    with tenant_session(tenant.business_id) as db:
        n = db.scalar(select(Notification))
        assert n.status.value == "failed" and n.attempts == get_settings().notification_max_attempts


def test_delivery_status_webhook_requires_signature(tenant: Tenant):
    provider = MockMessagingProvider(name="mock-sms")
    set_provider("sms", provider)
    _make_reservation(tenant)
    process_outbox()
    body = json.dumps({"message_id": provider.sent[0]["id"], "status": "delivered"}).encode()
    assert (
        client.post(
            "/api/v1/messaging/mock/status", content=body, headers={"x-mock-signature": "bad"}
        ).status_code
        == 401
    )
    sig = hmac.new(
        get_settings().telephony_webhook_secret.get_secret_value().encode(), body, hashlib.sha256
    ).hexdigest()
    assert (
        client.post(
            "/api/v1/messaging/mock/status", content=body, headers={"x-mock-signature": sig}
        ).status_code
        == 200
    )
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(Notification)).status.value == "delivered"


# ------------------------------------------------------------------ telephony webhooks
def _signed(payload: dict) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    sig = hmac.new(
        get_settings().telephony_webhook_secret.get_secret_value().encode(), body, hashlib.sha256
    ).hexdigest()
    return body, {"x-mock-signature": sig, "content-type": "application/json"}


def test_mock_telephony_webhook_flow(tenant: Tenant):
    body, h = _signed({"call_id": "pstn-1", "from": "+919811111111", "to": tenant.phone})
    assert (
        client.post(
            "/api/v1/telephony/mock/inbound", content=body, headers={"x-mock-signature": "x"}
        ).status_code
        == 401
    )
    r = client.post("/api/v1/telephony/mock/inbound", content=body, headers=h)
    assert r.status_code == 200 and "AI assistant" in r.json()["say"]
    body, h = _signed({"call_id": "pstn-1", "to": tenant.phone, "text": "what are your opening hours?"})
    r = client.post("/api/v1/telephony/mock/speech", content=body, headers=h)
    assert "12 PM" in r.json()["say"]
    body, h = _signed({"call_id": "pstn-1", "to": tenant.phone, "status": "completed"})
    assert client.post("/api/v1/telephony/mock/status", content=body, headers=h).status_code == 200
    tok = login(tenant.owner_email)
    calls = client.get("/api/v1/calls", headers=hdr(tok, tenant)).json()
    assert calls[0]["status"] == "completed" and calls[0]["outcome"] == "information_provided"


# ------------------------------------------------------------------ recordings
def test_recording_upload_requires_consent_and_signed_url(tenant: Tenant):
    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    call_id = client.post(
        "/api/v1/voice/simulator/calls",
        headers=h,
        json={"to_number": tenant.phone, "caller_number": "+919800000001"},
    ).json()["call_id"]
    files = {"file": ("call.webm", b"\x1a\x45\xdf\xa3fakeaudio", "audio/webm")}
    assert client.post(f"/api/v1/calls/{call_id}/recording", headers=h, files=files).status_code == 409
    cfg = client.get("/api/v1/business/config", headers=h).json()
    agent = {**cfg["agent_settings"], "record_calls": True}
    assert (
        client.patch("/api/v1/business/config", headers=h, json={"agent_settings": agent}).status_code == 200
    )
    call_id = client.post(
        "/api/v1/voice/simulator/calls",
        headers=h,
        json={"to_number": tenant.phone, "caller_number": "+919800000001"},
    ).json()
    assert "recorded" in call_id["text"]  # recording notice is spoken
    cid = call_id["call_id"]
    assert client.post(f"/api/v1/calls/{cid}/recording", headers=h, files=files).status_code == 201
    detail = client.get(f"/api/v1/calls/{cid}", headers=h).json()
    url = detail["recordings"][0]["url"]
    assert client.get(url).content == b"\x1a\x45\xdf\xa3fakeaudio"
    tampered = re.sub(r"sig=[0-9a-f]+", "sig=" + "0" * 64, url)
    assert client.get(tampered).status_code == 403
    expired = re.sub(r"exp=\d+", "exp=1", url)
    assert client.get(expired).status_code == 403
    viewer = member(tenant, "viewer")
    assert client.get(f"/api/v1/calls/{cid}", headers=hdr(viewer, tenant)).json()["recordings"] == []


# ------------------------------------------------------------------ customer erasure
def test_customer_erasure_workflow(tenant: Tenant):
    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    call_id = client.post(
        "/api/v1/voice/simulator/calls",
        headers=h,
        json={"to_number": tenant.phone, "caller_number": "+919811111111"},
    ).json()["call_id"]
    day = future_day().strftime("%A")
    for u in [f"book a table for 2 on {day} at 7 pm, my name is Arjun Rao", "yes", "bye"]:
        client.post(f"/api/v1/voice/simulator/calls/{call_id}/turns", headers=h, json={"text": u})
    cust = client.get("/api/v1/customers", headers=h).json()[0]
    assert cust["full_name"] == "Arjun Rao" and cust["total_calls"] == 1
    manager = member(tenant, "manager")
    assert (
        client.post(f"/api/v1/customers/{cust['id']}/erase", headers=hdr(manager, tenant)).status_code == 403
    )
    r = client.post(f"/api/v1/customers/{cust['id']}/erase", headers=h)
    assert r.status_code == 200 and r.json()["calls_redacted"] == 1
    after = client.get(f"/api/v1/customers/{cust['id']}", headers=h).json()
    assert after["customer"]["erased"] and after["customer"]["phone"] is None
    transcript = client.get(f"/api/v1/calls/{call_id}", headers=h).json()["transcript"]
    assert all("Arjun" not in t["text"] for t in transcript)


# ------------------------------------------------------------------ excel
def test_excel_import_export_and_hours(tenant: Tenant):
    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    wb = Workbook()
    ws = wb.active
    ws.append(["date", "time", "party_size", "customer_name", "phone", "special_requests"])
    d = future_day(3).isoformat()
    ws.append([d, "19:00", 2, "Import One", "+919811110001", '=HYPERLINK("evil")'])
    ws.cell(row=2, column=6).data_type = "s"  # a literal string that *looks* like a formula
    ws.append([d, "16:00", 2, "Closed Time", "+919811110002", ""])
    ws.append([d, "not a time", 2, "Bad Row", "+919811110003", ""])
    buf = io.BytesIO()
    wb.save(buf)
    files = {"file": ("r.xlsx", buf.getvalue(), "application/octet-stream")}
    r = client.post("/api/v1/excel/reservations/import", headers=h, files=files).json()
    assert r["created"] == 1 and r["failed"] == 2
    assert {x["code"] for x in r["rows"]} == {"OK", "OUTSIDE_HOURS", "INVALID_ROW"}
    again = client.post("/api/v1/excel/reservations/import", headers=h, files=files).json()
    assert again["created"] == 0  # idempotent re-import
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(Reservation)) == 1

    x = client.get(f"/api/v1/excel/reservations.xlsx?start={d}&end={d}", headers=h)
    sheet = load_workbook(io.BytesIO(x.content)).active
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[1][5] == "Import One" and str(rows[1][10]).startswith("'=")  # formula neutralised
    wk = client.get(
        f"/api/v1/excel/weekly-schedule.xlsx?week_start={future_day(3) - timedelta(days=1)}", headers=h
    )
    assert len(load_workbook(io.BytesIO(wk.content)).sheetnames) == 7

    hw = Workbook()
    hs = hw.active
    hs.append(["day", "open", "close"])
    hs.append(["Monday", "10:00", "22:00"])
    hs.append(["tue", "closed", None])
    hb = io.BytesIO()
    hw.save(hb)
    r = client.post(
        f"/api/v1/excel/locations/{tenant.location_id}/hours/import",
        headers=h,
        files={"file": ("h.xlsx", hb.getvalue(), "application/octet-stream")},
    )
    assert r.status_code == 200 and r.json()["operating_hours"]["mon"] == [["10:00", "22:00"]]
    assert r.json()["operating_hours"]["tue"] == []


# ------------------------------------------------------------------ platform admin & team
def test_platform_admin_provisioning_and_team(tenant: Tenant):
    with system_session() as db:
        u = get_or_create_user(db, "admin@platform.test", "Admin", PASSWORD)
        u.is_platform_admin = True
        db.commit()
    tok = login("admin@platform.test")
    r = client.post(
        "/api/v1/admin/businesses",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "name": "Shine Auto Care",
            "vertical": "auto_service",
            "phone_number": "+914099990000",
            "location": {"name": "Gachibowli", "operating_hours": {"mon": [["09:00", "18:00"]]}},
            "booking_policy": {
                "resource_label": "service bay",
                "booking_noun": "appointment",
                "default_duration_minutes": 120,
                "max_party_size": 1,
            },
            "resources": [{"name": "Bay 1", "resource_type": "service_bay", "max_capacity": 1}],
            "owner": {"email": "owner@shine.test", "full_name": "Shine Owner", "password": PASSWORD},
        },
    )
    assert r.status_code == 201, r.text
    assert len(client.get("/api/v1/admin/businesses", headers={"Authorization": f"Bearer {tok}"}).json()) == 2
    shine = login("owner@shine.test")
    team = client.post(
        "/api/v1/team",
        headers=hdr(shine, uuid.UUID(r.json()["business_id"])),
        json={
            "email": "desk@shine.test",
            "full_name": "Desk",
            "role": "receptionist",
            "temporary_password": PASSWORD,
        },
    )
    assert team.status_code == 201
    desk = login("desk@shine.test")
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {desk}"}).json()
    assert [m["business_name"] for m in me["memberships"]] == ["Shine Auto Care"]


def test_retention_purges_expired_recordings_and_old_transcripts(tenant: Tenant):
    from app.models import CallRecording, CallTranscript
    from app.modules.recordings.retention import REDACTED, purge_expired

    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    cfg = client.get("/api/v1/business/config", headers=h).json()
    client.patch(
        "/api/v1/business/config",
        headers=h,
        json={"agent_settings": {**cfg["agent_settings"], "record_calls": True}},
    )
    cid = client.post(
        "/api/v1/voice/simulator/calls",
        headers=h,
        json={"to_number": tenant.phone, "caller_number": "+919800000001"},
    ).json()["call_id"]
    client.post(f"/api/v1/calls/{cid}/recording", headers=h, files={"file": ("a.webm", b"abc", "audio/webm")})
    assert purge_expired()["recordings_deleted"] == 0
    stats = purge_expired(now=datetime.now(UTC) + timedelta(days=400))
    assert stats["recordings_deleted"] == 1 and stats["transcript_lines_redacted"] >= 1
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(CallRecording)) == 0
        assert {t.text for t in db.scalars(select(CallTranscript))} == {REDACTED}
