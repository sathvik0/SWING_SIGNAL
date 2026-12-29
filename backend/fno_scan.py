"""Daily scan of the F&O stocks with the futures strategies.

It uses the same frames and filters as the backtest (backend/data/fno_frame.py and
backend/backtest/fno_report.py). The scan is for the latest day whose futures file is loaded:
NSE publishes it in the evening, so a scan before that still shows the day before.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pandas as pd

from backend.backtest.fno_report import filtered_signals
from backend.core.config import AppConfig
from backend.data.fno_frame import FnoStock, allowed, load_stocks
from backend.data.fno_store import FnoStore
from backend.data.store import PriceStore
from backend.indicators.oi_tags import oi_tag, streak
from backend.strategies.base import ScanContext
from backend.strategies.fno_base import FnoStrategy
from backend.strategies.s20_squeeze_oi import SqueezeOI


def holding_plans(entry: float, risk: float, side: int, cfg: AppConfig) -> list[dict]:
    """What to do under each holding period, from the reference entry."""
    c = cfg.fno.futures
    out = []
    for key, h in c.holding.items():
        trail = {"ema20": "Trail the stop with the 20-day average",
                 "atr": f"Trail the stop {c.trail_atr:g}x ATR from the best close"}.get(h.trail)
        out.append({"key": key, "name": h.name, "max_days": h.max_days,
                    "stop": round(entry - side * risk, 2),
                    "target": round(entry + side * h.target_r * risk, 2) if h.target_r else None,
                    "trail": trail})
    return out


def _num(v: Any, nd: int = 2) -> float | None:
    return None if v is None or pd.isna(v) else round(float(v), nd)


def oi_row(s: FnoStock, cfg: AppConfig) -> dict[str, Any]:
    """One stock's line in the OI table, from the last row of its frame."""
    f, t = s.f, cfg.fno.tags
    chg = f["close"].pct_change(fill_method=None) * 100
    tag = oi_tag(chg, f["oi_chg_pct"], t.price_pct, t.oi_pct)
    week = f["oi_chg_pct"].iloc[-5:]
    x = f.iloc[-1]
    return {
        "symbol": s.symbol, "close": _num(x.close), "chg_pct": _num(chg.iloc[-1]),
        "oi_chg_pct": _num(x.oi_chg_pct),
        # day by day changes multiplied up; blank if one of the five is not known
        "oi_5d_pct": _num(((1 + week / 100).prod(min_count=5) - 1) * 100),
        "tag": tag.iloc[-1], "tag_days": streak(tag), "vol_x": _num(x.vol_x),
        "deliv_pct": _num(x.deliv_pct, 1), "deliv_x": _num(x.deliv_x),
        "turnover_cr": _num(x.turnover_cr, 0),
    }


OI_KEYS = ("oi_tag", "oi_chg_pct", "deliv_x")


def tag_signals(signals: list[dict], date: str | None, stocks: list[dict]) -> None:
    """Add that day's open interest tag and delivery multiple to share signals. `oi_known` is
    False for an F&O stock when NSE's files for the signal's day are not in yet, and None for
    a stock that is not in F&O."""
    rows = {x["symbol"]: x for x in stocks}
    for s in signals:
        x = rows.get(s["ticker"])
        known = None if x is None else s["date"] == date
        s["oi_known"] = known
        s.update({k: x["tag" if k == "oi_tag" else k] if known else None for k in OI_KEYS})


def squeeze_row(strat: SqueezeOI, s: FnoStock) -> dict[str, Any] | None:
    """A stock that strategy 20 could trade at the next close: tight on at least one of the
    last sessions, and no signal since. None if it is not."""
    f, p = s.f, strat.params
    n = p["squeeze_recent_days"]
    if len(f) < strat.min_bars or not bool(allowed(f, strat.futures).iloc[-1]):
        return None
    if any(e >= f.index[-strat.lookback_bars] for e in s.events):
        return None
    bb, _, rank = strat._parts(f)
    tight = (rank <= p["squeeze_pct"] / 100).to_numpy()
    if not tight[-n:].any():
        return None
    last = int(len(tight) - 1 - tight[::-1].argmax())  # latest tight day
    first = last
    while first > 0 and tight[first - 1]:
        first -= 1
    if (strat.signals(f).iloc[first:] != 0).any():
        return None  # it has triggered already
    x, b = f.iloc[-1], bb.iloc[-1]
    place = "above" if x.close > b.upper else "below" if x.close < b.lower else "inside"
    return {
        "width_rank_pct": _num(rank.iloc[-1] * 100, 0), "tight_days": last - first + 1,
        "sessions_left": n - (len(tight) - 1 - last), "place": place,
        "upper": _num(b.upper), "lower": _num(b.lower),
        "to_upper_pct": _num((b.upper / x.close - 1) * 100),
        "to_lower_pct": _num((b.lower / x.close - 1) * 100),
    }


def build_watch(stocks: dict[str, FnoStock], end: pd.Timestamp, cfg: AppConfig,
                strategies: list[FnoStrategy], banned: set[str], info: pd.DataFrame,
                picked: dict[str, list[str]]) -> dict[str, list[dict]]:
    """Every F&O stock's OI line, and the squeezes that have not triggered yet."""
    sq = next((s for s in strategies if s.key == SqueezeOI.key), None)
    table, squeeze = [], []
    for sym, s in stocks.items():
        if s.f.index[-1] != end:
            continue
        row = info.loc[sym] if sym in info.index else {}
        line = {**oi_row(s, cfg), "name": row.get("name") or None,
                "sector": row.get("industry") or None, "banned": sym in banned,
                "picked": picked.get(sym, [])}
        table.append(line)
        if sq and (w := squeeze_row(sq, s)):
            squeeze.append({**line, **w})
    return {"stocks": sorted(table, key=lambda x: x["symbol"]),
            "squeeze": sorted(squeeze, key=lambda x: (x["width_rank_pct"], x["symbol"]))}


def scan_fno(store: PriceStore, cfg: AppConfig, strategies: list[FnoStrategy],
             as_of: dt.date | None = None, workers: int = 4) -> dict[str, Any]:
    """{"date", "ban_date", "deliv_date", "signals", "watch"}; signals have the same shape as
    the cash ones."""
    fs = FnoStore(store.engine)
    day = as_of or fs.latest("fo")
    if day is None or not strategies:
        return {"date": None, "ban_date": None, "deliv_date": None, "signals": [], "watch": None}
    end = pd.Timestamp(day)
    stocks = load_stocks(store.engine, cfg, fs.members(day), end, workers)
    nifty = store.load(cfg.data.index_symbol, end=day)["close"]
    ban_day, names = fs.ban_for_entry_after(day)
    banned = {fs.canonical(s, ban_day) for s in names} if ban_day else set()
    info = store.symbol_info()
    out = []
    for sym, s in stocks.items():
        if s.f.index[-1] != end:
            continue
        ctx = ScanContext(symbol=sym, bench_close=nifty)
        for strat in strategies:
            c = strat.futures
            side = int(filtered_signals(strat, s, c, nifty).iloc[-1])
            if not side or (c.exclude_banned and sym in banned):
                continue
            sig = strat.build_signal(s.f, ctx, side)
            if sig is None:
                continue
            k = [j for j in range(s.fut.lot.shape[1]) if s.fut.lot[-1, j] > 0]
            row = info.loc[sym] if sym in info.index else {}
            out.append({
                **sig.to_dict(), "market": "futures", "name": row.get("name") or None,
                "sector": row.get("industry") or None, "close": round(float(s.f.close.iloc[-1]), 2),
                "lot": int(round(s.fut.lot[-1, k[0]])) if k else None, "sizing": None,
                "oi_known": True, "oi_tag": (line := oi_row(s, cfg))["tag"],
                "oi_chg_pct": line["oi_chg_pct"], "deliv_x": line["deliv_x"],
                "holding": holding_plans(sig.entry_trigger, sig.risk_per_share, side, cfg),
            })
    picked: dict[str, list[str]] = {}
    for x in out:
        picked.setdefault(x["ticker"], []).append(x["strategy"])
    # delivery files come out hours after the futures file
    has = [s for s in stocks.values() if s.f.index[-1] == end]
    deliv = sum(pd.notna(s.f["deliv_pct"].iloc[-1]) for s in has) > len(has) / 2
    return {"date": day.isoformat(), "ban_date": ban_day.isoformat() if ban_day else None,
            "deliv_date": day.isoformat() if deliv else None,
            "watch": build_watch(stocks, end, cfg, strategies, banned, info, picked),
            "signals": sorted(out, key=lambda x: (x["strategy"], x["ticker"]))}
