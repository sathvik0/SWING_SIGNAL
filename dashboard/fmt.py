"""Display helpers: plain-English labels and local, human-readable times for the dashboard."""

from __future__ import annotations

from datetime import datetime

OUTCOMES = {
    "reservation_created": "Booked",
    "reservation_modified": "Booking changed",
    "reservation_cancelled": "Booking cancelled",
    "information_provided": "Question answered",
    "transferred": "Passed to staff",
    "follow_up_required": "Needs follow-up",
    "unresolved": "Not resolved",
    "abandoned": "Hung up",
}
INTENTS = {
    "book": "New booking",
    "modify": "Change booking",
    "cancel": "Cancel booking",
    "question": "Question",
    "ask_hours": "Opening hours",
    "ask_location": "Directions",
    "ask_cancellation_policy": "Cancellation policy",
    "speak_to_human": "Wanted a person",
    "callback": "Callback request",
}
STATUSES = {
    "in_progress": "Live",
    "completed": "Ended",
    "transferred": "Passed to staff",
    "failed": "Failed",
    "confirmed": "Confirmed",
    "seated": "Seated",
    "cancelled": "Cancelled",
    "no_show": "No-show",
    "open": "Open",
    "done": "Done",
}
TASK_TYPES = {"callback": "Call back", "escalation": "Escalation", "review": "Review", "general": "General"}


def label(value: str | None, mapping: dict[str, str], empty: str = "—") -> str:
    if not value:
        return empty
    return mapping.get(value, value.replace("_", " ").capitalize())


def when(iso: str | None, with_date: bool = True) -> str:
    """'Fri 13 Nov, 7:30 PM' in the timezone the API sent (the location's own)."""
    if not iso:
        return "—"
    dt = datetime.fromisoformat(iso)
    clock = dt.strftime("%I:%M %p").lstrip("0")
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}, {clock}" if with_date else clock


def duration(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    m, s = divmod(int(seconds), 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"
