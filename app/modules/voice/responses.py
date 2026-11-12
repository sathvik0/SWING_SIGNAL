"""Agent phrasing catalogue, keyed by language.

Only English ships in milestone 1. Hindi ("hi") and Telugu ("te") are added by
providing the same keys; missing keys fall back to English, so the policy never
changes per language."""

from __future__ import annotations

from datetime import datetime

CATALOG: dict[str, dict[str, str]] = {
    "en": {
        "greeting": "{greeting} {disclosure}{recording} How can I help you today?",
        "ask_date": "Sure. What date would you like the {noun} for?",
        "ask_time": "What time would you like?",
        "ask_time_ampm": "Did you mean {hour} in the morning or {hour} in the evening?",
        "ask_party": "How many people will there be?",
        "hello": "Hello!",
        "ask_booking_phone": "No problem. What's the mobile number on your {noun}? I'll text it a one-time code.",
        "otp_sent_caller_id": "No problem. If the number you're calling from is the one on your {noun}, I've "
        "just texted it a 6-digit code. Please read it out when it arrives.",
        "otp_sent_number": "Thanks. If that number is on a {noun} with us, I've just texted it a 6-digit code. "
        "Please read it out when it arrives.",
        "otp_ask": "Please read out the 6-digit code from the text message.",
        "otp_wrong": "That code doesn't match. Could you read it again?",
        "otp_failed_final": "I'm sorry, I couldn't verify that code. Would you like me to connect you to a "
        "member of our team?",
        "otp_throttled": "I can't send another code right now. Would you like me to connect you to a member of "
        "our team?",
        "otp_no_booking": "Thanks, you're verified, but I can't see an upcoming {noun} on that number. Is there "
        "anything else I can help with?",
        "otp_pick": "Thanks, you're verified. I can see {n} {noun}s: {options}. Which one is it?",
        "after_hours": "Our team isn't available right now. I've asked them to call you back when we "
        "open, {when}.",
        "next_opening_unknown": "as soon as possible",
        "what_to_know": "Of course. What would you like to know?",
        "how_can_i_help": "How can I help you today?",
        "welcome": "You're welcome.",
        "no_code": "No problem. Without the confirmation code I can't look up the {noun} myself, but our "
        "team can. Would you like me to connect you to a member of our team?",
        "large_party": "For a group that size I'd like our team to arrange the seating. Would you like me "
        "to connect you to a member of our team?",
        "ask_phone": "What phone number should I use for the {noun} confirmation?",
        "kb_unknown_short": "I'm sorry, I don't have that information.",
        "ask_name": "May I have the name for the {noun}, please?",
        "confirm_create": "I have {party} on {when} under the name {name}. Shall I confirm this {noun}?",
        "created": "Your {noun} is confirmed for {party} on {when}. Your confirmation code is {code_spoken}. "
        "You'll also receive a confirmation message. Is there anything else I can help with?",
        "unavailable_alts": "I'm sorry, {when} is not available. I can offer {alts}. Would any of those work?",
        "unavailable_none": "I'm sorry, {when} is not available and I don't see other openings that day. "
        "Would you like to try a different date?",
        "policy_problem": "{message} Could you choose a different {what}?",
        "ask_code": "Sure, I can help with that. To find your {noun} securely, please tell me the six digit "
        "confirmation code from your confirmation message.",
        "ask_verify_name": "Thank you. For security, could you also tell me the name the {noun} is under?",
        "verify_failed": "I'm sorry, I couldn't match those details to a {noun}. Could you repeat the "
        "confirmation code?",
        "verify_exhausted": "I'm sorry, I wasn't able to verify the {noun}. I'll connect you with our team.",
        "found_reservation": "Thanks, I found your {noun} for {party} on {when}.",
        "ask_change": "What would you like to change: the date, the time, or the number of people?",
        "confirm_modify": "{party_new} on {when_new} is available. Shall I move your {noun} from {when_old} to "
        "{when_new}?",
        "modified": "Done. Your {noun} is now for {party} on {when}. You'll receive an updated confirmation. "
        "Is there anything else I can help with?",
        "confirm_cancel": "{policy} Do you want me to cancel your {noun} for {party} on {when}?",
        "cancel_late": "Please note this is within our free cancellation window, so {fee}.",
        "cancel_free": "There is no charge for cancelling this {noun}.",
        "cancelled": "Your {noun} for {when} has been cancelled. You'll receive a confirmation message. "
        "Is there anything else I can help with?",
        "kept": "No problem, I haven't made any changes. Is there anything else I can help with?",
        "change_what": "No problem. What would you like to change?",
        "action_failed": "I'm sorry, I couldn't complete that: {message}",
        "not_active": "That {noun} is already {status}, so I can't change it.",
        "past_cutoff": "It's too close to the {noun} time for me to change it automatically. I'll ask our team "
        "to call you back.",
        "hours": "Our hours at {location} are: {hours}.",
        "location": "We're at {address}.{maps}",
        "kb_answer": "{answer}",
        "kb_unknown": "I'm sorry, I don't have that information. Would you like me to connect you to a member of "
        "our team?",
        "transferring": "Of course. Let me connect you to a member of our team. Please hold.",
        "transfer_failed": "I'm sorry, I couldn't reach our team right now. I've arranged for someone to call "
        "you back shortly.",
        "callback": "Sure. I've requested a callback and a member of our team will call you soon. Is there "
        "anything else?",
        "clarify": "Sorry, I didn't quite catch that. I can help you book, change or cancel a {noun}, or answer "
        "questions about {business}.",
        "offer_human": "I'm sorry, I'm having trouble understanding. Would you like me to connect you to a member "
        "of our team?",
        "anything_else": "Is there anything else I can help with?",
        "goodbye": "Thank you for calling {business}. Goodbye!",
        "and": "and",
        "or": "or",
    },
}


def t(key: str, lang: str = "en", **kw: object) -> str:
    template = CATALOG.get(lang, {}).get(key) or CATALOG["en"][key]
    text = template.format(**kw)
    if lang == "en":
        # Templates say "on {when}"; relative days read "today"/"tomorrow", not "on tomorrow".
        text = text.replace(" on today ", " today ").replace(" on tomorrow,", " tomorrow,")
    return text


def spoken_when(dt: datetime, today: datetime | None = None) -> str:
    time_s = dt.strftime("%I:%M %p").lstrip("0").replace(":00", "")
    if today is not None:
        delta = (dt.date() - today.date()).days
        if delta == 0:
            return f"today at {time_s}"
        if delta == 1:
            return f"tomorrow, {dt.strftime('%A')}, at {time_s}"
    return f"{dt.strftime('%A')} {dt.day} {dt.strftime('%B')} at {time_s}"


def spoken_time(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0").replace(":00", "")


def spoken_party(n: int) -> str:
    return f"{n} {'person' if n == 1 else 'people'}"


def spoken_code(code: str) -> str:
    return " ".join(code)


def join_or(items: list[str], lang: str = "en") -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {t('or', lang)} " + items[-1]
