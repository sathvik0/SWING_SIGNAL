"""Telephony provider adapters.

Implemented: `MockTelephonyProvider` (drives the browser simulator and tests).
Not implemented yet (milestone 3): Exotel, Plivo, Knowlarity/Ozonetel, Twilio.
Each will implement this interface plus a bidirectional media-stream bridge
(WebSocket audio frames -> streaming STT -> agent -> streaming TTS)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from app.core.config import get_settings
from app.core.security import verify_hmac_signature


@dataclass
class InboundCall:
    provider_call_id: str
    from_number: str | None
    to_number: str


@dataclass
class TransferResult:
    ok: bool
    error: str | None = None


class TelephonyProvider(ABC):
    name: str

    @abstractmethod
    def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool: ...

    @abstractmethod
    def parse_inbound(self, payload: dict[str, str]) -> InboundCall: ...

    @abstractmethod
    def transfer(self, provider_call_id: str, to_number: str) -> TransferResult: ...

    @abstractmethod
    def hangup(self, provider_call_id: str) -> None: ...


@dataclass
class MockTelephonyProvider(TelephonyProvider):
    name: str = "mock"
    fail_transfers: bool = False
    transfers: list[tuple[str, str]] = field(default_factory=list)
    hangups: list[str] = field(default_factory=list)

    def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        secret = get_settings().telephony_webhook_secret.get_secret_value()
        return verify_hmac_signature(secret, body, headers.get("x-mock-signature", ""))

    def parse_inbound(self, payload: dict[str, str]) -> InboundCall:
        return InboundCall(
            provider_call_id=payload["call_id"], from_number=payload.get("from"), to_number=payload["to"]
        )

    def transfer(self, provider_call_id: str, to_number: str) -> TransferResult:
        if self.fail_transfers:
            return TransferResult(ok=False, error="no answer from receptionist line")
        self.transfers.append((provider_call_id, to_number))
        return TransferResult(ok=True)

    def hangup(self, provider_call_id: str) -> None:
        self.hangups.append(provider_call_id)


# "simulator" is the browser voice simulator: there is no phone line, so a transfer is simulated.
_providers: dict[str, TelephonyProvider] = {
    "mock": MockTelephonyProvider(),
    "simulator": MockTelephonyProvider(name="simulator"),
}


def get_telephony(name: str = "mock") -> TelephonyProvider | None:
    """None for an unknown provider; callers must treat that as a failed transfer, never crash a call."""
    return _providers.get(name)


def set_telephony(name: str, provider: TelephonyProvider) -> None:
    _providers[name] = provider
