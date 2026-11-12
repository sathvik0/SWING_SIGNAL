"""Twilio adapter: real phone calls and SMS.

Voice uses Twilio's speech <Gather>. Twilio transcribes each caller turn and we reply with <Say>,
so no separate speech-to-text or text-to-speech vendor is needed for a pilot. The caller can talk
over the agent (barge-in). Transfers use <Dial>; if nobody picks up, the caller is told and an
urgent callback task is created (which also pages staff).

Every webhook is verified with Twilio's X-Twilio-Signature (HMAC-SHA1 over the exact public URL and
the POSTed form fields), so the public base URL configured here must match what Twilio calls.

Not covered yet: Twilio Media Streams (lower latency, our own speech models), call recording.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from xml.sax.saxutils import escape, quoteattr

import httpx

from app.core.config import get_settings
from app.modules.notifications.providers import (
    MessagingProvider,
    PermanentProviderError,
    SendResult,
    TransientProviderError,
)
from app.modules.telephony.providers import InboundCall, TelephonyProvider, TransferResult

log = logging.getLogger(__name__)
API = "https://api.twilio.com/2010-04-01"


# ---------------------------------------------------------------- signatures
def signature(auth_token: str, url: str, params: dict[str, str]) -> str:
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    mac = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(mac).decode()


def is_valid(url: str, params: dict[str, str], provided: str | None) -> bool:
    token = get_settings().twilio_auth_token
    if token is None or not provided:
        return False
    return hmac.compare_digest(signature(token.get_secret_value(), url, params), provided)


def public_url(path_and_query: str) -> str:
    base = (get_settings().public_base_url or "").rstrip("/")
    return f"{base}{path_and_query}"


# ---------------------------------------------------------------- TwiML
def _say(text: str) -> str:
    s = get_settings()
    return f"<Say voice={quoteattr(s.twilio_voice)} language={quoteattr(s.twilio_speech_language)}>{escape(text)}</Say>"


def twiml(*parts: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(parts) + "</Response>"


def gather(text: str, action_path: str) -> str:
    """Say `text` and listen for the caller's reply; the caller may interrupt (barge-in)."""
    s = get_settings()
    attrs = {
        "input": "speech",
        "action": public_url(action_path),
        "method": "POST",
        "language": s.twilio_speech_language,
        "speechTimeout": "auto",
        "actionOnEmptyResult": "true",
        "bargeIn": "true",
    }
    attr_text = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs.items())
    return f"<Gather {attr_text}>{_say(text)}</Gather>"


def say_and_hangup(text: str) -> str:
    return twiml(_say(text), "<Hangup/>")


def say_and_dial(text: str, number: str, action_path: str) -> str:
    dial = (
        f'<Dial timeout="20" action={quoteattr(public_url(action_path))} method="POST">'
        f"<Number>{escape(number)}</Number></Dial>"
    )
    return twiml(_say(text), dial)


# ---------------------------------------------------------------- providers
class TwilioTelephonyProvider(TelephonyProvider):
    """Call control happens in the TwiML we return, so `transfer` only approves the handoff; the
    voice route renders the <Dial>. Webhook verification is done by the routes (it needs the URL)."""

    name = "twilio"

    def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        return False  # Twilio routes verify with `is_valid`; the generic JSON webhooks are not for Twilio

    def parse_inbound(self, payload: dict[str, str]) -> InboundCall:
        return InboundCall(
            provider_call_id=payload["CallSid"], from_number=payload.get("From"), to_number=payload["To"]
        )

    def transfer(self, provider_call_id: str, to_number: str) -> TransferResult:
        return TransferResult(ok=True)

    def hangup(self, provider_call_id: str) -> None:  # pragma: no cover - not used (TwiML hangs up)
        return None


class TwilioMessagingProvider(MessagingProvider):
    name = "twilio"

    def __init__(self, client: httpx.Client | None = None) -> None:
        s = get_settings()
        if not (s.twilio_account_sid and s.twilio_auth_token and s.twilio_sms_from):
            raise RuntimeError(
                "Twilio SMS needs RCP_TWILIO_ACCOUNT_SID, RCP_TWILIO_AUTH_TOKEN, RCP_TWILIO_SMS_FROM"
            )
        self.sid, self.sender = s.twilio_account_sid, s.twilio_sms_from
        self.client = client or httpx.Client(
            auth=(s.twilio_account_sid, s.twilio_auth_token.get_secret_value()), timeout=10.0
        )

    def send(self, *, to: str, body: str, template_key: str, params: dict[str, str]) -> SendResult:
        data = {"To": to, "Body": body[:1500]}
        data["MessagingServiceSid" if self.sender.startswith("MG") else "From"] = self.sender
        if get_settings().public_base_url:
            data["StatusCallback"] = public_url("/api/v1/messaging/twilio/status")
        try:
            r = self.client.post(f"{API}/Accounts/{self.sid}/Messages.json", data=data)
        except httpx.HTTPError as exc:
            raise TransientProviderError(f"twilio network error: {type(exc).__name__}") from exc
        if r.status_code == 429 or r.status_code >= 500:
            raise TransientProviderError(f"twilio HTTP {r.status_code}")
        if r.status_code >= 400:
            try:
                err = r.json()
                detail = f"{err.get('code')}: {err.get('message')}"
            except ValueError:
                detail = r.text[:200]
            raise PermanentProviderError(f"twilio rejected message ({detail})")
        return SendResult(provider=self.name, provider_message_id=r.json()["sid"])


def configure_providers() -> None:
    """Register real providers chosen in settings (called at API and worker start-up)."""
    from app.modules.notifications.providers import set_provider
    from app.modules.telephony.providers import set_telephony

    s = get_settings()
    if s.telephony_provider == "twilio" or s.sms_provider == "twilio":
        missing = [
            name
            for name, value in (
                ("RCP_TWILIO_ACCOUNT_SID", s.twilio_account_sid),
                ("RCP_TWILIO_AUTH_TOKEN", s.twilio_auth_token),
                ("RCP_PUBLIC_BASE_URL", s.public_base_url),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(f"Twilio is enabled but these settings are missing: {', '.join(missing)}")
    if s.telephony_provider == "twilio":
        set_telephony("twilio", TwilioTelephonyProvider())
    if s.sms_provider == "twilio":
        set_provider("sms", TwilioMessagingProvider())
