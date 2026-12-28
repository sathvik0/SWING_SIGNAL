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
from backend.data.fno_frame import load_stocks
from backend.data.fno_store import FnoStore
from backend.data.store import PriceStore
from backend.strategies.base import ScanContext
from backend.strategies.fno_base import FnoStrategy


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


def scan_fno(store: PriceStore, cfg: AppConfig, strategies: list[FnoStrategy],
             as_of: dt.date | None = None, workers: int = 4) -> dict[str, Any]:
    """{"date", "ban_date", "signals"}; signals have the same shape as the cash ones."""
    fs = FnoStore(store.engine)
    day = as_of or fs.latest("fo")
    if day is None or not strategies:
        return {"date": None, "ban_date": None, "signals": []}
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
                "holding": holding_plans(sig.entry_trigger, sig.risk_per_share, side, cfg),
            })
    return {"date": day.isoformat(), "ban_date": ban_day.isoformat() if ban_day else None,
            "signals": sorted(out, key=lambda x: (x["strategy"], x["ticker"]))}
