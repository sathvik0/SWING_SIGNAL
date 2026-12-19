"""AI commentary on the day's top picks.

The model never computes anything. It receives the computed picks (levels, scores,
backtest stats, hit rates, sector data, known earnings dates and news headlines) as JSON
and returns plain-English summaries, risk flags and a ranked shortlist with reasons.
Every number in its text is checked against the input; a summary quoting a number that
is not in the input is withheld. Responses are cached per day and input.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from backend.core.config import AppConfig, get_env

log = logging.getLogger(__name__)
DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM = """You write the "AI commentary" section of a personal, educational swing-trading \
scanner for Indian stocks (NSE). You will receive JSON with the day's top picks, already \
scored and ranked by a deterministic program, with their entry, stop and target levels, \
backtest statistics, historical hit rates, sector strength, known earnings dates and recent \
news headlines.

Rules:
- Never calculate, estimate or invent numbers. Only quote numbers exactly as they appear in \
the input. Prefer words to numbers where you can.
- Do not change any level and do not recommend different entries, stops or targets.
- Base everything on the input. If earnings dates or news are missing, say they are unknown; \
do not guess.
- Risk flags to look for: earnings within 7 days, notable recent news in the headlines, a weak \
or lagging sector, a small historical sample (hit rate hidden), a strategy whose \
out-of-sample results degraded, a market below its 200-day average, wide stops.
- The shortlist re-orders the given symbols only (at most 10), each with a one-sentence reason \
grounded in the input.
- Plain, neutral English. This is not investment advice; do not tell anyone to buy or sell."""

SCHEMA = {
    "type": "object",
    "properties": {
        "market_note": {"type": "string"},
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "summary": {"type": "string"},
                    "risk_flags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["symbol", "summary", "risk_flags"],
                "additionalProperties": False,
            },
        },
        "shortlist": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["symbol", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["market_note", "picks", "shortlist"],
    "additionalProperties": False,
}

_NUM = re.compile(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?")


def available(cfg: AppConfig) -> bool:
    return bool(cfg.llm.enabled and get_env().anthropic_api_key)


def build_input(picks: list[dict], regime: dict, extra: dict[str, dict]) -> dict[str, Any]:
    """Trim the picks to the fields the model needs (all computed by the program)."""
    out = []
    for p in picks:
        b = p["best"]
        bt = b.get("backtest") or {}
        hr = b.get("hit_rate") or {}
        out.append({
            "rank": p["rank"], "symbol": p["symbol"], "name": p.get("name"),
            "sector": p.get("sector"), "sector_rank": p.get("sector_rank"),
            "sectors_ranked": p.get("sector_of"), "score": p["score"],
            "score_components": p["components"], "program_flags": p["flags"],
            "strategies_firing": p["strategies"],
            "best_strategy": b.get("strategy_name") or b["strategy"],
            "category": b["category"], "close": p.get("close"),
            "entry": b["entry_trigger"], "entry_type": b.get("entry_type"),
            "stop": b["stop"], "target1": b.get("target1"), "target2": b.get("target2"),
            "stop_distance_pct": p.get("risk_pct"), "exit_rule": b.get("exit_rule"),
            "rationale": b.get("rationale"),
            "rs_rank_3m": p.get("rs3"), "rs_rank_6m": p.get("rs6"),
            "backtest": {k: bt.get(k) for k in ("trades", "win_rate", "expectancy_r",
                                                "profit_factor", "oos_expectancy_r", "oos_flag")},
            "hit_rate": None if hr.get("hidden") else {"rate_pct": hr.get("rate"),
                                                       "sample": hr.get("sample"),
                                                       "outcome": hr.get("outcome")},
            "hit_rate_sample_too_small": bool(hr.get("hidden")),
            **extra.get(p["symbol"], {}),
        })
    return {"market": regime, "picks": out}


def _numbers(obj: Any) -> set[float]:
    found: set[float] = set()
    for tok in _NUM.findall(json.dumps(obj, default=str)):
        try:
            found.add(float(tok.replace(",", "")))
        except ValueError:
            pass
    return found


def unverified_numbers(text: str, allowed: set[float]) -> list[str]:
    bad = []
    for tok in _NUM.findall(text):
        clean = tok.replace(",", "").rstrip(".")
        try:
            v = float(clean)
        except ValueError:
            continue
        if v <= 12 or 2000 <= v <= 2100:  # small counts, years
            continue
        nd = len(clean.split(".")[1]) if "." in clean else 0
        if not any(round(a, nd) == round(v, nd) for a in allowed):
            bad.append(tok)
    return bad


def validate(result: dict, inp: dict) -> dict:
    allowed = _numbers(inp)
    symbols = {p["symbol"] for p in inp["picks"]}
    picks = []
    for p in result.get("picks", []):
        if p.get("symbol") not in symbols:
            continue
        bad = unverified_numbers(p.get("summary", "") + " " + " ".join(p.get("risk_flags", [])),
                                 allowed)
        if bad:
            p = {**p, "summary": "Commentary withheld: it quoted numbers that are not in the "
                                 "computed data (" + ", ".join(bad[:3]) + ").",
                 "risk_flags": [], "withheld": True}
        picks.append(p)
    short = [s for s in result.get("shortlist", []) if s.get("symbol") in symbols][:10]
    for s in short:
        if unverified_numbers(s.get("reason", ""), allowed):
            s["reason"] = "Reason withheld (quoted numbers not in the computed data)."
    note = result.get("market_note", "")
    if unverified_numbers(note, allowed):
        note = ""
    return {"market_note": note, "picks": picks, "shortlist": short}


def generate(cfg: AppConfig, inp: dict, cache_dir: Path, date: str) -> dict | None:
    """Call Claude (cached per day + input). Returns None when unavailable or on error."""
    if not available(cfg):
        return None
    digest = hashlib.sha1(json.dumps(inp, sort_keys=True, default=str).encode()).hexdigest()[:10]
    cache = cache_dir / f"commentary_{date}_{digest}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    import anthropic

    model = cfg.llm.model or DEFAULT_MODEL
    client = anthropic.Anthropic(api_key=get_env().anthropic_api_key)
    try:
        resp = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium",
                           "format": {"type": "json_schema", "schema": SCHEMA}},
            system=SYSTEM,
            messages=[{"role": "user", "content": "Today's computed data:\n"
                       + json.dumps(inp, default=str)}],
        )
    except anthropic.AuthenticationError:
        log.error("AI commentary: invalid ANTHROPIC_API_KEY")
        return None
    except anthropic.RateLimitError:
        log.error("AI commentary: rate limited, skipped for today")
        return None
    except anthropic.APIStatusError as e:
        log.error("AI commentary: API error %s: %s", e.status_code, e.message)
        return None
    except anthropic.APIConnectionError:
        log.error("AI commentary: network error")
        return None
    if resp.stop_reason == "refusal":
        log.warning("AI commentary: request declined")
        return None
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        raw = json.loads(text)
    except ValueError:
        log.error("AI commentary: response was not valid JSON")
        return None
    out = {**validate(raw, inp), "model": resp.model, "date": date,
           "generated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out))
    return out
