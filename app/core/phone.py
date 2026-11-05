"""Minimal E.164 normalisation (India default). Replace with `phonenumbers` for full coverage."""

from __future__ import annotations

import re

_DIGITS = re.compile(r"\D+")


def normalize_phone(raw: str | None, default_country_code: str = "91") -> str | None:
    if not raw:
        return None
    raw = raw.strip()
    plus = raw.startswith("+")
    digits = _DIGITS.sub("", raw)
    if not digits:
        return None
    if plus:
        result = "+" + digits
    elif digits.startswith("00"):
        result = "+" + digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        result = f"+{default_country_code}{digits[1:]}"
    elif len(digits) == 10:
        result = f"+{default_country_code}{digits}"
    else:
        result = "+" + digits
    if not 8 <= len(result) - 1 <= 15:
        return None
    return result


def mask_phone(phone: str | None) -> str:
    if not phone:
        return ""
    return phone[:3] + "*" * max(0, len(phone) - 7) + phone[-4:]
