"""Best-effort earnings dates and news headlines from yfinance (NSE coverage is patchy).
Missing data is reported as unknown, never guessed."""

from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Any

log = logging.getLogger(__name__)


def _earnings_date(cal: Any) -> dt.date | None:
    vals = None
    if isinstance(cal, dict):
        vals = cal.get("Earnings Date")
    elif cal is not None and hasattr(cal, "loc"):
        try:
            vals = list(cal.loc["Earnings Date"])
        except (KeyError, TypeError):
            vals = None
    if not vals:
        return None
    if not isinstance(vals, (list, tuple)):
        vals = [vals]
    for v in vals:
        try:
            return v if isinstance(v, dt.date) and not isinstance(v, dt.datetime) else v.date()
        except AttributeError:
            continue
    return None


def _news(items: Any, limit: int = 3) -> list[dict]:
    out = []
    for it in items or []:
        c = it.get("content", it) if isinstance(it, dict) else {}
        title = c.get("title")
        if not title:
            continue
        prov = c.get("provider") or {}
        pub = prov.get("displayName") if isinstance(prov, dict) else c.get("publisher")
        out.append({"title": title, "publisher": pub,
                    "date": (c.get("pubDate") or "")[:10] or None})
        if len(out) >= limit:
            break
    return out


def fetch_events(symbols: list[str], today: dt.date, suffix: str = ".NS",
                 pause: float = 0.5) -> dict[str, dict]:
    try:
        import yfinance as yf
    except ImportError:
        return {}
    out: dict[str, dict] = {}
    for sym in symbols:
        rec: dict[str, Any] = {"earnings_date": None, "earnings_in_days": None, "news": []}
        t = yf.Ticker(sym + suffix)
        try:
            ed = _earnings_date(t.calendar)
            if ed is not None:
                rec["earnings_date"] = ed.isoformat()
                rec["earnings_in_days"] = (ed - today).days
        except Exception as e:  # network / parsing: unknown, not fatal
            log.warning("earnings date for %s unavailable: %s", sym, e)
        try:
            rec["news"] = _news(t.news)
        except Exception as e:
            log.info("news for %s unavailable: %s", sym, e)
        out[sym] = rec
        time.sleep(pause)
    return out
