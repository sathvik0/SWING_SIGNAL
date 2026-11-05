"""Messaging provider adapters.

Only the mock providers are implemented in milestone 1. Real adapters
(Meta WhatsApp Cloud API / Gupshup / Twilio for WhatsApp; MSG91 / Exotel / Twilio
for DLT-registered SMS in India) plug in behind the same interface.
"""

from __future__ import annotations

import threading
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class TransientProviderError(Exception):
    """Retryable (timeouts, 429, 5xx)."""


class PermanentProviderError(Exception):
    """Not retryable (invalid number, template rejected, opted out)."""


@dataclass
class SendResult:
    provider: str
    provider_message_id: str


class MessagingProvider(ABC):
    name: str

    @abstractmethod
    def send(self, *, to: str, body: str, template_key: str, params: dict[str, str]) -> SendResult: ...


@dataclass
class MockMessagingProvider(MessagingProvider):
    """Records messages in memory. Failures can be scripted for tests:
    `fail_plan = ["transient", "transient"]` fails the next two sends transiently."""

    name: str = "mock"
    sent: list[dict[str, str]] = field(default_factory=list)
    fail_plan: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def send(self, *, to: str, body: str, template_key: str, params: dict[str, str]) -> SendResult:
        with self._lock:
            if self.fail_plan:
                mode = self.fail_plan.pop(0)
                if mode == "transient":
                    raise TransientProviderError("mock transient failure")
                if mode == "permanent":
                    raise PermanentProviderError("mock permanent failure")
            msg_id = f"{self.name}-{uuid.uuid4().hex[:12]}"
            self.sent.append({"to": to, "body": body, "template_key": template_key, "id": msg_id})
            return SendResult(provider=self.name, provider_message_id=msg_id)


_registry: dict[str, MessagingProvider] = {
    "whatsapp": MockMessagingProvider(name="mock-whatsapp"),
    "sms": MockMessagingProvider(name="mock-sms"),
}


def get_provider(channel: str) -> MessagingProvider:
    return _registry[channel]


def set_provider(channel: str, provider: MessagingProvider) -> None:
    _registry[channel] = provider
