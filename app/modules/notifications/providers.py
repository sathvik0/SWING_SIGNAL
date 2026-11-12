"""Messaging provider adapters.

Only the mock providers are implemented in milestone 1. Real adapters
(Meta WhatsApp Cloud API / Gupshup / Twilio for WhatsApp; MSG91 / Exotel / Twilio
for DLT-registered SMS in India) plug in behind the same interface.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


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
            _record_simulated(to, body, params.get("_business_id"))
            return SendResult(provider=self.name, provider_message_id=msg_id)


def simulated_inbox_path() -> Path:
    from app.core.config import get_settings

    return Path(get_settings().local_storage_path) / "simulated_sms.jsonl"


def _record_simulated(to: str, body: str, business_id: str | None) -> None:
    """Development only: mock messages are written where the browser simulator can show them, so a
    tester can read the SMS code or reminder their "phone" received. Never used with real providers."""
    from app.core.config import get_settings

    if get_settings().is_production or business_id is None:
        return
    path = simulated_inbox_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"to": to, "body": body, "business_id": business_id, "at": time.time()}) + "\n")


def read_simulated_inbox(phone: str, business_id: str, since_seconds: int = 3600) -> list[dict[str, Any]]:
    path = simulated_inbox_path()
    if not path.exists():
        return []
    cutoff = time.time() - since_seconds
    out = []
    for line in path.read_text().splitlines()[-2000:]:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("to") == phone and m.get("business_id") == business_id and m.get("at", 0) >= cutoff:
            out.append({"body": m["body"], "at": m["at"]})
    return out


_registry: dict[str, MessagingProvider] = {
    "whatsapp": MockMessagingProvider(name="mock-whatsapp"),
    "sms": MockMessagingProvider(name="mock-sms"),
}


def get_provider(channel: str) -> MessagingProvider:
    return _registry[channel]


def set_provider(channel: str, provider: MessagingProvider) -> None:
    _registry[channel] = provider
