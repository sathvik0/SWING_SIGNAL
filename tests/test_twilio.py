"""Phone calls and SMS through the Twilio adapter, driven with correctly signed Twilio webhooks."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.session import tenant_session
from app.main import app
from app.models import Call, FollowUpTask, Notification, Reservation
from app.modules.notifications.providers import PermanentProviderError, TransientProviderError
from app.modules.telephony import twilio as tw
from app.modules.telephony.providers import set_telephony
from tests.conftest import Tenant, future_day

client = TestClient(app)
BASE = "https://rcp.example.test"
TOKEN = "test-auth-token"


@pytest.fixture
def twilio(monkeypatch: pytest.MonkeyPatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "telephony_provider", "twilio")
    monkeypatch.setattr(s, "public_base_url", BASE)
    monkeypatch.setattr(s, "twilio_auth_token", SecretStr(TOKEN))
    monkeypatch.setattr(s, "twilio_account_sid", "AC0000")
    set_telephony("twilio", tw.TwilioTelephonyProvider())


def post(path: str, form: dict[str, str], sign: bool = True) -> httpx.Response:
    headers = {"X-Twilio-Signature": tw.signature(TOKEN, BASE + path, form) if sign else "bad"}
    return client.post(path, data=form, headers=headers)


def said(resp: httpx.Response) -> str:
    root = ET.fromstring(resp.text)
    return " ".join(e.text or "" for e in root.iter("Say"))


class PhoneCall:
    def __init__(self, t: Tenant, caller: str = "+919811111111", sid: str = "CA1") -> None:
        self.t, self.caller, self.sid = t, caller, sid
        r = post("/api/v1/telephony/twilio/voice", {"CallSid": sid, "From": caller, "To": t.phone})
        assert r.status_code == 200, r.text
        self.last = r
        self.greeting = said(r)

    def say(self, speech: str) -> str:
        gather = ET.fromstring(self.last.text).find("Gather")
        assert gather is not None, self.last.text
        path = gather.attrib["action"].removeprefix(BASE)
        self.last = post(
            path, {"CallSid": self.sid, "From": self.caller, "To": self.t.phone, "SpeechResult": speech}
        )
        assert self.last.status_code == 200, self.last.text
        return said(self.last)


def test_signature_matches_twilios_published_example():
    # Example from Twilio's "Webhooks security" documentation.
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+12349013030",
        "Digits": "1234",
        "From": "+12349013030",
        "To": "+18005551212",
    }
    assert tw.signature("12345", url, params) == "0/KCTR6DLpKmkAf8muzZqo1nDgQ="


def test_unsigned_or_forged_requests_are_rejected(twilio, tenant: Tenant):
    form = {"CallSid": "CA9", "From": "+919811111111", "To": tenant.phone}
    assert post("/api/v1/telephony/twilio/voice", form, sign=False).status_code == 403
    assert client.post("/api/v1/telephony/twilio/voice", data=form).status_code == 403


def test_twilio_routes_are_off_unless_enabled(tenant: Tenant):
    assert client.post("/api/v1/telephony/twilio/voice", data={}).status_code == 404


def test_full_booking_over_the_phone(twilio, tenant: Tenant):
    call = PhoneCall(tenant)
    assert "AI assistant" in call.greeting
    gather = ET.fromstring(call.last.text).find("Gather")
    assert gather.attrib["input"] == "speech" and gather.attrib["bargeIn"] == "true"
    assert gather.find("Say").attrib["language"] == "en-IN"
    day = future_day().strftime("%A")
    assert "name" in call.say(f"Table for two on {day} at 8 pm please")
    assert "Shall I confirm" in call.say("Anil Kumar")
    reply = call.say("Yes please.")
    assert "is confirmed" in reply
    assert "Goodbye" in call.say("No, thank you.")
    assert ET.fromstring(call.last.text).find("Hangup") is not None
    with tenant_session(tenant.business_id) as db:
        r = db.scalars(select(Reservation)).unique().one()
        assert r.source.value == "voice" and r.customer.phone_e164 == "+919811111111"
        assert db.scalar(select(Call)).provider == "twilio"


def test_silence_reprompts_then_hangs_up(twilio, tenant: Tenant):
    call = PhoneCall(tenant)
    assert "still there" in call.say("")
    assert "can't hear you" in call.say("")
    assert ET.fromstring(call.last.text).find("Hangup") is not None
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(Call)).status.value == "completed"


def test_transfer_dials_staff_and_unanswered_dial_creates_urgent_task(twilio, tenant: Tenant):
    call = PhoneCall(tenant)
    call.say("I'd like to speak to the manager")
    dial = ET.fromstring(call.last.text).find("Dial")
    assert dial is not None and dial.find("Number").text == "+919800000000"
    action = dial.attrib["action"].removeprefix(BASE)
    r = post(action, {"CallSid": call.sid, "To": tenant.phone, "DialCallStatus": "no-answer"})
    assert "call you back" in said(r)
    with tenant_session(tenant.business_id) as db:
        task = db.scalar(select(FollowUpTask))
        assert task.priority == 1 and "nobody answered" in task.title
        assert (
            db.scalar(  # urgent task also pages staff by SMS
                select(func.count())
                .select_from(Notification)
                .where(Notification.template_key == "staff_alert")
            )
            >= 1
        )


def test_answered_transfer_just_hangs_up(twilio, tenant: Tenant):
    call = PhoneCall(tenant)
    call.say("connect me to a person")
    action = ET.fromstring(call.last.text).find("Dial").attrib["action"].removeprefix(BASE)
    r = post(action, {"CallSid": call.sid, "To": tenant.phone, "DialCallStatus": "completed"})
    assert ET.fromstring(r.text).find("Hangup") is not None
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(FollowUpTask)) == 0


def test_status_callback_ends_call_and_webhook_retry_is_idempotent(twilio, tenant: Tenant):
    PhoneCall(tenant, sid="CA77")
    again = post(
        "/api/v1/telephony/twilio/voice", {"CallSid": "CA77", "From": "+919811111111", "To": tenant.phone}
    )
    assert "AI assistant" in said(again)
    assert (
        post(
            "/api/v1/telephony/twilio/status",
            {"CallSid": "CA77", "To": tenant.phone, "CallStatus": "completed"},
        ).status_code
        == 200
    )
    with tenant_session(tenant.business_id) as db:
        calls = db.scalars(select(Call)).all()
        assert len(calls) == 1 and calls[0].ended_at is not None


def test_unknown_number_is_politely_refused(twilio, tenant: Tenant):
    r = post(
        "/api/v1/telephony/twilio/voice", {"CallSid": "CA5", "From": "+919811111111", "To": "+15550001111"}
    )
    assert "not in service" in said(r)


def test_sms_reply_c_via_twilio(twilio, monkeypatch, tenant: Tenant):
    seen = {}
    monkeypatch.setattr(
        "app.modules.telephony.twilio_router.handle_inbound_sms",
        lambda f, b: seen.update(f=f, b=b) or "cancelled",
    )
    r = post("/api/v1/messaging/twilio/inbound", {"From": "+919811111111", "Body": "C", "To": "+15550000000"})
    assert r.status_code == 200 and seen == {"f": "+919811111111", "b": "C"}


# ------------------------------------------------------------------ SMS sending
def _provider(monkeypatch, handler) -> tw.TwilioMessagingProvider:
    s = get_settings()
    monkeypatch.setattr(s, "twilio_account_sid", "AC0000")
    monkeypatch.setattr(s, "twilio_auth_token", SecretStr(TOKEN))
    monkeypatch.setattr(s, "twilio_sms_from", "+15550000000")
    monkeypatch.setattr(s, "public_base_url", BASE)
    return tw.TwilioMessagingProvider(client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_sms_send_success_and_error_mapping(monkeypatch):
    calls = []

    def ok(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(201, json={"sid": "SM123"})

    res = _provider(monkeypatch, ok).send(to="+919811111111", body="hello", template_key="x", params={})
    assert res.provider_message_id == "SM123"
    sent = dict(x.split("=", 1) for x in calls[0].content.decode().split("&"))
    assert sent["To"] == "%2B919811111111" and "StatusCallback" in sent
    assert calls[0].url.path == "/2010-04-01/Accounts/AC0000/Messages.json"

    with pytest.raises(TransientProviderError):
        _provider(monkeypatch, lambda r: httpx.Response(503)).send(
            to="+91", body="x", template_key="x", params={}
        )
    with pytest.raises(PermanentProviderError, match="21610"):
        _provider(
            monkeypatch, lambda r: httpx.Response(400, json={"code": 21610, "message": "unsubscribed"})
        ).send(to="+91", body="x", template_key="x", params={})


def test_startup_refuses_half_configured_twilio(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "telephony_provider", "twilio")
    monkeypatch.setattr(s, "public_base_url", None)
    with pytest.raises(RuntimeError, match="RCP_PUBLIC_BASE_URL"):
        tw.configure_providers()


def test_confirmation_code_is_spoken_digit_by_digit(twilio, tenant: Tenant):
    call = PhoneCall(tenant)
    day = future_day().strftime("%A")
    call.say(f"book a table for 2 on {day} at 7 pm, my name is Anil")
    assert re.search(r"code is (\d ){5}\d", call.say("yes"))
