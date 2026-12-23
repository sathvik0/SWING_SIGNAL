"""Telegram alerts for day-trading ideas that pass every check.

One message per change: a new idea, entry reached, target, SL, or time to exit. Runs after
each live update, so alerts are as quick as the updates: every 5 minutes in the always-on app
(docker compose), or whenever a refresh runs on GitHub. Off unless TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID are set. Messages say when prices are from, because Yahoo can lag.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger(__name__)

ENTERED = ("enter", "active")
DONE = {"target": "🎯 Target hit", "stopped": "🛑 SL hit", "closed": "⏰ Time exit (3:15 PM)"}


def _stage(x: dict) -> str:
    """waiting -> entered -> done. An idea to enter now that is not filled yet is "waiting"."""
    if x["state"] in DONE:
        return x["state"]
    return "entered" if x["state"] in ENTERED and x["fill"] is not None else "waiting"


def new_events(seen: dict[str, str], live: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """Compare today's ideas with what was already announced. Returns (seen, messages)."""
    seen = dict(seen)
    out = []
    best = set(live["best"])
    for x in live["ideas"]:
        key = f"{x['symbol']}|{x['setup']}"
        stage, before = _stage(x), seen.get(key)
        if before is None:
            if key not in best:  # only passing ideas that can still be taken are announced
                continue
        elif stage == before or x["state"] in ("late", "expired"):
            continue
        verb = "Buy" if x["side"] == "long" else "Sell short"
        levels = f"Entry {x['entry']:.2f} · SL {x['stop']:.2f} · Target {x['target']:.2f}"
        if stage in DONE:
            text = f"{DONE[stage]}: {x['symbol']} at {x['exit']:.2f} ({x['pnl_pct']:+.2f}%)"
        elif stage == "entered":
            text = f"▶️ Entry reached: {verb} {x['symbol']} at {x['fill']:.2f}\n{levels}"
        elif x["state"] == "enter":
            text = f"🔔 {verb} {x['symbol']} now, near {x['entry']:.2f}\n{levels}"
        else:
            when = "above" if x["side"] == "long" else "below"
            text = f"👀 New idea: {verb} {x['symbol']} {when} {x['entry']:.2f}\n{levels}"
        seen[key] = stage
        out.append(text)
    return seen, out


def send_telegram(text: str) -> bool:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text}, timeout=15)
    except requests.RequestException as e:
        # the exception text contains the URL, and so the token: log the type only
        log.warning("telegram: could not send (%s)", type(e).__name__)
        return False
    if not r.ok:
        log.warning("telegram: refused with status %s", r.status_code)
    return r.ok


def notify(live: dict[str, Any], state_file: Path) -> int:
    """Send what is new since the last update. Unsent changes are retried next time."""
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        return 0
    old = json.loads(state_file.read_text()) if state_file.exists() else {}
    seen = old.get("seen", {}) if old.get("date") == live["date"] else {}
    seen, messages = new_events(seen, live)
    if not messages:
        return 0
    body = "\n\n".join(messages)
    if not send_telegram(f"{body}\n\nPrices to {live['as_of']} IST. Unproven, educational only."):
        return 0
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"date": live["date"], "seen": seen}))
    return len(messages)
