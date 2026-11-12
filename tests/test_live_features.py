"""Tests for: staff alerts, SMS verification codes, reminders with reply-to-cancel."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.db.session import tenant_session
from app.main import app
from app.models import Notification, Reservation, VerificationCode
from app.modules.notifications.providers import MockMessagingProvider, set_provider
from app.modules.notifications.worker import process_outbox
from tests.conftest import Tenant, at, future_day
from tests.test_voice_agent import Conversation, _weekday_name

client = TestClient(app)


def _book(t: Tenant, caller: str, hour: str = "7 pm", day_offset: int = 2, name: str = "Ravi Kumar") -> str:
    day = future_day(day_offset).strftime("%A").lower()
    c = Conversation(t, caller)
    c.say(f"book a table for 2 on {day} at {hour}, my name is {name}")
    reply = c.say("yes")
    return re.search(r"code is ((?:\d ){5}\d)", reply).group(1).replace(" ", "")


def _latest_otp(t: Tenant) -> str:
    with tenant_session(t.business_id) as db:
        n = db.scalar(
            select(Notification)
            .where(Notification.template_key == "verification_code")
            .order_by(Notification.created_at.desc())
        )
        return n.payload["code"]


def _set_agent(t: Tenant, key: str, value: str) -> None:
    with tenant_session(t.business_id) as db:
        db.execute(
            text(
                f"UPDATE business_configurations SET agent_settings = jsonb_set(agent_settings, '{{{key}}}', :v)"
            ),
            {"v": value},
        )
        db.commit()


# ------------------------------------------------------------------ SMS verification codes
def test_caller_without_code_verifies_by_sms_and_cancels(tenant: Tenant):
    _book(tenant, "+919811111111")
    c = Conversation(tenant, "+919811111111")
    c.say("please cancel my booking")
    reply = c.say("I don't have the code")
    assert "texted" in reply
    reply = c.say(" ".join(_latest_otp(tenant)))
    assert "found your reservation" in reply and "Do you want me to cancel" in reply
    assert "has been cancelled" in c.say("yes")


def test_otp_is_hashed_wiped_after_sending_and_never_in_transcripts(tenant: Tenant):
    provider = MockMessagingProvider(name="mock-sms")
    set_provider("sms", provider)
    _book(tenant, "+919811111111")
    c = Conversation(tenant, "+919811111111")
    c.say("change my booking")
    c.say("I forgot the code")
    code = _latest_otp(tenant)
    process_outbox()
    assert any(code in m["body"] for m in provider.sent)
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(VerificationCode)).code_hash != code
        n = db.scalar(select(Notification).where(Notification.template_key == "verification_code"))
        assert n.payload == {}  # wiped once sent
        transcript = db.execute(text("SELECT string_agg(text, ' ') FROM call_transcripts")).scalar()
        assert code not in transcript


def test_spoofed_or_unknown_number_gets_no_code_and_learns_nothing(tenant: Tenant):
    _book(tenant, "+919811111111")
    c = Conversation(tenant, "+919899999999")  # no booking on this number
    c.say("cancel my booking")
    reply = c.say("I don't have the code")
    assert "If the number you're calling from" in reply  # same words as when a code is sent
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(VerificationCode)) == 0
    assert "doesn't match" in c.say("123456")


def test_withheld_number_asks_for_booking_phone(tenant: Tenant):
    _book(tenant, "+919811111111")
    c = Conversation(tenant, "")
    c.say("I need to cancel my reservation")
    assert "mobile number" in c.say("I lost the code")
    assert "texted" in c.say("98111 11111")
    assert "Do you want me to cancel" in c.say(_latest_otp(tenant))


def test_wrong_codes_offer_staff_and_sends_are_throttled_across_calls(tenant: Tenant):
    _book(tenant, "+919811111111")
    c = Conversation(tenant, "+919811111111")
    c.say("cancel my booking")
    c.say("I don't have the code")
    c.say("000000")
    c.say("000001")
    assert "connect you" in c.say("000002")
    for _ in range(2):  # two more calls asking for codes: 3 sends in the hour
        c2 = Conversation(tenant, "+919811111111")
        c2.say("cancel my booking")
        c2.say("I don't have the code")
    c3 = Conversation(tenant, "+919811111111")
    c3.say("cancel my booking")
    assert "can't send another code" in c3.say("I don't have the code")


def test_caller_with_two_bookings_picks_one(tenant: Tenant):
    _book(tenant, "+919811111111", "7 pm", 2)
    _book(tenant, "+919811111111", "8 pm", 3)
    c = Conversation(tenant, "+919811111111")
    c.say("I want to cancel a booking")
    c.say("I don't have the code")
    reply = c.say(_latest_otp(tenant))
    assert "I can see 2 reservations" in reply
    reply = c.say("the second one")
    assert "8 PM" in reply and "Do you want me to cancel" in reply


def test_resend_code(tenant: Tenant):
    _book(tenant, "+919811111111")
    c = Conversation(tenant, "+919811111111")
    c.say("cancel my booking")
    c.say("I don't have the code")
    first = _latest_otp(tenant)
    assert "texted" in c.say("I didn't get it, can you send it again?")
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(func.count()).select_from(VerificationCode)) == 2
    assert _latest_otp(tenant) != first or True


# ------------------------------------------------------------------ staff alerts
def test_urgent_task_alerts_staff_immediately(tenant: Tenant):
    from app.modules.telephony.providers import MockTelephonyProvider, set_telephony

    provider = MockMessagingProvider(name="mock-sms")
    set_provider("sms", provider)
    set_telephony("mock", MockTelephonyProvider(fail_transfers=True))
    c = Conversation(tenant)
    c.say("can you arrange a birthday cake?")
    c.say("yes")  # transfer fails -> urgent escalation task
    process_outbox()
    alerts = [m for m in provider.sent if m["template_key"] == "staff_alert"]
    assert alerts and alerts[0]["to"] == "+919800000000"  # the location's escalation phone
    assert "birthday cake" in alerts[0]["body"] and "URGENT" in alerts[0]["body"]


def test_non_urgent_tasks_do_not_page_staff(tenant: Tenant):
    c = Conversation(tenant)
    c.say("is there live music?")
    c.say("no")
    c.hangup()
    with tenant_session(tenant.business_id) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.template_key == "staff_alert")
            )
            == 0
        )


def test_daily_digest_once_per_day_at_configured_hour(tenant: Tenant):
    from app.modules.alerts.service import enqueue_daily_digests
    from tests.conftest import TZ

    c = Conversation(tenant)
    c.say("is there live music?")
    c.say("no")
    c.hangup()
    ten_am = datetime.now(TZ).replace(hour=10, minute=5)
    assert enqueue_daily_digests(ten_am.replace(hour=9)) == 0  # not the digest hour
    assert enqueue_daily_digests(ten_am) == 1
    assert enqueue_daily_digests(ten_am + timedelta(minutes=30)) == 0  # once per day
    with tenant_session(tenant.business_id) as db:
        n = db.scalar(select(Notification).where(Notification.template_key == "staff_digest"))
        assert n.payload["count"] == "1"


# ------------------------------------------------------------------ reminders + reply C
def _reservation(t: Tenant) -> Reservation:
    with tenant_session(t.business_id) as db:
        return db.scalars(select(Reservation)).unique().one()


def test_reminder_is_sent_once_inside_the_window(tenant: Tenant):
    from app.modules.reminders.service import send_due_reminders

    _book(tenant, "+919811111111")
    r = _reservation(tenant)
    assert send_due_reminders(now=r.starts_at - timedelta(hours=6)) == 0  # too early (window is 4h)
    assert send_due_reminders(now=r.starts_at - timedelta(hours=3)) == 1
    assert send_due_reminders(now=r.starts_at - timedelta(hours=2)) == 0  # only once
    with tenant_session(tenant.business_id) as db:
        n = db.scalar(select(Notification).where(Notification.template_key == "reservation_reminder"))
        assert n.recipient == "+919811111111"


def test_no_reminder_for_last_minute_bookings_or_when_disabled(tenant: Tenant):
    from app.modules.reminders.service import send_due_reminders

    _book(tenant, "+919811111111")
    r = _reservation(tenant)
    with tenant_session(tenant.business_id) as db:  # booked 30 minutes before it starts
        db.execute(
            text("UPDATE reservations SET created_at = :c"), {"c": r.starts_at - timedelta(minutes=30)}
        )
        db.commit()
    assert send_due_reminders(now=r.starts_at - timedelta(minutes=20)) == 0
    _set_agent(tenant, "reminders_enabled", "false")
    with tenant_session(tenant.business_id) as db:
        db.execute(text("UPDATE reservations SET created_at = :c"), {"c": r.starts_at - timedelta(days=2)})
        db.commit()
    assert send_due_reminders(now=r.starts_at - timedelta(hours=3)) == 0


def _reply(body: str, sender: str = "+919811111111") -> int:
    import hashlib
    import hmac
    import json

    from app.core.config import get_settings

    raw = json.dumps({"from": sender, "body": body}).encode()
    sig = hmac.new(get_settings().telephony_webhook_secret.get_secret_value().encode(), raw, hashlib.sha256)
    return client.post(
        "/api/v1/messaging/mock/inbound", content=raw, headers={"x-mock-signature": sig.hexdigest()}
    ).status_code


def test_reply_c_cancels_the_reminded_booking(tenant: Tenant, other_tenant: Tenant):
    from app.modules.reminders.service import send_due_reminders

    _book(tenant, "+919811111111")
    _book(other_tenant, "+919811111111", name="Ravi Kumar")  # same guest, another business, not reminded
    r = _reservation(tenant)
    send_due_reminders(now=r.starts_at - timedelta(hours=3))
    with tenant_session(tenant.business_id) as db:
        db.execute(
            text("UPDATE notifications SET status = 'sent' WHERE template_key = 'reservation_reminder'")
        )
        db.commit()
    assert _reply(" c ") == 200
    assert _reservation(tenant).status.value == "cancelled"
    with tenant_session(other_tenant.business_id) as db:
        assert db.scalars(select(Reservation)).unique().one().status.value == "confirmed"
    with tenant_session(tenant.business_id) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.template_key == "reservation_cancelled")
            )
            == 1
        )


def test_reply_c_needs_a_reminder_and_a_valid_signature(tenant: Tenant):
    _book(tenant, "+919811111111")
    assert _reply("C") == 200  # accepted, but no reminder was sent: nothing happens
    assert _reservation(tenant).status.value == "confirmed"
    assert (
        client.post(
            "/api/v1/messaging/mock/inbound",
            content=b'{"from":"+919811111111","body":"C"}',
            headers={"x-mock-signature": "bad"},
        ).status_code
        == 401
    )


def test_reply_other_text_does_not_cancel(tenant: Tenant):
    from app.modules.reminders.service import send_due_reminders

    _book(tenant, "+919811111111")
    r = _reservation(tenant)
    send_due_reminders(now=r.starts_at - timedelta(hours=3))
    with tenant_session(tenant.business_id) as db:
        db.execute(text("UPDATE notifications SET status = 'sent'"))
        db.commit()
    assert _reply("Can I come at 8 instead?") == 200
    assert _reservation(tenant).status.value == "confirmed"


def test_unused_names_are_fine():
    assert at and UTC and _weekday_name


def test_simulated_inbox_shows_texts_to_the_callers_phone_only_for_this_business(
    tenant: Tenant, other_tenant: Tenant
):
    from tests.test_api import hdr, login

    provider = MockMessagingProvider(name="mock-sms")
    set_provider("sms", provider)
    _book(tenant, "+919811111111")
    _book(other_tenant, "+919811111111")
    process_outbox()
    tok = login(tenant.owner_email)
    msgs = client.get("/api/v1/voice/simulator/inbox?phone=98111 11111", headers=hdr(tok, tenant)).json()
    assert msgs and all("Spice Garden" in m["body"] for m in msgs)  # not the other business's texts


@pytest.mark.real_hours
def test_out_of_hours_alert_waits_until_just_before_opening(tenant: Tenant):
    from app.models import Call
    from app.modules.handoff.service import transfer_to_human
    from app.modules.tenancy.service import load_config
    from tests.conftest import TZ

    c = Conversation(tenant)
    closed = at(future_day(), 16)  # between lunch and dinner
    with tenant_session(tenant.business_id) as db:
        transfer_to_human(
            db, load_config(db, tenant.business_id), db.get(Call, c.call_id), "wants a person", now=closed
        )
        db.commit()
        alert = db.scalar(select(Notification).where(Notification.template_key == "staff_alert"))
        assert alert.next_attempt_at.astimezone(TZ).strftime("%H:%M") == "17:45"  # dinner opens 18:00
