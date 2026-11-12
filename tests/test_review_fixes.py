"""Regression tests for defects found in the milestone-1 review."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import re

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select, text

from app.core.config import get_settings
from app.db.session import system_session, tenant_session
from app.main import app
from app.models import Notification, Reservation
from app.modules.notifications.providers import MockMessagingProvider, set_provider
from app.modules.notifications.worker import process_outbox
from tests.conftest import Tenant, future_day
from tests.test_api import hdr, login
from tests.test_voice_agent import Conversation, _weekday_name

client = TestClient(app)


def _code(reply: str) -> str:
    m = re.search(r"code is ((?:\d ){5}\d)", reply)
    assert m, reply
    return m.group(1).replace(" ", "")


def test_rebooking_same_slot_in_one_call_creates_a_new_reservation(tenant: Tenant):
    """Book, cancel, then book the same slot again in one call: the second booking must be real,
    not an idempotent replay of the cancelled one."""
    c = Conversation(tenant)
    c.say(f"book a table for 2 on {_weekday_name()} at 7 pm, my name is Ravi Kumar")
    code1 = _code(c.say("yes"))
    c.say("actually, cancel my reservation")
    assert "Do you want me to cancel" in c.say(code1)
    assert "has been cancelled" in c.say("yes")
    c.say(f"sorry, book a table for 2 on {_weekday_name()} at 7 pm")
    reply = c.say("yes")
    assert "is confirmed" in reply
    with tenant_session(tenant.business_id) as db:
        rows = db.scalars(select(Reservation).order_by(Reservation.created_at)).unique().all()
        assert [r.status.value for r in rows] == ["cancelled", "confirmed"]
        assert rows[1].confirmation_code == _code(reply)


def test_moving_back_and_forth_in_one_call_executes_each_move(tenant: Tenant):
    c = Conversation(tenant)
    c.say(f"book a table for 2 on {_weekday_name()} at 7 pm, my name is Ravi Kumar")
    code = _code(c.say("yes"))
    for hour, expect in (("8 pm", 20), ("7 pm", 19), ("8 pm", 20)):
        c.say(f"please move my booking to {hour}")
        if "confirmation code" in c.log[-1][1]:
            c.say(code)
        assert "Done" in c.say("yes"), c.log[-3:]
        with tenant_session(tenant.business_id) as db:
            r = db.scalars(select(Reservation)).unique().one()
            assert r.starts_at.astimezone(future_tz()).hour == expect


def future_tz():
    from tests.conftest import TZ

    return TZ


def test_duplicate_inbound_webhook_is_idempotent(tenant: Tenant):
    body = json.dumps({"call_id": "dup-1", "from": "+919811111111", "to": tenant.phone}).encode()
    sig = hmac.new(get_settings().telephony_webhook_secret.get_secret_value().encode(), body, hashlib.sha256)
    h = {"x-mock-signature": sig.hexdigest()}
    a = client.post("/api/v1/telephony/mock/inbound", content=body, headers=h)
    b = client.post("/api/v1/telephony/mock/inbound", content=body, headers=h)  # provider retry
    assert a.status_code == b.status_code == 200
    assert a.json()["call_id"] == b.json()["call_id"]


def test_erased_customer_gets_no_pending_notifications(tenant: Tenant):
    provider = MockMessagingProvider(name="mock-sms")
    set_provider("sms", provider)
    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    r = client.post(
        "/api/v1/reservations",
        headers=h,
        json={
            "location_id": str(tenant.location_id),
            "starts_at": f"{future_day()}T19:00:00",
            "party_size": 2,
            "customer": {"full_name": "Forget Me", "phone": "+919812300000"},
        },
    ).json()
    cid = r["reservation"]["customer_id"]
    assert client.post(f"/api/v1/customers/{cid}/erase", headers=h).status_code == 200
    process_outbox()
    assert provider.sent == []
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(Notification)).status.value == "failed"


def test_poison_notification_does_not_retry_forever(tenant: Tenant):
    class Exploding(MockMessagingProvider):
        def send(self, **kw):  # type: ignore[override]
            raise RuntimeError("unexpected provider bug")

    set_provider("sms", Exploding(name="mock-sms"))
    tok = login(tenant.owner_email)
    client.post(
        "/api/v1/reservations",
        headers=hdr(tok, tenant),
        json={
            "location_id": str(tenant.location_id),
            "starts_at": f"{future_day()}T19:00:00",
            "party_size": 2,
            "customer": {"full_name": "A", "phone": "+919812300001"},
        },
    )
    for _ in range(get_settings().notification_max_attempts + 3):
        process_outbox()
    with tenant_session(tenant.business_id) as db:
        n = db.scalar(select(Notification))
        assert n.status.value == "failed" and n.attempts <= get_settings().notification_max_attempts
        assert "unexpected" in (n.last_error or "")


def test_excel_import_accepts_numeric_phone_cells(tenant: Tenant):
    tok = login(tenant.owner_email)
    wb = Workbook()
    ws = wb.active
    ws.append(["date", "time", "party_size", "customer_name", "phone"])
    ws.append([future_day(3).isoformat(), "19:00", 2, "Numeric Phone", 9811110009])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post(
        "/api/v1/excel/reservations/import",
        headers=hdr(tok, tenant),
        files={"file": ("r.xlsx", buf.getvalue(), "application/octet-stream")},
    ).json()
    assert r["created"] == 1, r
    with tenant_session(tenant.business_id) as db:
        assert db.scalars(select(Reservation)).unique().one().customer.phone_e164 == "+919811110009"


def test_duplicate_resource_name_is_a_409_not_a_500(tenant: Tenant):
    tok = login(tenant.owner_email)
    body = {"location_id": str(tenant.location_id), "name": "T1", "max_capacity": 2}
    r = client.post("/api/v1/resources", headers=hdr(tok, tenant), json=body)
    assert r.status_code == 409, r.text


def test_party_size_is_not_taken_from_a_date(tenant: Tenant):
    from datetime import date

    from app.modules.voice.nlu import NLUContext, RuleBasedNLU

    r = RuleBasedNLU().parse("book a table for 12 november at 7 pm", NLUContext(today=date(2026, 11, 5)))
    assert r.party_size is None and r.date == date(2026, 11, 12)


def test_every_tenant_table_has_row_level_security():
    """Guards future migrations: any table with a business_id column must have RLS enabled."""
    with system_session() as db:
        rows = db.execute(
            text("""
            SELECT c.relname, c.relrowsecurity FROM pg_class c
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'business_id' AND NOT a.attisdropped
            JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
            WHERE c.relkind = 'r' AND c.relname <> 'roles'
        """)
        ).all()
    assert rows and all(enabled for _, enabled in rows), [name for name, enabled in rows if not enabled]


def test_anonymous_caller_is_asked_for_a_phone_number(tenant: Tenant):
    c = Conversation(tenant, caller="")
    c.say(f"book a table for 2 on {_weekday_name()} at 7 pm, my name is Asha")
    assert "phone number" in c.log[-1][1]
    assert "Shall I confirm" in c.say("98123 45678")
    assert "is confirmed" in c.say("yes")
    with tenant_session(tenant.business_id) as db:
        assert db.scalars(select(Reservation)).unique().one().customer.phone_e164 == "+919812345678"


def test_unknown_question_mid_booking_keeps_the_booking_going(tenant: Tenant):
    c = Conversation(tenant)
    c.say(f"book a table for 2 on {_weekday_name()} at 7 pm")
    reply = c.say("do you allow pets?")
    assert "name" in reply.lower()  # says it doesn't know, then repeats the pending question
    assert "Shall I confirm" in c.say("Ravi")


@pytest.mark.parametrize("status,ok", [("seated", True), ("completed", True), ("confirmed", False)])
def test_reservation_status_transitions(tenant: Tenant, status: str, ok: bool):
    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    rid = client.post(
        "/api/v1/reservations",
        headers=h,
        json={
            "location_id": str(tenant.location_id),
            "starts_at": f"{future_day()}T19:00:00",
            "party_size": 2,
            "customer": {"full_name": "S", "phone": "+919812300002"},
        },
    ).json()["reservation"]["id"]
    if status == "completed":
        client.post(f"/api/v1/reservations/{rid}/status", headers=h, json={"status": "seated"})
    r = client.post(f"/api/v1/reservations/{rid}/status", headers=h, json={"status": status})
    assert (r.status_code == 200) is ok, r.text
    if ok:
        assert r.json()["reservation"]["status"] == status


def test_stale_calls_are_closed_and_flagged_for_review(tenant: Tenant):
    from datetime import UTC, datetime, timedelta

    from app.models import Call, FollowUpTask
    from app.modules.voice.orchestrator import close_stale_calls

    c = Conversation(tenant)
    c.say("blah blah")  # caller then disappears without hanging up
    assert close_stale_calls() == 0  # still fresh
    assert close_stale_calls(now=datetime.now(UTC) + timedelta(minutes=30)) == 1
    with tenant_session(tenant.business_id) as db:
        call = db.get(Call, c.call_id)
        assert call.status.value == "completed" and call.outcome == "unresolved"
        assert db.scalar(select(FollowUpTask).where(FollowUpTask.call_id == c.call_id)) is not None


def test_staff_can_book_inside_the_notice_window_but_the_agent_cannot(tenant: Tenant):
    from datetime import timedelta

    from app.modules.reservations.engine import ReservationEngine
    from app.modules.reservations.schemas import Actor, CreateReservationIn, CustomerIn, ErrorCode
    from tests.conftest import at

    start = at(future_day(), 19)
    now = start - timedelta(minutes=10)
    cmd = CreateReservationIn(
        location_id=tenant.location_id,
        starts_at=start,
        party_size=2,
        customer=CustomerIn(full_name="Walk In", phone="+919812300003"),
    )
    with tenant_session(tenant.business_id) as db:
        db.execute(
            text(
                "UPDATE business_configurations SET booking_policy = "
                "jsonb_set(booking_policy, '{min_lead_time_minutes}', '60')"
            )
        )
        db.commit()
        eng = ReservationEngine(db, tenant.business_id, now=lambda: now)
        assert eng.create_reservation(cmd, Actor(type="agent")).code == ErrorCode.TOO_SOON
        assert eng.create_reservation(cmd, Actor(type="user")).ok


def test_knowledge_entry_cannot_reference_another_tenants_location(tenant: Tenant, other_tenant: Tenant):
    tok = login(tenant.owner_email)
    r = client.post(
        "/api/v1/knowledge",
        headers=hdr(tok, tenant),
        json={"title": "x", "content": "y", "location_id": str(other_tenant.location_id)},
    )
    assert r.status_code == 404


def test_recording_download_has_audio_content_type(tenant: Tenant):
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
    url = client.get(f"/api/v1/calls/{cid}", headers=h).json()["recordings"][0]["url"]
    assert client.get(url).headers["content-type"] == "audio/webm"


def test_readiness_endpoint():
    assert client.get("/readyz").json() == {"status": "ready"}


# ------------------------------------------------------------------ dialogue robustness
def test_policy_question_mid_booking_is_not_a_cancellation(tenant: Tenant):
    c = Conversation(tenant)
    c.say(f"table for 2 on {_weekday_name()} at 7 pm, name is Anil")
    reply = c.say("wait, what is the cancellation policy?")
    assert "free of charge" in reply and "Shall I confirm" in reply and "confirmation code" not in reply
    assert "is confirmed" in c.say("yes")


def test_time_is_not_read_as_party_size_and_filler_is_not_a_name(tenant: Tenant):
    c = Conversation(tenant)
    assert "How many" in c.say(f"I'd like a table on {_weekday_name()}, lunch at 1 pm")
    assert "How many" in c.say("actually make that 9 pm")  # must not become "9 people"
    assert "name" in c.say("2 then")
    reply = c.say("ok thanks one moment")  # not a name
    assert "under the name" not in reply
    reply = c.say("Anil Kapoor")
    assert "2 people" in reply and "9 PM" in reply and "Anil Kapoor" in reply


def test_slot_is_validated_before_personal_details_are_requested(tenant: Tenant):
    c = Conversation(tenant)
    reply = c.say(f"do you have a table on {_weekday_name()} at 4 pm for 2?")
    assert "outside our booking hours" in reply and "name" not in reply.lower()


def test_group_too_large_for_any_table_goes_to_staff_not_another_date(tenant: Tenant):
    c = Conversation(tenant)  # largest table seats 6, policy allows up to 10
    reply = c.say(f"book a table for 8 on {_weekday_name()} at 8 pm")
    assert "our team" in reply and "different date" not in reply
    assert "How many" in c.say("no")  # declining the transfer resumes the booking
    assert "name" in c.say("6 then")


def test_repeated_non_answers_escalate_instead_of_looping(tenant: Tenant):
    c = Conversation(tenant)
    assert "What date" in c.say("I want to book a table")
    assert "What date" in c.say("yes")
    assert "connect you" in c.say("yes")


def test_greeting_thanks_and_repeat_requests(tenant: Tenant):
    c = Conversation(tenant)
    assert c.say("hello").startswith("Hello!")
    first = c.say("I want to come for dinner")
    assert "What date" in first
    assert c.say("sorry?") == first  # repeats the question
    c2 = Conversation(tenant)
    c2.say("where are you located?")
    assert "Goodbye" in c2.say("thanks") and c2.ended


def test_caller_without_code_is_offered_staff_when_sms_codes_are_off(tenant: Tenant):
    with tenant_session(tenant.business_id) as db:
        db.execute(
            text(
                "UPDATE business_configurations SET agent_settings = "
                "jsonb_set(agent_settings, '{sms_verification_enabled}', 'false')"
            )
        )
        db.commit()
    c = Conversation(tenant)
    c.say("I want to change my booking")
    assert "connect you" in c.say("I don't remember the code")


@pytest.mark.parametrize(
    "utterance,expecting,field,value",
    [
        ("tomorrow at 9 pm then", "party_size", "party_size", None),
        ("we are 5", "party_size", "party_size", 5),
        ("ok 7 pm then", "name", "name", None),
        ("it's Sunita Rao", "name", "name", "Sunita Rao"),
        ("what is your cancellation fee?", None, "intent", "ask_cancellation_policy"),
        ("please cancel my booking", None, "intent", "cancel"),
        ("I want to come for lunch", None, "intent", "book"),
        ("how much is the lunch buffet?", None, "intent", "question"),
        ("my number is 98123 45678", "phone", "phone", "+919812345678"),
    ],
)
def test_nlu_cases(utterance: str, expecting: str | None, field: str, value: object):
    from datetime import date

    from app.modules.voice.nlu import NLUContext, RuleBasedNLU

    r = RuleBasedNLU().parse(
        utterance, NLUContext(today=date(2026, 11, 5), expecting=expecting, active_intent="book")
    )
    assert getattr(r, field) == value


# ------------------------------------------------------------------ product review (2026-11-12)
def test_simulator_caller_can_accept_the_offer_of_a_person(tenant: Tenant):
    """Calls from the browser simulator use provider "simulator"; accepting a transfer crashed (500)."""
    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    cid = client.post(
        "/api/v1/voice/simulator/calls",
        headers=h,
        json={"to_number": tenant.phone, "caller_number": "+919800000009"},
    ).json()["call_id"]
    r = client.post(
        f"/api/v1/voice/simulator/calls/{cid}/turns", headers=h, json={"text": "can you bake a cake?"}
    )
    assert "connect you" in r.json()["text"]
    r = client.post(f"/api/v1/voice/simulator/calls/{cid}/turns", headers=h, json={"text": "yes"})
    assert r.status_code == 200, r.text
    assert r.json()["transferred"] is True


def test_unknown_provider_transfer_fails_safely_into_a_task(tenant: Tenant):
    from app.models import FollowUpTask

    c = Conversation(tenant)
    with tenant_session(tenant.business_id) as db:
        db.execute(text("UPDATE calls SET provider = 'retired-vendor' WHERE id = :i"), {"i": c.call_id})
        db.commit()
    reply = c.say("let me speak to the manager")
    assert "call you back" in reply
    with tenant_session(tenant.business_id) as db:
        assert db.scalar(select(FollowUpTask).where(FollowUpTask.call_id == c.call_id)) is not None


def test_webhooks_reject_unknown_and_simulator_providers(tenant: Tenant):
    for name in ("simulator", "nope"):
        assert client.post(f"/api/v1/telephony/{name}/speech", content=b"{}").status_code == 404


def test_api_returns_reservation_times_in_the_location_timezone(tenant: Tenant):
    """Staff saw a 7:30 PM booking as 14:00 (UTC), and saving the edit form unchanged moved it."""
    from datetime import datetime

    tok = login(tenant.owner_email)
    h = hdr(tok, tenant)
    rid = client.post(
        "/api/v1/reservations",
        headers=h,
        json={
            "location_id": str(tenant.location_id),
            "starts_at": f"{future_day()}T19:30:00",
            "party_size": 2,
            "customer": {"full_name": "Kavya", "phone": "+919812300010"},
        },
    ).json()["reservation"]["id"]
    listed = client.get("/api/v1/reservations", headers=h).json()[0]
    assert listed["starts_at"].endswith("+05:30") and listed["starts_at"][11:16] == "19:30"
    assert listed["timezone"] == "Asia/Kolkata"
    # The dashboard edit form round-trips date + wall-clock time; it must not move the booking.
    cur = datetime.fromisoformat(listed["starts_at"])
    same = datetime.combine(cur.date(), cur.time().replace(tzinfo=None)).isoformat()
    r = client.patch(f"/api/v1/reservations/{rid}", headers=h, json={"starts_at": same, "party_size": 3})
    assert r.status_code == 200 and r.json()["reservation"]["starts_at"][11:16] == "19:30"
    call = client.post(
        "/api/v1/voice/simulator/calls",
        headers=h,
        json={"to_number": tenant.phone, "caller_number": "+919800000001"},
    ).json()
    assert client.get(f"/api/v1/calls/{call['call_id']}", headers=h).json()["started_at"].endswith("+05:30")


def test_every_follow_up_call_creates_a_task_with_the_unanswered_question(tenant: Tenant):
    from app.models import CallSummary, FollowUpTask

    c = Conversation(tenant)
    assert "connect you" in c.say("is there live music on weekends?")
    c.say("no")  # declines a person, but the question is still unanswered
    c.say("bye")
    with tenant_session(tenant.business_id) as db:
        summary = db.scalar(select(CallSummary).where(CallSummary.call_id == c.call_id))
        task = db.scalar(select(FollowUpTask).where(FollowUpTask.call_id == c.call_id))
        assert summary.follow_up_required and task is not None
        assert "live music" in task.details and "live music" in summary.summary


@pytest.mark.real_hours
def test_transfer_after_hours_books_a_callback_instead_of_ringing(tenant: Tenant):
    from datetime import datetime

    from app.models import Call, FollowUpTask
    from app.modules.handoff.service import transfer_to_human
    from app.modules.tenancy.service import load_config
    from tests.conftest import TZ, at

    c = Conversation(tenant)
    closed_time = at(future_day(), 16)  # between the lunch and dinner windows
    with tenant_session(tenant.business_id) as db:
        call = db.get(Call, c.call_id)
        res = transfer_to_human(
            db, load_config(db, tenant.business_id), call, "wants a person", now=closed_time
        )
        db.commit()
        assert not res.transferred and res.after_hours
        assert res.next_open.astimezone(TZ).hour == 18
        task = db.scalar(select(FollowUpTask).where(FollowUpTask.call_id == c.call_id))
        assert task.task_type.value == "callback" and task.priority == 1
    assert isinstance(datetime.now(), datetime)


def test_hesitant_openers_are_invited_not_escalated(tenant: Tenant):
    c = Conversation(tenant)
    assert c.say("um hello").startswith("Hello!")
    assert "What would you like to know" in c.say("I wanted to ask about something")
    assert "valet" not in c.say("hmm")  # no knowledge yet; must not crash or loop


def test_knowledge_gaps_endpoint_lists_unanswered_questions(tenant: Tenant):
    for _ in range(2):
        c = Conversation(tenant)
        c.say("do you have live music on weekends?")
        c.say("no")
        c.hangup()
    tok = login(tenant.owner_email)
    gaps = client.get("/api/v1/knowledge/gaps", headers=hdr(tok, tenant)).json()
    assert gaps[0]["count"] == 2 and "live music" in gaps[0]["question"]


@pytest.mark.parametrize(
    "utterance,party",
    [
        ("I want to come for lunch friday at 1 pm, we are 3, my name is Meera Nair", 3),
        ("we're 4 at 8 pm", 4),
        ("there will be 6 tomorrow at 7 pm", 6),
        ("it's 7 pm", None),  # a time, not a party size
    ],
)
def test_party_size_in_natural_sentences(utterance: str, party: int | None):
    from datetime import date

    from app.modules.voice.nlu import NLUContext, RuleBasedNLU

    assert RuleBasedNLU().parse(utterance, NLUContext(today=date(2026, 11, 12))).party_size == party


def test_relative_days_read_naturally():
    from datetime import datetime

    from app.modules.voice.responses import spoken_party, spoken_when, t
    from tests.conftest import TZ

    now = datetime(2026, 11, 12, 10, tzinfo=TZ)
    when = spoken_when(datetime(2026, 11, 13, 13, tzinfo=TZ), now)
    text = t("confirm_create", party=spoken_party(3), when=when, name="Meera", noun="reservation")
    assert "on tomorrow" not in text and "3 people tomorrow, Friday, at 1 PM" in text


def test_callback_task_says_what_the_caller_asked_and_transfers_are_not_double_flagged(tenant: Tenant):
    from app.models import Call, CallSummary, FollowUpTask
    from app.modules.telephony.providers import MockTelephonyProvider, set_telephony

    set_telephony("mock", MockTelephonyProvider(fail_transfers=True))
    c = Conversation(tenant)
    c.say("can you arrange a birthday cake?")
    c.say("yes")
    with tenant_session(tenant.business_id) as db:
        task = db.scalar(select(FollowUpTask).where(FollowUpTask.call_id == c.call_id))
        assert "birthday cake" in task.details
    set_telephony("mock", MockTelephonyProvider())
    c2 = Conversation(tenant)
    c2.say("can you arrange a birthday cake?")
    c2.say("yes")  # transferred to a person
    with tenant_session(tenant.business_id) as db:
        assert db.get(Call, c2.call_id).status.value == "transferred"
        assert (
            db.scalar(select(CallSummary).where(CallSummary.call_id == c2.call_id)).follow_up_required
            is False
        )
