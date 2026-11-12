"""Hybrid / Claude language understanding, with a fake Claude client (no network)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from types import SimpleNamespace

import pytest

from app.modules.voice.nlu import AnthropicNLU, HybridNLU, NLUContext, RuleBasedNLU, get_nlu

CTX = NLUContext(today=date(2026, 11, 12))


class FakeClaude:
    def __init__(self, payload: dict | None = None, stop: str = "end_turn", error: Exception | None = None):
        self.payload, self.stop, self.error, self.requests = payload, stop, error, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.requests.append(kw)
        if self.error:
            raise self.error
        content = [
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=json.dumps(self.payload)),
        ]
        return SimpleNamespace(stop_reason=self.stop, content=content)


HINGLISH = {
    "intent": "book",
    "affirm": False,
    "deny": False,
    "is_question": False,
    "date": "2026-11-13",
    "time": {"hour": 20, "minute": 0, "ambiguous": False},
    "party_size": 4,
    "name": None,
    "confirmation_code": None,
    "phone": None,
    "new_date": None,
    "new_time": None,
    "new_party_size": None,
}


def test_claude_request_uses_structured_output_low_effort_and_fallbacks():
    fake = FakeClaude(HINGLISH)
    r = AnthropicNLU(client=fake).parse("kal raat 8 baje 4 logon ke liye table chahiye", CTX)
    assert (r.intent, r.party_size, r.time.hour) == ("book", 4, 20)
    req = fake.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["output_config"]["effort"] == "low"
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert req["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in req["betas"]
    assert "caller_utterance" in req["messages"][0]["content"]


@pytest.mark.parametrize(
    "fake",
    [
        FakeClaude(error=TimeoutError()),
        FakeClaude({"intent": "not-an-intent"}),
        FakeClaude(HINGLISH, stop="refusal"),
    ],
)
def test_claude_failures_fall_back_to_rules(fake):
    nlu = AnthropicNLU(client=fake)
    r = nlu.parse("table for 2 tomorrow at 8 pm", CTX)
    assert r.intent == "book" and r.party_size == 2  # rules answered
    assert nlu.last_source.startswith("rule_based")


def test_claude_cannot_smuggle_extra_fields():
    nlu = AnthropicNLU(client=FakeClaude({**HINGLISH, "business_id": "someone-else"}))
    r = nlu.parse("anything", CTX)
    assert nlu.last_source.startswith("rule_based") and not hasattr(r, "business_id")


def test_hybrid_uses_rules_when_they_are_sure_and_claude_otherwise():
    fake = FakeClaude(HINGLISH)
    hybrid = HybridNLU(llm=AnthropicNLU(client=fake))
    assert hybrid.parse("table for 2 tomorrow at 8 pm", CTX).party_size == 2
    assert hybrid.last_source == "rule_based" and not fake.requests
    assert hybrid.parse("kal raat 8 baje 4 logon ke liye table chahiye", CTX).party_size == 4
    assert hybrid.last_source == "anthropic" and len(fake.requests) == 1
    # Waiting for a time, and the rules found none: ask Claude.
    hybrid.parse(
        "same as last week", NLUContext(today=date(2026, 11, 12), expecting="time", active_intent="book")
    )
    assert len(fake.requests) == 2


def test_mode_selection():
    assert isinstance(get_nlu("rule_based"), RuleBasedNLU)
    assert isinstance(get_nlu("hybrid"), HybridNLU)
    assert isinstance(get_nlu(None), RuleBasedNLU)  # platform default in tests


def test_business_can_choose_its_nlu_mode(tenant, monkeypatch):
    from sqlalchemy import text

    from app.db.session import tenant_session
    from tests.test_voice_agent import Conversation

    with tenant_session(tenant.business_id) as db:
        db.execute(
            text(
                "UPDATE business_configurations SET agent_settings = "
                "jsonb_set(agent_settings, '{nlu_mode}', '\"hybrid\"')"
            )
        )
        db.commit()
    fake = FakeClaude(HINGLISH)
    monkeypatch.setattr("app.modules.voice.nlu.AnthropicNLU", lambda: AnthropicNLU(client=fake))
    c = Conversation(tenant)
    reply = c.say("kal raat 8 baje 4 logon ke liye table chahiye")
    assert "name" in reply and len(fake.requests) == 1
    with tenant_session(tenant.business_id) as db:
        meta = db.execute(text("SELECT meta FROM call_transcripts WHERE speaker = 'caller'")).scalar()
        assert meta["nlu_source"] == "anthropic" and meta["nlu"]["party_size"] == 4


def test_eval_script_runs_on_the_labelled_set():
    out = subprocess.run(
        [sys.executable, "-m", "scripts.eval_nlu"], capture_output=True, text=True, check=True
    )
    assert "rule_based" in out.stdout and "70 labelled utterances" in out.stdout


def test_real_call_export_round_trips_into_the_evaluator(tenant, tmp_path):
    from tests.test_voice_agent import Conversation

    c = Conversation(tenant)
    c.say("table for 2 tomorrow at 8 pm")
    path = tmp_path / "real.jsonl"
    subprocess.run(
        [sys.executable, "-m", "scripts.export_call_utterances", "--out", str(path)],
        check=True,
        capture_output=True,
        env={**__import__("os").environ},
    )
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    assert rows and rows[0]["predicted"]["party_size"] == 2 and rows[0]["channel"] == "mock"
    rows[0]["expect"] = {"intent": "book", "party_size": 2}
    path.write_text("\n".join(json.dumps(r) for r in rows))
    out = subprocess.run(
        [sys.executable, "-m", "scripts.eval_nlu", "--cases", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "1 labelled utterances" in out.stdout
